"""Migración y recuperación solo con datos sintéticos en directorios conservados."""
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from backend.database import Database
from backend.generation_store import GenerationStore
from tools.migrar_base_segura import ejecutar, restaurar_desde_manifiesto


class MigracionSegura(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix='local-ai-migracion-test-'))
        self.ruta = self.root / 'historica.sqlite'
        self.adjuntos = self.root / 'archivos'
        self.adjuntos.mkdir()
        (self.adjuntos / 'sintetico.txt').write_text('adjunto sintético')
        db = Database(str(self.ruta))
        store = GenerationStore(db)
        store.migrar()
        cid = db.create_conversation('sintética')
        db.save_message(cid, 'user', 'anterior')
        db.save_message(cid, 'assistant', 'respuesta')
        db.save_memory('proyectos', 'clave', 'valor')
        store.iniciar('pendiente', cid, 'solicitud sintética')
        with db.connect() as con:
            con.execute('INSERT INTO conversation_files(conversation_id,original_name,stored_path) VALUES(?,?,?)',
                        (cid, 'sintetico.txt', str(self.adjuntos / 'sintetico.txt')))
            con.execute('ALTER TABLE conversations DROP COLUMN summary_last_message_id')
        db.close()
        self.inode = self.ruta.stat().st_ino

    def estado(self):
        with closing(sqlite3.connect(self.ruta)) as con:
            return (con.execute('SELECT status FROM generations').fetchone()[0],
                    'summary_last_message_id' in {r[1] for r in con.execute('PRAGMA table_info(conversations)')},
                    con.execute('PRAGMA integrity_check').fetchall(), con.execute('PRAGMA foreign_key_check').fetchall())

    def test_ensayo_aplicacion_idempotencia_y_restauracion(self):
        self.assertEqual(self.estado()[:2], ('generando', False))
        ejecutar(self.ruta, self.adjuntos, self.root / 'ensayo')
        self.assertEqual(self.estado()[:2], ('generando', False))
        ejecutar(self.ruta, self.adjuntos, self.root / 'respaldo', aplicar=True)
        self.assertEqual(self.estado(), ('interrumpida', True, [('ok',)], []))
        self.assertEqual(self.ruta.stat().st_ino, self.inode)
        ejecutar(self.ruta, self.adjuntos, self.root / 'segunda', aplicar=True)
        self.assertEqual(self.estado()[:2], ('interrumpida', True))
        restaurar_desde_manifiesto(self.ruta, self.adjuntos, self.root / 'respaldo')
        self.assertEqual(self.estado(), ('generando', False, [('ok',)], []))
        self.assertEqual(self.ruta.stat().st_ino, self.inode)
        self.assertEqual((self.adjuntos / 'sintetico.txt').read_text(), 'adjunto sintético')

    def test_fallo_simulado_restaura(self):
        with self.assertRaisesRegex(RuntimeError, 'Fallo simulado'):
            ejecutar(self.ruta, self.adjuntos, self.root / 'fallo', aplicar=True, fallo=True)
        self.assertEqual(self.estado(), ('generando', False, [('ok',)], []))
        self.assertEqual(self.ruta.stat().st_ino, self.inode)

    def test_respaldo_alterado_impide_restauracion(self):
        ejecutar(self.ruta, self.adjuntos, self.root / 'respaldo', aplicar=True)
        (self.root / 'respaldo' / 'adjuntos' / 'sintetico.txt').write_text('alterado')
        with self.assertRaisesRegex(ValueError, 'adjuntos no coincide'):
            restaurar_desde_manifiesto(self.ruta, self.adjuntos, self.root / 'respaldo')
        self.assertEqual(self.estado()[:2], ('interrumpida', True))
