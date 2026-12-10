import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication, QWidget, QLabel
from gui.config_service import ConfigService, validar
from gui.settings_window import SettingsWindow, ModelQuery, EmbeddingQuery
from backend.secondary_coordinator import Coordinador, Trabajo

APP = QApplication.instance() or QApplication([])


class Ventana(QWidget):
    def __init__(self, settings):
        super().__init__()
        self.client = SimpleNamespace(base_url='http://servidor:1234/v1', model='modelo-a')
        self.config_service = ConfigService(settings, self.client)
        self.tema = 'claro'
        self.modelo_chat = QLabel()
        self._consultas_modelos = set()
        self.coordinador = Coordinador()
    def operaciones_pendientes(self): return self.coordinador.ocupado()
    def aplicar_tema(self): pass
    def _completar_cierre_si_seguro(self): pass


class UI8Tests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.settings = QSettings(os.path.join(self.temp.name, 'settings.ini'), QSettings.Format.IniFormat)
        self.env = patch.dict(os.environ, {'LOCAL_AI_CONFIG_OVERRIDE': '0'})
        self.env.start()
        self.v = Ventana(self.settings)
        self.d = SettingsWindow(self.v)
        self.d.show()
        APP.processEvents()

    def tearDown(self):
        self.d.close()
        self.v.close()
        APP.processEvents()
        self.env.stop()
        self.temp.cleanup()

    def test_validacion_host_puerto_y_modelo(self):
        for host, puerto, modelo in [('http://x', 80, 'm'), ('300.1.1.1', 80, 'm'), ('ok', 0, 'm'), ('ok', 65536, 'm'), ('ok', 'x', 'm'), ('ok', 80, '')]:
            with self.subTest(host=host, puerto=puerto):
                with self.assertRaises(ValueError): validar(host, puerto, modelo)
        self.assertEqual(validar('::1', 1234, 'modelo').url, 'http://[::1]:1234/v1')

    def test_preferencias_documentales_y_prueba_simulada(self):
        self.d.rag_activo.setChecked(False)
        self.d.modelo_embeddings.setText('modelo-vectorial')
        self.d.aplicar()
        self.assertEqual(self.v.config_service.cargar_documentos(), (False, 'modelo-vectorial'))
        salida = []
        async def simular(*args, **kwargs):
            return [[0.] * 768]
        with patch('backend.document_embeddings.embeddings', side_effect=simular):
            consulta = EmbeddingQuery(1, validar('host', 80, 'chat'), 'modelo-vectorial')
            consulta.resultado.connect(lambda *datos: salida.append(datos))
            consulta.run()
        self.assertEqual(salida, [(1, None)])

    def test_persistencia_y_reapertura(self):
        self.d.host.setText('172.16.0.40')
        self.d.puerto.setText('1235')
        self.d.modelo.setEditText('nuevo/modelo')
        self.d.aplicar()
        self.assertEqual(self.v.client.base_url, 'http://172.16.0.40:1235/v1')
        self.assertEqual(self.v.client.model, 'nuevo/modelo')
        self.assertEqual(self.v.modelo_chat.text(), 'nuevo/modelo')
        servicio = ConfigService(self.settings, SimpleNamespace(base_url='http://otro:5/v1', model='x'))
        self.assertEqual(servicio.cargar().modelo, 'nuevo/modelo')

    def test_override_lanzador_tiene_prioridad(self):
        self.v.config_service.guardar(validar('guardado', 9, 'guardado'))
        with patch.dict(os.environ, {'LOCAL_AI_CONFIG_OVERRIDE':'1'}):
            s = ConfigService(self.settings, SimpleNamespace(base_url='http://lanzador:7/v1', model='explicito'))
            self.assertEqual(s.cargar().host, 'lanzador')
            s.guardar(validar('sesion', 8, 'nuevo'))
            self.assertEqual(s.cargar().host, 'sesion')
            self.assertEqual(ConfigService(self.settings, SimpleNamespace(base_url='http://lanzador:7/v1', model='explicito')).cargar().host, 'lanzador')

    def test_cancelar_y_restablecer(self):
        self.d.host.setText('no-guardado')
        self.d.reject()
        self.assertEqual(self.v.config_service.cargar().host, 'servidor')
        self.d.restablecer()
        self.assertEqual(self.d.host.text(), 'servidor')

    def test_trabajos_pendientes_bloquean_aplicacion(self):
        self.v.coordinador.agregar(Trabajo('memoria', 'g', 1))
        self.d.modelo.setEditText('nuevo')
        self.d.aplicar()
        self.assertIn('activas o pendientes', self.d.error.text())
        self.assertEqual(self.v.client.model, 'modelo-a')
        self.assertEqual(self.v.config_service.cargar().modelo, 'modelo-a')

    def test_respuesta_tardia_y_error_no_reemplazan_lista(self):
        self.d.token = 3
        self.d.recibir(2, [('antiguo', False)], None)
        self.assertEqual(self.d.modelo.count(), 1)
        self.d.recibir(3, None, 'servidor inaccesible')
        self.assertEqual(self.d.modelo.currentText(), 'modelo-a')
        self.assertIn('inaccesible', self.d.estado.text())
        self.d.recibir(3, [('exacto', False), ('vector', True)], None)
        self.assertEqual([self.d.modelo.itemText(i) for i in range(self.d.modelo.count())], ['exacto', 'vector'])
        self.assertTrue(self.d.modelo.itemData(1)['embedding'])
        self.assertEqual(self.d.modelo.currentText(), 'modelo-a')

    def test_tema_guardado_y_cancelado(self):
        self.d.tema.setCurrentIndex(1)
        self.d.reject()
        self.assertEqual(self.v.tema, 'claro')
        self.d.aplicar()
        self.assertEqual(self.v.tema, 'oscuro')

    def test_consulta_inaccesible_devuelve_error(self):
        class Inaccesible:
            base_url = ''
            async def get_models(self): raise ConnectionError('sin conexión')
        salida = []
        with patch('gui.settings_window.LMStudioClient', Inaccesible):
            w = ModelQuery(10, validar('host', 80, 'modelo'))
            w.resultado.connect(lambda *x: salida.append(x))
            w.run()
        self.assertIsNone(salida[0][1])
        self.assertIn('sin conexión', salida[0][2])
        self.assertEqual(self.v.client.model, 'modelo-a')

    def test_cambio_modelo_conserva_cliente_y_conversaciones(self):
        referencias = [self.v.client, self.v.client]
        from backend.database import Database
        db = Database(os.path.join(self.temp.name, 'conversaciones.sqlite'))
        try:
            cid = db.create_conversation('Historial')
            db.save_message(cid, 'user', 'texto previo')
            self.d.modelo.setEditText('nuevo')
            self.d.aplicar()
            self.assertIs(referencias[0], self.v.client)
            self.assertEqual(referencias[1].model, 'nuevo')
            self.assertEqual(db.get_messages(cid), [('user', 'texto previo')])
        finally:
            db.close()

    def test_consulta_respuesta_invalida_y_embedding_explicito(self):
        class Cliente:
            base_url = ''
            async def get_models(self): return {'data': [{'id':'vector', 'type':'embedding'}, {'id':'chat'}]}
        salida = []
        with patch('gui.settings_window.LMStudioClient', Cliente):
            w = ModelQuery(8, validar('host', 80, 'modelo'))
            w.resultado.connect(lambda *x: salida.append(x))
            w.run()
        self.assertEqual(salida[0][1], [('vector', True), ('chat', False)])
        class Invalido(Cliente):
            async def get_models(self): return {'data': [{'id': None}]}
        salida.clear()
        with patch('gui.settings_window.LMStudioClient', Invalido):
            w = ModelQuery(9, validar('host', 80, 'modelo'))
            w.resultado.connect(lambda *x: salida.append(x))
            w.run()
        self.assertIn('inválido', salida[0][2])
