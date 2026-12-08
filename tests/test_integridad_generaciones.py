"""Integridad de esquema y coordinación con procesos reales; solo datos temporales."""
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
import selectors
import asyncio

from backend.database import Database
from backend.generation_store import GenerationStore, GenerationSchemaError, GenerationSchemaVersionError
from backend.memory import Memory
from backend.database_lock import DatabaseLockedError, registrar_instancia


ROOT = str(Path(__file__).resolve().parents[1])


class IntegridadGeneraciones(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, 'base.sqlite')
        self.db = Database(self.path)
        self.cid = self.db.create_conversation('sintética')

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def proceso(self, codigo, *args):
        env = dict(os.environ, PYTHONPATH=ROOT, QT_QPA_PLATFORM='offscreen', PYTHONDONTWRITEBYTECODE='1')
        return subprocess.run([sys.executable, '-B', '-c', codigo, *args], cwd=self.tmp.name,
                              env=env, capture_output=True, text=True, timeout=10)

    def test_segundo_proceso_no_adquiere_y_alias_no_eluden(self):
        alias = os.path.join(self.tmp.name, 'alias.sqlite')
        enlace = os.path.join(self.tmp.name, 'duro.sqlite')
        os.symlink(self.path, alias)
        os.link(self.path, enlace)
        script = "from backend.database import Database; import sys; Database(sys.argv[1])"
        for path in (self.path, alias, enlace, os.path.join(self.tmp.name, '.', 'base.sqlite')):
            resultado = self.proceso(script, path)
            self.assertNotEqual(resultado.returncode, 0)
            self.assertIn('ya está utilizando esta base', resultado.stderr)
        otro = self.proceso(script, os.path.join(self.tmp.name, 'otra.sqlite'))
        self.assertEqual(otro.returncode, 0, otro.stderr)

    def test_dos_instancias_en_mismo_proceso(self):
        alias = os.path.join(self.tmp.name, 'duro.sqlite')
        os.link(self.path, alias)
        permiso = registrar_instancia(self.path)
        with self.assertRaises(DatabaseLockedError):
            registrar_instancia(alias)
        del permiso
        siguiente = registrar_instancia(alias)
        self.assertIsNotNone(siguiente)

    def test_fragmentos_solo_espacios_se_conservan_exactamente(self):
        store = GenerationStore(self.db)
        store.migrar()
        store.iniciar('espacios', self.cid, 'prompt')
        store.finalizar('espacios', self.cid, 'cancelada', '  \n\t')
        self.assertEqual(self.db.get_context_messages(self.cid),
                         [('user', 'prompt'), ('assistant', '  \n\t')])

    def test_recuperacion_tras_fin_inesperado_e_idempotencia(self):
        self.db.close()
        script = """
from backend.database import Database
from backend.generation_store import GenerationStore
import sys
db=Database(sys.argv[1]); s=GenerationStore(db); s.migrar()
s.iniciar('g', int(sys.argv[2]), 'prompt')
print('LISTO', flush=True)
sys.stdin.readline()
"""
        env = dict(os.environ, PYTHONPATH=ROOT, PYTHONDONTWRITEBYTECODE='1')
        p = subprocess.Popen([sys.executable, '-B', '-c', script, self.path, str(self.cid)],
                             cwd=self.tmp.name, env=env, stdin=subprocess.PIPE,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            with selectors.DefaultSelector() as selector:
                selector.register(p.stdout, selectors.EVENT_READ)
                self.assertTrue(selector.select(10), 'El proceso no publicó su estado')
                self.assertEqual(p.stdout.readline().strip(), 'LISTO')
            intento = self.proceso('from backend.database import Database; import sys; Database(sys.argv[1])', self.path)
            self.assertNotEqual(intento.returncode, 0)
            p.kill()
            p.communicate(timeout=10)
        finally:
            if p.poll() is None:
                p.kill()
                p.communicate(timeout=10)
        self.db = Database(self.path)
        store = GenerationStore(self.db)
        fila = store.obtener('g', self.cid)
        self.assertEqual(fila[4], 'interrumpida')
        self.assertIsNotNone(fila[6])
        self.assertEqual(self.db.get_messages(self.cid), [('user', 'prompt')])
        self.assertEqual(self.db.get_context_messages(self.cid), [])
        self.db.close()
        self.db = Database(self.path)
        self.assertEqual(GenerationStore(self.db).obtener('g', self.cid), fila)

    def test_tabla_incompatible_no_es_migrada(self):
        with self.db.connect() as c:
            c.execute('CREATE TABLE generations (generation_id TEXT PRIMARY KEY, contenido TEXT)')
            c.execute("INSERT INTO generations VALUES ('a', 'conservar')")
        store = GenerationStore(self.db)
        with self.assertRaises(GenerationSchemaError):
            store.disponible()
        with self.assertRaises(GenerationSchemaError):
            store.migrar()
        with self.db.connect() as c:
            self.assertEqual(c.execute('SELECT * FROM generations').fetchall(), [('a', 'conservar')])
            self.assertIsNone(c.execute("SELECT name FROM sqlite_schema WHERE name='generation_schema'").fetchone())

    def test_version_superior_y_trigger_alterado_rechazados(self):
        store = GenerationStore(self.db)
        store.migrar()
        with self.db.connect() as c:
            c.execute('UPDATE generation_schema SET version=99')
        with self.assertRaises(GenerationSchemaVersionError):
            store.disponible()
        with self.db.connect() as c:
            c.execute('UPDATE generation_schema SET version=1')
            c.execute('DROP TRIGGER generations_validate_insert')
            c.execute('CREATE TRIGGER generations_validate_insert BEFORE INSERT ON generations BEGIN SELECT 1; END')
        with self.assertRaises(GenerationSchemaError):
            store.disponible()

    def test_actualizacion_mensaje_asociado_protegida(self):
        store = GenerationStore(self.db)
        store.migrar()
        store.iniciar('x', self.cid, 'p')
        with self.db.connect() as c:
            mid = c.execute("SELECT prompt_message_id FROM generations WHERE generation_id='x'").fetchone()[0]
            with self.assertRaises(sqlite3.IntegrityError):
                c.execute("UPDATE messages SET role='assistant' WHERE id=?", (mid,))
        self.assertEqual(store.obtener('x', self.cid)[4], 'generando')

    def test_entrada_cli_y_gui_respetan_mismo_bloqueo(self):
        directorio = os.path.join(self.tmp.name, 'data')
        os.makedirs(directorio)
        otra = Database(os.path.join(directorio, 'conversations.db'))
        env = dict(os.environ, PYTHONPATH=ROOT, QT_QPA_PLATFORM='offscreen', PYTHONDONTWRITEBYTECODE='1')
        try:
            cli = subprocess.run([sys.executable, '-B', os.path.join(ROOT, 'main.py')],
                                 cwd=self.tmp.name, env=env, capture_output=True, text=True, timeout=10)
            self.assertEqual(cli.returncode, 1)
            self.assertIn('ya está utilizando esta base', cli.stderr)
            gui = self.proceso("from gui import main_window as m; m.QMessageBox.critical=lambda *a: print(a[-1]); raise SystemExit(m.iniciar_gui())")
            self.assertEqual(gui.returncode, 1)
            self.assertIn('ya está utilizando esta base', gui.stdout)
        finally:
            otra.close()

    def test_entradas_cli_y_gui_abren_y_cierran_base_temporal(self):
        env = dict(os.environ, PYTHONPATH=ROOT, QT_QPA_PLATFORM='offscreen', PYTHONDONTWRITEBYTECODE='1')
        cli = subprocess.run([sys.executable, '-B', os.path.join(ROOT, 'main.py')],
                             cwd=self.tmp.name, env=env, input='/salir\n',
                             capture_output=True, text=True, timeout=15)
        self.assertEqual(cli.returncode, 0, cli.stderr)
        gui = self.proceso("""
from gui import main_window as m
mostrar=m.MainWindow.show
def abrir_y_cerrar(ventana):
    mostrar(ventana)
    m.QTimer.singleShot(0, ventana.close)
m.MainWindow.show=abrir_y_cerrar
raise SystemExit(m.iniciar_gui())
""")
        self.assertEqual(gui.returncode, 0, gui.stderr)
        reabierta = Database(os.path.join(self.tmp.name, 'data', 'conversations.db'))
        try:
            with reabierta.connect() as c:
                self.assertEqual(c.execute('PRAGMA integrity_check').fetchone(), ('ok',))
                self.assertEqual(c.execute('PRAGMA foreign_key_check').fetchall(), [])
        finally:
            reabierta.close()

    def test_huerfanos_historicos_bloquean_migracion_sin_repararlos(self):
        with sqlite3.connect(self.path) as c:
            c.execute('PRAGMA foreign_keys=OFF')
            c.execute("INSERT INTO messages(conversation_id,role,content) VALUES (9999,'user','huérfano')")
        with self.assertRaises(GenerationSchemaError):
            GenerationStore(self.db).migrar()
        with self.db.connect() as c:
            self.assertEqual(c.execute('SELECT count(*) FROM messages WHERE conversation_id=9999').fetchone(), (1,))
            self.assertTrue(c.execute('PRAGMA foreign_key_check').fetchall())
            self.assertIsNone(c.execute("SELECT name FROM sqlite_schema WHERE name='generations'").fetchone())

    def test_limites_contexto_filtran_antes_de_recortar(self):
        store = GenerationStore(self.db)
        store.migrar()
        memoria = Memory(self.db, {'role': 'system', 'content': 's'}, None)
        for indice in range(40):
            self.db.save_message(self.cid, 'user' if indice % 2 == 0 else 'assistant', str(indice))
            if indice in (18, 20):
                gid = 'cancelada' + str(indice)
                store.iniciar(gid, self.cid, 'NO ENVIAR ' + gid)
                store.finalizar(gid, self.cid, 'cancelada', '')
            if indice + 1 in (19, 20, 21, 40):
                contexto = memoria.cargar_memoria(self.cid, max_messages=20)
                self.assertLessEqual(len(contexto) - 1, 20)
                self.assertFalse(any('NO ENVIAR' in m['content'] for m in contexto))
                nuevo = memoria.limitar_memoria(contexto + [{'role': 'user', 'content': 'NUEVO'}])
                self.assertEqual(nuevo[-1]['content'], 'NUEVO')
        self.assertEqual(len(self.db.get_messages(self.cid)), 42)
        self.assertEqual(len(self.db.get_context_messages(self.cid)), 40)

    def test_resumen_filtra_cancelado_y_contador_cuenta_registros(self):
        store = GenerationStore(self.db)
        store.migrar()
        llamadas = []
        class Cliente:
            async def chat(self, mensajes, **kwargs):
                llamadas.append(mensajes)
                return 'resumen nuevo'
        memoria = Memory(self.db, {'role': 'system', 'content': 's'}, Cliente())
        self.db.save_summary(self.cid, 'resumen previo')
        for indice in range(42):
            self.db.save_message(self.cid, 'user' if indice % 2 == 0 else 'assistant', str(indice))
            if indice == 4:
                store.iniciar('x', self.cid, 'PROMPT CANCELADO PRIVADO')
                store.finalizar('x', self.cid, 'cancelada', '')
        contexto = memoria.cargar_memoria(self.cid)
        asyncio.run(memoria.generar_resumen(self.cid, contexto))
        self.assertEqual(len(llamadas), 1)
        self.assertNotIn('PROMPT CANCELADO PRIVADO', llamadas[0][1]['content'])
        self.assertEqual(self.db.get_summary_message_count(self.cid), 43)

    def test_resumen_no_invoca_modelo_sin_mensajes_antiguos_validos(self):
        store = GenerationStore(self.db)
        store.migrar()
        for indice in range(20):
            store.iniciar(str(indice), self.cid, 'omitido')
            store.finalizar(str(indice), self.cid, 'cancelada', '')
        class Cliente:
            async def chat(self, *args, **kwargs):
                raise AssertionError('No debe solicitar un resumen vacío')
        memoria = Memory(self.db, {'role': 'system', 'content': 's'}, Cliente())
        asyncio.run(memoria.generar_resumen(self.cid, memoria.cargar_memoria(self.cid)))
        self.assertEqual(self.db.get_summary_message_count(self.cid), 0)

    def test_base_historica_con_columnas_faltantes(self):
        antigua = os.path.join(self.tmp.name, 'historica.sqlite')
        with sqlite3.connect(antigua) as c:
            c.execute('CREATE TABLE conversations (id INTEGER PRIMARY KEY, title TEXT NOT NULL, created_at TIMESTAMP)')
            c.execute('CREATE TABLE messages (id INTEGER PRIMARY KEY, conversation_id INTEGER NOT NULL, role TEXT NOT NULL, content TEXT NOT NULL, created_at TIMESTAMP, FOREIGN KEY(conversation_id) REFERENCES conversations(id))')
            c.execute('CREATE TABLE memory (id INTEGER PRIMARY KEY, category TEXT, key TEXT, value TEXT, importance INTEGER, created_at TIMESTAMP, updated_at TIMESTAMP)')
            c.execute('CREATE TABLE conversation_files (id INTEGER PRIMARY KEY, conversation_id INTEGER NOT NULL, original_name TEXT, stored_path TEXT, char_count INTEGER, created_at TIMESTAMP, FOREIGN KEY(conversation_id) REFERENCES conversations(id))')
            c.execute("INSERT INTO conversations VALUES (11,'histórica','2020-01-01')")
            c.execute("INSERT INTO messages VALUES (13,11,'user','contenido','2020-01-02')")
            c.execute("INSERT INTO memory VALUES (17,'categoría','clave','valor',3,'2020-01-03','2020-01-04')")
            c.execute("INSERT INTO conversation_files VALUES (19,11,'archivo','ruta',7,'2020-01-05')")
        db = Database(antigua)
        try:
            GenerationStore(db).migrar()
            with db.connect() as c:
                self.assertEqual(c.execute('SELECT id,title,created_at,summary,summary_message_count FROM conversations').fetchone(), (11,'histórica','2020-01-01','',0))
                self.assertEqual(c.execute('SELECT * FROM messages').fetchone(), (13,11,'user','contenido','2020-01-02'))
                self.assertEqual(c.execute('SELECT id,value,created_at,updated_at FROM memory').fetchone(), (17,'valor','2020-01-03','2020-01-04'))
                self.assertEqual(c.execute('SELECT id,original_name,stored_path,created_at,after_message_id FROM conversation_files').fetchone(), (19,'archivo','ruta','2020-01-05',None))
                self.assertEqual(c.execute('PRAGMA integrity_check').fetchone(), ('ok',))
                self.assertEqual(c.execute('PRAGMA foreign_key_check').fetchall(), [])
        finally:
            db.close()
