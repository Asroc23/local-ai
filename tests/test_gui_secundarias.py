"""Integración GUI con una base temporal y un modelo completamente simulado."""
import asyncio
import os
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from contextlib import closing
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from backend.command_service import CommandService
from backend.conversation import ConversationService
from backend.database import Database
from backend.generation_store import GenerationStore
from backend.memory import Memory
from backend.memory_service import MemoryService
from backend.summary_service import SummaryService
from gui.main_window import MainWindow
from gui import performance
from test_instrumentacion_rendimiento import controlador_simulado

APP = QApplication.instance() or QApplication([])


def esperar(condicion, limite=8):
    fin = time.monotonic() + limite
    while not condicion():
        if time.monotonic() > fin:
            raise AssertionError('No se cumplió la condición esperada')
        QTest.qWait(5)


class GuiSecundarias(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Database(os.path.join(self.tmp.name, 'temporal.sqlite'))
        GenerationStore(self.db).migrar()
        self.cid = self.db.create_conversation('primera')
        self.cid2 = self.db.create_conversation('segunda')
        self.liberar = threading.Event()
        self.memoria_activa = threading.Event()
        self.orden = []
        c, _ = controlador_simulado('')
        self.c = c
        c.conversation = ConversationService(self.db)
        c.command_service = CommandService(c.conversation, None, c.system_message)
        memoria = Memory(self.db, c.system_message, None)
        c.memory_service = MemoryService(memoria)
        c.command_service.memory_service = c.memory_service
        c.summary_service = SummaryService(memoria)
        c.conversation_id = self.cid
        c.messages = c.memory_service.cargar_memoria(self.cid)
        c.limpiar_documento = lambda: None
        async def modelo(mensajes):
            prompt = mensajes[-1]['content']
            self.orden.append('principal:' + prompt)
            yield 'respuesta:' + prompt
        async def extraer(prompt):
            self.orden.append('memoria:' + prompt)
            if prompt == 'uno':
                self.memoria_activa.set()
                while not self.liberar.is_set():
                    await asyncio.sleep(.005)
            return {'guardar': False}
        c.llm_service = SimpleNamespace(chat_stream=modelo)
        c.memory_extractor = SimpleNamespace(analizar=extraer)
        original = c._actualizar_resumen
        async def resumen(trabajo):
            self.orden.append('resumen:' + str(trabajo.conversation_id))
            return await original(trabajo)
        c._actualizar_resumen = resumen
        with patch('gui.main_window.GUIController', return_value=c):
            self.w = MainWindow()
        self.w.show()

    def tearDown(self):
        self.liberar.set()
        try:
            esperar(lambda: self.w._trabajo_actual is None and self.w._generacion_activa is None)
            self.w.close()
            self.w.deleteLater()
            APP.processEvents()
            with closing(sqlite3.connect(self.db.db_path)) as con:
                self.assertEqual(con.execute('PRAGMA integrity_check').fetchone(), ('ok',))
                self.assertEqual(con.execute('PRAGMA foreign_key_check').fetchall(), [])
                self.assertEqual(con.execute("SELECT count(*) FROM generations WHERE status='generando'").fetchone(), (0,))
        finally:
            self.db.close()
            self.tmp.cleanup()

    def enviar(self, texto):
        self.w.entrada.setText(texto)
        self.w.enviar_mensaje()

    def cambiar(self, cid):
        self.w.cargar_conversaciones()
        for i in range(self.w.historial.count()):
            item = self.w.historial.item(i)
            if item.data(256) == cid:
                self.w.seleccionar_conversacion(item)
                return
        self.fail('conversación no encontrada')

    def test_prioridad_y_navegacion_con_memoria_bloqueada(self):
        self.enviar('uno')
        esperar(lambda: self.memoria_activa.is_set() and self.w._generacion_activa is None)
        self.assertEqual(self.db.get_messages(self.cid), [('user', 'uno'), ('assistant', 'respuesta:uno')])
        self.assertTrue(self.w.entrada.isEnabled())
        self.assertTrue(self.w.historial.isEnabled())
        self.assertEqual(self.w._estado_generacion, 'disponible')
        self.assertEqual(self.w.burbuja_ia.content, 'respuesta:uno')
        self.cambiar(self.cid2)
        self.enviar('dos')
        self.assertEqual(self.w._estado_generacion, 'esperando')
        self.assertEqual(self.w.burbuja_ia.indicador_generacion.texto.text(), 'Esperando turno...')
        self.assertTrue(self.w.burbuja_ia.indicador_generacion.puntos.timer.isActive())
        self.assertTrue(self.w.burbuja_ia.control_copia.isHidden())
        self.assertNotIn('principal:dos', self.orden)
        self.liberar.set()
        esperar(lambda: self.w._generacion_activa is None and self.w._trabajo_actual is None)
        self.assertLess(self.orden.index('principal:dos'), self.orden.index('resumen:' + str(self.cid)))
        self.assertEqual(self.db.get_messages(self.cid2), [('user', 'dos'), ('assistant', 'respuesta:dos')])
        self.assertEqual(self.c.conversation_id, self.cid2)

    def test_cancelar_en_espera(self):
        self.enviar('uno')
        esperar(lambda: self.memoria_activa.is_set() and self.w._generacion_activa is None)
        self.cambiar(self.cid2)
        self.enviar('dos')
        indicador = self.w.burbuja_ia.indicador_generacion
        self.assertEqual(indicador.texto.text(), 'Esperando turno...')
        self.w._accion_enviar_stop()
        self.assertFalse(indicador.puntos.timer.isActive())
        self.assertIsNone(self.w._generacion_activa)
        self.liberar.set()
        esperar(lambda: self.w._trabajo_actual is None)
        self.assertNotIn('principal:dos', self.orden)
        self.assertEqual(self.db.get_messages(self.cid2), [])

    def test_eliminacion_descarta_resumen_y_memoria_tardia(self):
        async def extraer(prompt):
            self.memoria_activa.set()
            while not self.liberar.is_set():
                await asyncio.sleep(.005)
            return {'guardar': True, 'category': 'proyectos', 'key': 'clave', 'value': 'valor'}
        self.c.memory_extractor.analizar = extraer
        self.enviar('uno')
        esperar(lambda: self.memoria_activa.is_set() and self.w._generacion_activa is None)
        self.w.cargar_conversaciones()
        from PySide6.QtWidgets import QDialog
        for i in range(self.w.historial.count()):
            item = self.w.historial.item(i)
            if item.data(256) == self.cid:
                self.w.historial.setCurrentItem(item)
                break
        with patch('gui.main_window.ConfirmDialog.exec', return_value=QDialog.DialogCode.Accepted):
            self.w.eliminar_conversacion()
        self.assertIn('descartaron', self.w.statusBar().currentMessage())
        self.liberar.set()
        esperar(lambda: self.w._trabajo_actual is None)
        self.assertEqual(self.db.get_memories(), [])
        self.assertNotIn('resumen:' + str(self.cid), self.orden)

    def test_error_secundario_no_bloquea_la_siguiente_solicitud(self):
        async def falla(prompt):
            raise RuntimeError('fallo sintético')
        self.c.memory_extractor.analizar = falla
        self.enviar('uno')
        esperar(lambda: self.w._generacion_activa is None and self.w._trabajo_actual is None)
        self.assertIn('memoria', self.w.statusBar().currentMessage())
        self.cambiar(self.cid2)
        self.enviar('dos')
        esperar(lambda: self.w._generacion_activa is None and self.w._trabajo_actual is None)
        self.assertEqual(self.db.get_messages(self.cid2)[-1], ('assistant', 'respuesta:dos'))

    def test_senales_obsoletas_no_alteran_solicitud_en_espera(self):
        self.enviar('uno')
        anterior = self.w._generacion_activa
        esperar(lambda: self.memoria_activa.is_set() and self.w._generacion_activa is None)
        self.cambiar(self.cid2)
        self.enviar('dos')
        actual = self.w._generacion_activa
        self.w.mostrar_fragmento(*anterior, 'obsoleto')
        self.w._principal_persistida(*anterior)
        self.assertEqual(self.w._generacion_activa, actual)
        self.assertNotIn('obsoleto', self.w._texto_respuesta)
        self.liberar.set()
        esperar(lambda: self.w._generacion_activa is None and self.w._trabajo_actual is None)
        self.assertEqual(self.db.get_messages(self.cid2)[-1], ('assistant', 'respuesta:dos'))

    def _bloqueo_externo(self):
        root = os.path.dirname(os.path.dirname(__file__))
        env = dict(os.environ, PYTHONPATH=root, PYTHONDONTWRITEBYTECODE='1')
        resultado = subprocess.run([sys.executable, '-B', '-c',
            'from backend.database_lock import adquirir; import sys; adquirir(sys.argv[1])',
            self.db.db_path], env=env, capture_output=True, text=True, timeout=10)
        return resultado.returncode

    def _configurar_cierre(self):
        self.c.local_ai = SimpleNamespace(db=self.db)
        self.cancelada = threading.Event()
        self.limpieza = threading.Event()

    async def _esperar_cancelacion_y_limpieza(self):
        try:
            while True:
                await asyncio.sleep(.005)
        except asyncio.CancelledError:
            self.cancelada.set()
            while not self.limpieza.is_set():
                await asyncio.sleep(.005)
            raise

    def _comprobar_cierre_pendiente(self, worker):
        terminado = threading.Event()
        worker.finished.connect(terminado.set)
        self.assertFalse(self.w.close())
        esperar(self.cancelada.is_set)
        self.assertTrue(self.w._cerrando)
        self.assertIn('Cierre en progreso', self.w.statusBar().currentMessage())
        self.assertFalse(self.w.entrada.isEnabled())
        self.assertTrue(worker.isRunning())
        self.assertIsNotNone(self.db._database_lock)
        self.assertNotEqual(self._bloqueo_externo(), 0)
        self.limpieza.set()
        esperar(lambda: not self.w.isVisible())
        self.assertTrue(terminado.is_set())
        self.assertIsNone(self.db._database_lock)
        self.assertEqual(self._bloqueo_externo(), 0)

    def test_cierre_durante_principal_conserva_parcial_y_bloqueo(self):
        self._configurar_cierre()
        listo = threading.Event()
        async def principal(_):
            yield 'parcial'
            listo.set()
            await self._esperar_cancelacion_y_limpieza()
        self.c.llm_service.chat_stream = principal
        self.enviar('uno')
        esperar(listo.is_set)
        worker = self.w.worker
        self._comprobar_cierre_pendiente(worker)
        with sqlite3.connect(self.db.db_path) as con:
            self.assertEqual(con.execute('SELECT status FROM generations').fetchone(), ('cancelada',))
            self.assertEqual(con.execute("SELECT content FROM messages WHERE role='assistant'").fetchone(), ('parcial',))

    def test_cierre_durante_memoria_descarta_principal_pendiente(self):
        self._configurar_cierre()
        async def extraer(_):
            self.memoria_activa.set()
            await self._esperar_cancelacion_y_limpieza()
        self.c.memory_extractor.analizar = extraer
        self.enviar('uno')
        esperar(lambda: self.memoria_activa.is_set() and self.w._generacion_activa is None)
        worker = self.w._worker_secundario
        self.cambiar(self.cid2)
        self.enviar('dos')
        self._comprobar_cierre_pendiente(worker)
        self.assertNotIn('principal:dos', self.orden)
        with sqlite3.connect(self.db.db_path) as con:
            self.assertEqual(con.execute('SELECT count(*) FROM generations').fetchone(), (1,))

    def test_cierre_durante_resumen(self):
        self._configurar_cierre()
        listo = threading.Event()
        async def extraer(_):
            return {'guardar': False}
        async def resumen(_):
            listo.set()
            await self._esperar_cancelacion_y_limpieza()
        self.c.memory_extractor.analizar = extraer
        self.c._actualizar_resumen = resumen
        self.enviar('uno')
        esperar(listo.is_set)
        worker = self.w._worker_secundario
        self._comprobar_cierre_pendiente(worker)

    def test_metricas_disponibilidad_y_workers_sin_contenido(self):
        lineas = []
        with patch.dict(os.environ, {'LOCAL_AI_PERF': '1'}), \
             patch.object(performance._LOG, 'warning', side_effect=lambda fmt, *args: lineas.append(fmt % args)):
            self.enviar('uno')
            generacion = self.w._generacion_activa[0]
            esperar(lambda: self.memoria_activa.is_set() and self.w._generacion_activa is None)
            self.assertTrue(self.w.entrada.isEnabled())
            with performance._LOCK:
                marcas = performance._SESIONES[generacion]['marcas'].copy()
            for nombre in ('persistencia', 'finalizacion_visual', 'puntos_ocultos',
                           'escritura_habilitada', 'envio_disponible', 'inicio_memoria'):
                self.assertIn(nombre, marcas)
            self.assertGreaterEqual(marcas['escritura_habilitada'], marcas['persistencia'])
            self.liberar.set()
            esperar(lambda: self.w._trabajo_actual is None and bool(lineas))
            linea = lineas[-1]
            for nombre in ('persistencia_a_escritura_ms', 'persistencia_a_finalizacion_visual_ms',
                           'persistencia_a_envio_disponible_ms', 'espera_solicitud_ms',
                           'inicio_memoria_desde_envio_ms', 'fin_memoria_desde_envio_ms',
                           'inicio_resumen_desde_envio_ms', 'fin_resumen_desde_envio_ms',
                           'fin_worker_memoria_desde_envio_ms', 'fin_worker_resumen_desde_envio_ms'):
                self.assertIn(nombre + '=', linea)
            self.assertNotIn('respuesta:uno', linea)
            print('MEDICION_GUI ' + linea)

    def test_metricas_desactivadas_por_defecto(self):
        with patch.dict(os.environ, {'LOCAL_AI_PERF': '0'}):
            self.enviar('uno')
            generacion = self.w._generacion_activa[0]
            esperar(lambda: self.memoria_activa.is_set() and self.w._generacion_activa is None)
            with performance._LOCK:
                self.assertNotIn(generacion, performance._SESIONES)
            self.liberar.set()
