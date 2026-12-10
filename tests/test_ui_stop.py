"""Stop con Qt real, almacenamiento temporal y recepción simulada."""
import asyncio
import os
import tempfile
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QListWidgetItem, QAbstractSlider
from backend.conversation import ConversationService
from backend.database import Database
from backend.generation_store import GenerationStore
from gui.main_window import MainWindow
from gui.chat_bubble import ChatBubble, BloqueCodigo, BloqueTabla
from test_instrumentacion_rendimiento import controlador_simulado

APP = QApplication.instance() or QApplication([])


def esperar(condicion, segundos=5):
    limite = time.monotonic() + segundos
    while not condicion() and time.monotonic() < limite:
        QTest.qWait(5)
    if not condicion():
        raise AssertionError('No se alcanzó el estado esperado')


class StopTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Database(os.path.join(self.tmp.name, 'prueba.sqlite'))
        self.store = GenerationStore(self.db)
        self.store.migrar()
        self.cid = self.db.create_conversation('conversación')
        self.c, _ = controlador_simulado('respuesta')
        self.c.conversation_id = self.cid
        self.c.conversation = ConversationService(self.db)
        self.c.local_ai = SimpleNamespace(db=self.db)
        self.patch = patch('gui.main_window.GUIController', return_value=self.c)
        self.patch.start()
        self.w = MainWindow()
        self.w.show()
        APP.processEvents()

    def tearDown(self):
        if self.w._generacion_activa is not None:
            self.w.worker.solicitar_cancelacion(*self.w._generacion_activa)
            esperar(lambda: self.w._generacion_activa is None)
        self.w.close()
        self.w.deleteLater()
        APP.clipboard().clear()
        APP.processEvents()
        self.db.close()
        self.patch.stop()
        self.tmp.cleanup()

    def iniciar(self, flujo):
        self.c.llm_service.chat_stream = flujo
        self.w.entrada.setText('pregunta')
        self.w.enviar_mensaje()
        self.assertEqual(self.w.boton_enviar.text(), '■')
        self.assertTrue(self.w.boton_enviar.isEnabled())
        return self.w.worker

    def test_espera_fragmento_y_copia_parcial(self):
        listo = threading.Event()
        liberar = threading.Event()
        async def flujo(_):
            listo.set()
            while not liberar.is_set():
                await asyncio.sleep(.005)
            yield 'respuesta visible'
            await asyncio.Event().wait()
        worker = self.iniciar(flujo)
        esperar(listo.is_set)
        burbuja = self.w.burbuja_ia
        indicador = burbuja.indicador_generacion
        self.assertFalse(indicador.isHidden())
        self.assertEqual(indicador.texto.text(), 'Generando respuesta...')
        self.assertTrue(indicador.puntos.timer.isActive())
        self.assertTrue(burbuja.control_copia.isHidden())
        self.w.mostrar_fragmento('ajena', worker.conversation_id, 'falso')
        self.assertFalse(indicador.isHidden())
        self.w.mostrar_fragmento(worker.generacion_id, worker.conversation_id, '  ')
        self.assertFalse(indicador.isHidden())
        liberar.set()
        esperar(lambda: indicador.isHidden())
        self.assertFalse(indicador.puntos.timer.isActive())
        self.assertTrue(burbuja.control_copia.isHidden())
        self.w.boton_enviar.click()
        self.assertEqual(indicador.texto.text(), 'Deteniendo respuesta...')
        esperar(lambda: self.w._generacion_activa is None)
        self.assertFalse(indicador.puntos.timer.isActive())
        self.assertFalse(burbuja.control_copia.isHidden())

    def test_respuesta_vacia_no_muestra_copia(self):
        async def flujo(_):
            if False:
                yield ''
        self.iniciar(flujo)
        burbuja = self.w.burbuja_ia
        esperar(lambda: self.w._generacion_activa is None)
        self.assertTrue(burbuja.control_copia.isHidden())
        self.assertTrue(burbuja.indicador_generacion.isHidden())
        self.assertFalse(burbuja.indicador_generacion.puntos.timer.isActive())

    def test_error_y_vacio_ocultan_indicador_y_copia(self):
        async def flujo(_):
            raise RuntimeError('fallo sintético')
            yield ''
        self.iniciar(flujo)
        burbuja = self.w.burbuja_ia
        esperar(lambda: self.w._generacion_activa is None)
        import shiboken6
        if shiboken6.isValid(burbuja):
            self.assertFalse(burbuja.indicador_generacion.puntos.timer.isActive())
            self.assertTrue(burbuja.control_copia.isHidden())
        self.assertEqual(self.w.burbuja_usuario_actual.indicador_estado.text(), 'Error de recepción')

    def test_espera_respeta_cambio_tema_y_cancela_temporizador(self):
        listo = threading.Event()
        async def flujo(_):
            listo.set()
            await asyncio.Event().wait()
            yield ''
        self.iniciar(flujo)
        esperar(listo.is_set)
        indicador = self.w.burbuja_ia.indicador_generacion
        self.w.cambiar_tema()
        self.assertFalse(indicador.isHidden())
        self.assertTrue(indicador.puntos.timer.isActive())
        self.w.boton_enviar.click()
        self.assertEqual(indicador.texto.text(), 'Deteniendo respuesta...')
        esperar(lambda: self.w._generacion_activa is None)
        import shiboken6
        if shiboken6.isValid(indicador):
            self.assertFalse(indicador.puntos.timer.isActive())

    def test_error_de_recepcion_muestra_excepcion_y_causa(self):
        from backend.lmstudio_errors import LMStudioError
        async def flujo(_):
            try:
                raise ConnectionError('conexión rechazada')
            except ConnectionError as exc:
                raise LMStudioError('No se pudo conectar') from exc
            yield ''
        self.iniciar(flujo)
        esperar(lambda: self.w._generacion_activa is None)
        texto = self.w.burbuja_usuario_actual.aviso_generacion.text()
        self.assertIn('LMStudioError: No se pudo conectar', texto)
        self.assertIn('ConnectionError: conexión rechazada', texto)
        self.assertTrue(self.w.entrada.isEnabled())

    def test_cancelacion_sin_texto_no_crea_asistente(self):
        listo = threading.Event()
        async def flujo(_):
            listo.set()
            await asyncio.Event().wait()
            yield 'inalcanzable'
        worker = self.iniciar(flujo)
        esperar(listo.is_set)
        self.w.boton_enviar.click()
        self.assertEqual(self.w._estado_generacion, 'deteniendo')
        self.assertFalse(self.w.boton_enviar.isEnabled())
        self.w._accion_enviar_stop()
        esperar(lambda: self.w._generacion_activa is None)
        self.assertEqual(worker.resultado.estado, 'cancelada')
        self.assertEqual(self.db.get_messages(self.cid), [('user', 'pregunta')])
        self.assertEqual(self.db.get_context_messages(self.cid), [])
        self.assertEqual(self.w.burbuja_usuario_actual.indicador_estado.text(), 'Generación detenida')
        self.assertEqual(self.w.boton_enviar.text(), '')
        self.assertFalse(self.w.boton_enviar.icon().isNull())
        self.assertTrue(self.w.boton_enviar.isEnabled())

    def test_cancelacion_parcial_preserva_markdown_y_estado(self):
        listo = threading.Event()
        memoria = threading.Event()
        resumen = threading.Event()
        async def extraer(_):
            memoria.set()
            return {'guardar': False}
        async def resumir(*args):
            resumen.set()
            return []
        self.c.memory_extractor.analizar = extraer
        self.c.summary_service.generar_resumen = resumir
        self.c.memory_service.contar_mensajes_conversacion = lambda _: 20
        parcial = 'Texto\n\n```python\nprint("á")\n'
        async def flujo(_):
            yield parcial
            listo.set()
            await asyncio.Event().wait()
        worker = self.iniciar(flujo)
        esperar(listo.is_set)
        self.w.boton_enviar.click()
        esperar(lambda: self.w._generacion_activa is None)
        self.assertEqual(worker.resultado.texto, parcial)
        self.assertEqual(self.db.get_messages(self.cid), [('user', 'pregunta'), ('assistant', parcial)])
        self.assertEqual(self.w.burbuja_ia.content, parcial)
        self.assertEqual(self.w.burbuja_ia.indicador_estado.text(), 'Generación detenida')
        self.assertEqual(list(self.store.estados_por_mensaje(self.cid).values()), ['cancelada'])
        self.assertFalse(memoria.is_set())
        self.assertFalse(resumen.is_set())
        contextos = []
        async def continuar(mensajes):
            contextos.extend(mensajes)
            yield 'respuesta posterior'
        self.c.llm_service.chat_stream = continuar
        self.w.entrada.setText('continuar')
        self.w.enviar_mensaje()
        esperar(lambda: self.w._generacion_activa is None)
        self.assertEqual(contextos[-2:], [{'role': 'assistant', 'content': parcial},
                                         {'role': 'user', 'content': 'continuar'}])
        self.assertEqual(self.db.get_messages(self.cid), [('user', 'pregunta'), ('assistant', parcial),
                            ('user', 'continuar'), ('assistant', 'respuesta posterior')])
        with self.db.connect() as c:
            self.assertEqual(c.execute('PRAGMA integrity_check').fetchone(), ('ok',))
            self.assertEqual(c.execute('PRAGMA foreign_key_check').fetchall(), [])

    def test_finalizando_no_permite_cancelar_memoria(self):
        listo = threading.Event()
        espera = {}
        async def extraer(_):
            espera['loop'] = asyncio.get_running_loop()
            espera['evento'] = asyncio.Event()
            listo.set()
            await espera['evento'].wait()
            return {'guardar': False}
        self.c.memory_extractor.analizar = extraer
        async def flujo(_):
            yield 'terminado'
        worker = self.iniciar(flujo)
        try:
            esperar(listo.is_set)
            esperar(lambda: self.w._estado_generacion == 'finalizando')
            self.assertFalse(self.w.boton_enviar.isEnabled())
            self.assertIsNotNone(self.w._generacion_activa)
            self.assertFalse(worker.solicitar_cancelacion(worker.generacion_id, self.cid))
        finally:
            if espera:
                espera['loop'].call_soon_threadsafe(espera['evento'].set)
        esperar(lambda: self.w._generacion_activa is None)
        self.assertEqual(worker.resultado.estado, 'completa')

    def test_senales_antiguas_y_error_sin_texto(self):
        listo = threading.Event()
        async def flujo(_):
            listo.set()
            await asyncio.Event().wait()
            yield ''
        worker = self.iniciar(flujo)
        esperar(listo.is_set)
        self.w._recepcion_completada('identidad-ajena', self.cid)
        self.w.mostrar_fragmento(worker.generacion_id, self.cid + 1, 'incorrecto')
        self.assertEqual(self.w._texto_respuesta, '')
        self.assertNotEqual(self.w._estado_generacion, 'finalizando')
        self.w.boton_enviar.click()
        esperar(lambda: self.w._generacion_activa is None)

    def test_base_sin_migrar_no_habilita_stop(self):
        otra = Database(os.path.join(self.tmp.name, 'antigua.sqlite'))
        try:
            otra_id = otra.create_conversation('antigua')
            self.c.conversation = ConversationService(otra)
            self.c.conversation_id = otra_id
            listo = threading.Event()
            async def flujo(_):
                listo.set()
                await asyncio.Event().wait()
                yield ''
            self.c.llm_service.chat_stream = flujo
            self.w.entrada.setText('prueba')
            self.w.enviar_mensaje()
            esperar(listo.is_set)
            self.assertFalse(self.w.boton_enviar.isEnabled())
            self.assertIn('sin migrar', self.w.boton_enviar.toolTip())
            self.w.worker.solicitar_cancelacion(*self.w._generacion_activa)
            esperar(lambda: self.w._generacion_activa is None)
        finally:
            otra.close()

    def test_reapertura_reconstruye_estados_sin_contenido_artificial(self):
        self.store.iniciar('sin', self.cid, 'primero')
        self.store.finalizar('sin', self.cid, 'cancelada', '')
        self.store.iniciar('parcial', self.cid, 'segundo')
        self.store.finalizar('parcial', self.cid, 'cancelada', 'código parcial')
        self.store.iniciar('fallo', self.cid, 'tercero')
        self.store.finalizar('fallo', self.cid, 'error', '')
        self.store.iniciar('interrupcion', self.cid, 'cuarto')
        with self.db.connect() as con:
            con.execute("UPDATE generations SET status='interrumpida', finished_at=CURRENT_TIMESTAMP WHERE generation_id='interrupcion'")
        self.c.abrir_conversacion = lambda identificador: {'conversation_id': identificador}
        item = QListWidgetItem('conversación')
        item.setData(Qt.ItemDataRole.UserRole, self.cid)
        self.w.seleccionar_conversacion(item)
        burbujas = [self.w.layout_mensajes.itemAt(i).widget() for i in range(self.w.layout_mensajes.count())]
        burbujas = [b for b in burbujas if isinstance(b, ChatBubble)]
        self.assertEqual([(b.role, b.content, b.indicador_estado.text()) for b in burbujas], [
            ('user', 'primero', 'Generación detenida'),
            ('user', 'segundo', ''),
            ('assistant', 'código parcial', 'Generación detenida'),
            ('user', 'tercero', 'Error de recepción'),
            ('user', 'cuarto', 'Generación interrumpida')])
        self.assertEqual(self.db.get_context_messages(self.cid), [('user', 'segundo'), ('assistant', 'código parcial')])

    def test_error_recepcion_con_parcial_y_nueva_generacion(self):
        async def fallo(_):
            yield '| A | B |\n|---|---|\n| 1 |'
            raise RuntimeError('fallo simulado')
        worker = self.iniciar(fallo)
        esperar(lambda: self.w._generacion_activa is None)
        self.assertEqual(worker.resultado.estado, 'error')
        self.assertEqual(self.w.burbuja_ia.indicador_estado.text(), 'Error de recepción')
        self.assertEqual(self.db.get_messages(self.cid)[-1][1], '| A | B |\n|---|---|\n| 1 |')
        self.assertTrue(self.w.boton_enviar.isEnabled())
        async def siguiente(_):
            yield 'respuesta'
        self.w.entrada.setText('siguiente')
        self.c.llm_service.chat_stream = siguiente
        self.w.enviar_mensaje()
        esperar(lambda: self.w._generacion_activa is None)
        self.assertEqual(self.db.get_messages(self.cid)[-1], ('assistant', 'respuesta'))

    def test_esquema_incompatible_rechaza_generacion(self):
        with self.db.connect() as con:
            con.execute('DROP TRIGGER generations_validate_insert')
        self.w.entrada.setText('pregunta')
        self.w.enviar_mensaje()
        self.assertIsNone(self.w._generacion_activa)
        self.assertTrue(self.w.boton_enviar.isEnabled())

    def test_fallo_persistencia_informa_y_conserva_resultado(self):
        listo = threading.Event()
        async def flujo(_):
            yield 'parcial sin guardar'
            listo.set()
            await asyncio.Event().wait()
        worker = self.iniciar(flujo)
        esperar(listo.is_set)
        with self.db.connect() as con:
            con.execute("CREATE TRIGGER error_guardado BEFORE UPDATE ON generations BEGIN SELECT RAISE(ABORT, 'fallo'); END")
        self.w.boton_enviar.click()
        esperar(lambda: self.w._generacion_activa is None)
        self.assertEqual(worker.resultado.texto, 'parcial sin guardar')
        self.assertIn('No se pudo guardar', worker.error_mensaje)
        self.assertEqual(self.w.burbuja_ia.indicador_estado.text(), 'No se pudo guardar la respuesta')
        self.assertTrue(self.w.boton_enviar.isEnabled())

    def test_cancelacion_respeta_lectura_y_boton_flotante(self):
        for i in range(14):
            self.w.layout_mensajes.insertWidget(self.w.layout_mensajes.count()-1,
                ChatBubble(('Mensaje de prueba ' * 40) + str(i), 'assistant'))
        listo = threading.Event()
        async def flujo(_):
            yield ('Contenido parcial ' * 100)
            listo.set()
            await asyncio.Event().wait()
        self.iniciar(flujo)
        esperar(listo.is_set)
        QTest.qWait(80)
        barra = self.w.area_mensajes.verticalScrollBar()
        self.assertGreater(barra.maximum(), 0)
        barra.triggerAction(QAbstractSlider.SliderAction.SliderToMinimum)
        APP.processEvents()
        self.assertFalse(self.w._seguir_final)
        self.w.boton_enviar.click()
        esperar(lambda: self.w._generacion_activa is None)
        QTest.qWait(80)
        self.assertFalse(self.w._seguir_final)
        self.assertLess(barra.value(), barra.maximum())
        self.assertTrue(self.w.boton_ir_final.isVisible())

    def test_indicador_no_contamina_copias_de_tabla_y_codigo(self):
        listo = threading.Event()
        texto = '| A | B |\n|---|---|\n| 1 | 2 |\n\n```python\nprint("á")\n```\n'
        async def flujo(_):
            yield texto
            listo.set()
            await asyncio.Event().wait()
        self.iniciar(flujo)
        esperar(listo.is_set)
        self.w.boton_enviar.click()
        esperar(lambda: self.w._generacion_activa is None)
        codigo = self.w.burbuja_ia.findChild(BloqueCodigo)
        tabla = self.w.burbuja_ia.findChild(BloqueTabla)
        self.assertIsNotNone(codigo)
        self.assertIsNotNone(tabla)
        codigo.boton_copiar.click()
        self.assertEqual(APP.clipboard().text(), 'print("á")\n')
        tabla.boton_copiar.click()
        self.assertIn('1\t2', APP.clipboard().text())
        self.assertNotIn('Generación detenida', APP.clipboard().text())
