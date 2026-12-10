import os
import tempfile
import unittest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PySide6.QtWidgets import QApplication
from PySide6.QtCore import QSettings
from backend.database import Database
from backend.document_references import validar_citas, guardar_referencias, leer_referencias
from gui.chat_bubble import ChatBubble
from gui.config_service import ConfigService, validar_limites, LIMITES_DOCUMENTOS
from gui.controller import calcular_presupuesto_documental
from backend.document_service import DocumentService
from types import SimpleNamespace

APP = QApplication.instance() or QApplication([])


class ReferenciasDocumentales(unittest.TestCase):
    def test_persistencia_aislamiento_y_copia(self):
        fuentes = [{'id': 'F1', 'nombre': 'primero.pdf', 'pagina': 3},
                   {'id': 'F2', 'nombre': 'segundo.pdf', 'pagina': 8}]
        referencias = validar_citas('Dato [F1] y cita inventada [F99]', fuentes)
        self.assertEqual([f['citada'] for f in referencias], [True, False])
        with tempfile.TemporaryDirectory() as ruta:
            db = Database(os.path.join(ruta, 'temporal.db'))
            try:
                uno, dos = db.create_conversation('uno'), db.create_conversation('dos')
                mensaje = db.save_message(uno, 'assistant', 'Dato [F1] y cita inventada [F99]')
                guardar_referencias(db, uno, mensaje, referencias)
                self.assertEqual(leer_referencias(db, uno)[mensaje], referencias)
                self.assertEqual(leer_referencias(db, dos), {})
                burbuja = ChatBubble('Dato [F1] y cita inventada [F99]', 'assistant')
                burbuja.establecer_referencias(leer_referencias(db, uno)[mensaje])
                burbuja.copiar_respuesta('plano')
                texto = APP.clipboard().text()
                self.assertIn('primero.pdf, página 3', texto)
                self.assertIn('segundo.pdf, página 8', texto)
                self.assertNotIn('[F99] · citada', texto)
                self.assertIn('Respaldo semántico no verificado', burbuja.fuentes_documentales.layout_fuentes.itemAt(burbuja.fuentes_documentales.layout_fuentes.count() - 1).widget().text())
                APP.clipboard().clear()
                burbuja.close()
                with db.connect() as con:
                    self.assertEqual(con.execute('PRAGMA foreign_key_check').fetchall(), [])
                    self.assertEqual(con.execute('PRAGMA integrity_check').fetchone(), ('ok',))
            finally:
                db.close()

    def test_limites_validan_y_persisten(self):
        with tempfile.TemporaryDirectory() as ruta:
            settings = QSettings(os.path.join(ruta, 'config.ini'), QSettings.Format.IniFormat)
            servicio = ConfigService(settings, SimpleNamespace(base_url='http://127.0.0.1:1234/v1', model='chat'))
            limites = dict(LIMITES_DOCUMENTOS, fragmento=512, solapamiento=64, contexto=16000)
            servicio.guardar_limites_documentos(limites)
            self.assertEqual(servicio.cargar_limites_documentos(), limites)
            with self.assertRaises(ValueError):
                validar_limites(dict(limites, solapamiento=512))
            with self.assertRaises(ValueError):
                validar_limites(dict(limites, reserva=16000))

    def test_presupuesto_incluye_mensajes_y_cambia_identidad_indice(self):
        limites = dict(LIMITES_DOCUMENTOS)
        vacio = calcular_presupuesto_documental([{'role': 'system', 'content': 'instrucciones'}], limites)
        largo = calcular_presupuesto_documental([{'role': 'system', 'content': 'instrucciones'},
                                                {'role': 'user', 'content': 'x' * 9000}], limites)
        self.assertGreater(vacio, 0)
        self.assertEqual(largo, 0)
        servicio = DocumentService()
        original = servicio._configuracion()
        servicio.limites['fragmento'] = 512
        self.assertNotEqual(servicio._configuracion(), original)

class AtomicidadReferencias(unittest.TestCase):
    def test_fallo_al_finalizar_revierte_referencias_ya_insertadas(self):
        import sqlite3
        from backend.generation_store import GenerationStore
        from backend.document_references import crear_tabla_referencias
        with tempfile.TemporaryDirectory() as ruta:
            db = Database(os.path.join(ruta, 'temporal.db'))
            try:
                cid = db.create_conversation('prueba')
                store = GenerationStore(db)
                store.migrar()
                store.iniciar('g', cid, 'pregunta')
                with db.connect() as con:
                    crear_tabla_referencias(con)
                    con.execute("CREATE TRIGGER fallo_terminal BEFORE UPDATE ON generations BEGIN SELECT RAISE(ABORT, 'fallo terminal'); END")
                with self.assertRaises(sqlite3.IntegrityError):
                    store.finalizar('g', cid, 'completa', 'respuesta [F1]', referencias=[{'id': 'F1'}])
                self.assertEqual(store.obtener('g', cid)[4], 'generando')
                self.assertEqual(db.get_messages(cid), [('user', 'pregunta')])
                self.assertEqual(leer_referencias(db, cid), {})
            finally:
                db.close()

    def test_fallo_revierte_respuesta_historica(self):
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as ruta:
            db = Database(os.path.join(ruta, 'temporal.db'))
            try:
                cid = db.create_conversation('prueba')
                with patch('backend.document_references.guardar_referencias_en_transaccion', side_effect=RuntimeError('fallo inducido')):
                    with self.assertRaises(RuntimeError):
                        db.save_message(cid, 'assistant', 'respuesta', referencias=[{'id': 'F1'}])
                self.assertEqual(db.get_messages(cid), [])
            finally:
                db.close()

    def test_fallo_revierte_respuesta_y_generacion(self):
        from backend.generation_store import GenerationStore
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as ruta:
            db = Database(os.path.join(ruta, 'temporal.db'))
            try:
                cid = db.create_conversation('prueba')
                store = GenerationStore(db)
                store.migrar()
                store.iniciar('g', cid, 'pregunta')
                fuentes = [{'id': 'F1', 'nombre': 'a.pdf', 'pagina': 1, 'citada': True}]
                with patch('backend.document_references.guardar_referencias_en_transaccion', side_effect=RuntimeError('fallo inducido')):
                    with self.assertRaisesRegex(RuntimeError, 'fallo inducido'):
                        store.finalizar('g', cid, 'completa', 'respuesta [F1]', referencias=fuentes)
                self.assertEqual(store.obtener('g', cid)[4], 'generando')
                self.assertEqual(db.get_messages(cid), [('user', 'pregunta')])
                estado, mid = store.finalizar('g', cid, 'completa', 'respuesta [F1]', referencias=fuentes)
                self.assertEqual((estado, store.finalizar('g', cid, 'completa', 'otra', referencias=fuentes)), ('completa', ('completa', mid)))
                self.assertEqual(leer_referencias(db, cid)[mid], fuentes)
                with db.connect() as con:
                    self.assertEqual(con.execute('PRAGMA foreign_key_check').fetchall(), [])
                    self.assertEqual(con.execute('PRAGMA integrity_check').fetchone(), ('ok',))
            finally:
                db.close()
