"""Cancelación y SSE sin red ni SQLite real; sincronización por eventos."""
import asyncio
import os
import threading
import time
import unittest
from contextlib import aclosing
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import httpx
from PySide6.QtCore import QObject, Slot, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from backend.generation_control import CONTROL_ACTUAL, ControlRecepcion, ResultadoGeneracion
from backend.llm_service import LLMService
from backend.lmstudio import LMStudioClient, LMStudioError
from gui.main_window import ChatWorker, MainWindow
from gui import performance
from test_instrumentacion_rendimiento import controlador_simulado
from test_seguridad_generacion import ControladorSimulado, WorkerSimulado

APP = QApplication.instance() or QApplication([])


def esperar(condicion, timeout=3):
    fin = time.monotonic() + timeout
    while not condicion():
        if time.monotonic() > fin:
            raise AssertionError("El evento esperado no ocurrió")
        QTest.qWait(2)


class FlujoSimulado(httpx.AsyncByteStream):
    def __init__(self, bloques, suspendido=False, error_cierre=False):
        self.bloques = bloques
        self.suspendido = suspendido
        self.error_cierre = error_cierre
        self.esperando = threading.Event()
        self.iterador_cerrado = False
        self.cerrado = False
        self.loop = None

    async def __aiter__(self):
        self.loop = asyncio.get_running_loop()
        try:
            for bloque in self.bloques:
                yield bloque
            if self.suspendido:
                self.esperando.set()
                await asyncio.Event().wait()
        finally:
            self.iterador_cerrado = True

    async def aclose(self):
        self.cerrado = True
        if self.error_cierre:
            raise RuntimeError("cierre simulado")


def cliente_fake(stream):
    respuesta = httpx.Response(200, stream=stream)
    transporte = httpx.MockTransport(lambda request: respuesta)
    cliente_http = httpx.AsyncClient(transport=transporte)
    lm = LMStudioClient.__new__(LMStudioClient)
    lm.model = "modelo-simulado"
    lm.base_url = "http://prueba.local/v1"
    lm.last_usage = None
    return lm, cliente_http, respuesta


class PruebasSSE(unittest.IsolatedAsyncioTestCase):
    async def consumir(self, bloques, suspender=False):
        stream = FlujoSimulado(bloques, suspender)
        lm, cliente, respuesta = cliente_fake(stream)
        with patch("backend.lmstudio.httpx.AsyncClient", return_value=cliente):
            try:
                async with aclosing(lm.chat_stream([])) as flujo:
                    datos = [x async for x in flujo]
            finally:
                self.assertTrue(cliente.is_closed)
                self.assertTrue(respuesta.is_closed)
                self.assertTrue(stream.cerrado)
        return datos, lm

    async def test_done_y_eventos_sin_contenido_y_usage(self):
        datos, lm = await self.consumir([
            b': latido\n\ndata:\n\n',
            b'data: {"choices":[{"delta":{"role":"assistant"}}]}\n\n',
            b'data:{"choices":[{"delta":{"content":"hola"}}]}\n\n',
            b'data: {"choices":[],"usage":{"total_tokens":3}}\n\n',
            b'data: [DONE]\n\n',
        ])
        self.assertEqual(datos, ["hola"])
        self.assertEqual(lm.last_usage, {"total_tokens": 3})

    async def test_finalizacion_por_finish_reason_y_fin_de_flujo(self):
        datos, _ = await self.consumir([
            b'data: {"choices":[{"delta":{"content":"x"},"finish_reason":null}]}\n\n',
            b'data: {"choices":[{"delta":{},"finish_reason":"stop"}]}\n\n',
            b'data: {"choices":[],"usage":{"total_tokens":2}}\n\n',
        ])
        self.assertEqual(datos, ["x"])

    async def test_fin_prematuro_y_json_invalido(self):
        for bloques in ([b'data: {"choices":[{"delta":{"content":"x"}}]}\n\n'],
                        [b'data: {invalido}\n\n'],
                        [b'data: {"choices":"invalido"}\n\n'],
                        [b'data: {"error":{"message":"fallo"}}\n\ndata: [DONE]\n\n']):
            with self.subTest(bloques=bloques):
                with self.assertRaises(LMStudioError):
                    await self.consumir(bloques)

    async def test_error_conexion(self):
        async def error(request):
            raise httpx.ConnectError("simulado", request=request)
        cliente = httpx.AsyncClient(transport=httpx.MockTransport(error))
        lm = LMStudioClient.__new__(LMStudioClient)
        lm.model = "modelo"; lm.base_url = "http://prueba.local/v1"; lm.last_usage = None
        with patch("backend.lmstudio.httpx.AsyncClient", return_value=cliente):
            with self.assertRaises(LMStudioError):
                async with aclosing(lm.chat_stream([])) as flujo:
                    _ = [x async for x in flujo]
        self.assertTrue(cliente.is_closed)


class Receptor(QObject):
    def __init__(self):
        super().__init__()
        self.textos = []
    @Slot(str, object, str)
    def recibir(self, gen, conv, texto):
        self.textos.append(texto)


class PruebasWorker(unittest.TestCase):
    def setUp(self):
        self.workers = []

    def tearDown(self):
        for worker in self.workers:
            if worker.isRunning():
                worker.solicitar_cancelacion(worker.generacion_id, worker.conversation_id)
                esperar(lambda: not worker.isRunning())
            worker.deleteLater()
        APP.processEvents()

    def worker(self, controlador, identificador="g1", conversacion=7):
        w = ChatWorker(controlador, "prompt", identificador, conversacion)
        self.workers.append(w)
        return w

    def test_cancelar_antes_de_publicar_bucle_y_antes_de_iniciar_tarea(self):
        invocado = threading.Event()
        class Controlador:
            async def enviar_mensaje(self, *args):
                invocado.set()
                yield "no debería llegar"
        w = self.worker(Controlador())
        self.assertFalse(w.solicitar_cancelacion("ajeno", 7))
        self.assertFalse(w.solicitar_cancelacion("g1", 8))
        self.assertTrue(w.solicitar_cancelacion("g1", 7))
        self.assertFalse(w.solicitar_cancelacion("g1", 7))
        w.start()
        esperar(lambda: not w.isRunning())
        self.assertFalse(invocado.is_set())
        self.assertEqual(w.resultado.estado, "cancelada")
        self.assertEqual(w.resultado.texto, "")
        self.assertFalse(w.solicitar_cancelacion("g1", 7))

    def test_cancelar_antes_primer_fragmento_cierra_generador(self):
        listo = threading.Event(); cerrado = threading.Event()
        class Controlador:
            async def enviar_mensaje(self, *args):
                try:
                    listo.set()
                    await asyncio.Event().wait()
                    yield "inalcanzable"
                finally:
                    cerrado.set()
        w = self.worker(Controlador()); w.start(); esperar(listo.is_set)
        self.assertTrue(w.solicitar_cancelacion("g1", 7))
        esperar(lambda: not w.isRunning())
        self.assertTrue(cerrado.is_set())
        self.assertEqual((w.resultado.estado, w.resultado.texto), ("cancelada", ""))

    def test_cancelar_recepcion_http_suspendida_cierra_todas_las_capas(self):
        flujo = FlujoSimulado([b'data: {"choices":[{"delta":{"content":"uno "}}]}\n\n',
                                b'data: {"choices":[{"delta":{"content":"dos"}}]}\n\n'], True)
        lm, cliente, respuesta = cliente_fake(flujo)
        controlador, guardados = controlador_simulado("irrelevante")
        controlador.llm_service = LLMService(lm)
        controlador.iniciar_generacion("g1", 123)
        extractor = threading.Event(); resumen = threading.Event()
        async def memoria(prompt):
            extractor.set()
            return {"guardar": False}
        controlador.memory_extractor = SimpleNamespace(analizar=memoria)
        async def resumir(*args):
            resumen.set()
            return []
        controlador.summary_service = SimpleNamespace(
            obtener_ultimo_resumen=lambda identificador: 0,
            generar_resumen=resumir,
        )
        controlador.memory_service.contar_mensajes_conversacion = lambda identificador: 20
        w = self.worker(controlador, conversacion=123)
        with patch("backend.lmstudio.httpx.AsyncClient", return_value=cliente):
            w.start(); esperar(flujo.esperando.is_set)
            self.assertFalse(w.solicitar_cancelacion("g1", 7))
            self.assertTrue(w.solicitar_cancelacion("g1", 123))
            self.assertFalse(w.solicitar_cancelacion("g1", 123))
            esperar(lambda: not w.isRunning())
        self.assertEqual(w.resultado.estado, "cancelada")
        self.assertEqual(w.resultado.texto, "uno dos")
        self.assertTrue(flujo.cerrado)
        self.assertTrue(flujo.iterador_cerrado)
        self.assertTrue(respuesta.is_closed)
        self.assertTrue(cliente.is_closed)
        self.assertFalse(extractor.is_set())
        self.assertFalse(resumen.is_set())
        self.assertFalse(any(m[1] == "assistant" for m in guardados))
        self.assertTrue(flujo.loop.is_closed())
        self.assertEqual(asyncio.all_tasks(flujo.loop), set())

    def test_cancelacion_aplicada_conserva_decision_y_notifica_error_limpieza(self):
        listo = threading.Event()
        class Controlador:
            async def enviar_mensaje(self, *args):
                try:
                    yield "parcial"
                    listo.set()
                    await asyncio.Event().wait()
                finally:
                    raise RuntimeError("error de cierre")
        w = self.worker(Controlador()); w.start(); esperar(listo.is_set)
        self.assertTrue(w.solicitar_cancelacion("g1", 7))
        esperar(lambda: not w.isRunning())
        self.assertTrue(w._control_recepcion.cancelada)
        self.assertEqual(w.resultado.estado, "cancelada")
        self.assertEqual(w.resultado.texto, "parcial")
        self.assertEqual((w.resultado.generacion_id, w.resultado.conversation_id), ('g1', 7))
        self.assertIsNone(w.resultado.error)
        self.assertEqual(w.resultado.incidencia_limpieza, 'RuntimeError')
        self.assertIn('RuntimeError', w.error_mensaje)
        self.assertFalse(w.isRunning())

    def test_error_al_cerrar_http_se_reporta_y_cierra_cliente(self):
        flujo = FlujoSimulado([b'data: {"choices":[{"delta":{"content":"parcial"}}]}\n\n'],
                              suspendido=True, error_cierre=True)
        lm, cliente, respuesta = cliente_fake(flujo)
        controlador, _ = controlador_simulado("no usado")
        controlador.llm_service = LLMService(lm)
        controlador.iniciar_generacion("g1", 123)
        memoria = threading.Event(); resumen = threading.Event()
        async def extraer(_):
            memoria.set()
            return {'guardar': False}
        async def resumir(*_):
            resumen.set()
            return []
        controlador.memory_extractor.analizar = extraer
        controlador.summary_service.generar_resumen = resumir
        controlador.memory_service.contar_mensajes_conversacion = lambda _: 20
        w = self.worker(controlador, conversacion=123)
        with patch("backend.lmstudio.httpx.AsyncClient", return_value=cliente):
            w.start(); esperar(flujo.esperando.is_set)
            self.assertTrue(w.solicitar_cancelacion("g1", 123))
            esperar(lambda: not w.isRunning())
        self.assertTrue(w._control_recepcion.cancelada)
        self.assertEqual(w.resultado.estado, "cancelada")
        self.assertEqual(w.resultado.texto, "parcial")
        self.assertEqual((w.resultado.generacion_id, w.resultado.conversation_id), ('g1', 123))
        self.assertIsNone(w.resultado.error)
        self.assertEqual(w.resultado.incidencia_limpieza, 'RuntimeError')
        self.assertIn('RuntimeError', w.error_mensaje)
        self.assertFalse(memoria.is_set() or resumen.is_set())
        self.assertTrue(flujo.cerrado)
        self.assertTrue(cliente.is_closed)
        self.assertFalse(w.isRunning())

    def test_fragmentos_aun_en_cola_qt_son_parte_del_resultado(self):
        class Controlador:
            async def enviar_mensaje(self, *args):
                yield "uno"
                yield "dos"
        receptor = Receptor(); w = self.worker(Controlador())
        w.fragmento.connect(receptor.recibir, Qt.ConnectionType.QueuedConnection)
        w.start()
        # Esperar el hilo sin procesar eventos Qt prueba que la cola aún no se entrega.
        self.assertTrue(w.wait(3000))
        self.assertEqual(receptor.textos, [])
        self.assertEqual(w.resultado.texto, "unodos")
        self.assertEqual(w.resultado.estado, "completa")
        APP.processEvents()
        self.assertEqual(receptor.textos, ["uno", "dos"])

    def test_error_sse_conserva_parcial_sin_persistir_como_completo(self):
        flujo = FlujoSimulado([b'data: {"choices":[{"delta":{"content":"parcial"}}]}\n\n'])
        lm, cliente, respuesta = cliente_fake(flujo)
        controlador, guardados = controlador_simulado("irrelevante")
        controlador.llm_service = LLMService(lm)
        controlador.iniciar_generacion("g1", 123)
        w = self.worker(controlador, conversacion=123)
        with patch("backend.lmstudio.httpx.AsyncClient", return_value=cliente):
            w.start(); esperar(lambda: not w.isRunning())
        self.assertEqual(w.resultado.estado, "error")
        self.assertEqual(w.resultado.texto, "parcial")
        self.assertTrue(cliente.is_closed and respuesta.is_closed)
        self.assertFalse(any(m[1] == "assistant" for m in guardados))

    def test_flujo_sse_valido_persiste_una_sola_respuesta(self):
        flujo = FlujoSimulado([
            b'data: {"choices":[{"delta":{"content":"respuesta "}}]}\n\n',
            b'data: {"choices":[{"delta":{"content":"completa"}}]}\n\n',
            b'data: {"choices":[{"delta":{},"finish_reason":"stop"}]}\n\n',
            b'data: {"choices":[],"usage":{"total_tokens":9}}\n\n',
            b'data: [DONE]\n\n',
        ])
        lm, cliente, respuesta = cliente_fake(flujo)
        controlador, guardados = controlador_simulado("no usado", resumen=True)
        controlador.llm_service = LLMService(lm)
        controlador.iniciar_generacion("g1", 123)
        w = self.worker(controlador, conversacion=123)
        with patch("backend.lmstudio.httpx.AsyncClient", return_value=cliente):
            w.start(); esperar(lambda: not w.isRunning())
        self.assertEqual((w.resultado.estado, w.resultado.texto), ("completa", "respuesta completa"))
        self.assertEqual([m[2] for m in guardados if m[1] == "assistant"], ["respuesta completa"])
        self.assertEqual(lm.last_usage, {"total_tokens": 9})
        self.assertTrue(cliente.is_closed and respuesta.is_closed)
        self.assertFalse(w.solicitar_cancelacion("g1", 123))

    def test_cancelacion_tardia_durante_memoria_no_cambia_completa(self):
        inicio_memoria = threading.Event(); liberar = threading.Event()
        controlador, guardados = controlador_simulado("respuesta completa")
        controlador.iniciar_generacion("g1", 123)
        async def memoria(prompt):
            inicio_memoria.set()
            await asyncio.to_thread(liberar.wait)
            return {"guardar": False}
        controlador.memory_extractor = SimpleNamespace(analizar=memoria)
        w = self.worker(controlador, conversacion=123)
        try:
            w.start(); esperar(inicio_memoria.is_set)
            self.assertFalse(w.solicitar_cancelacion("g1", 123))
        finally:
            liberar.set()
        esperar(lambda: not w.isRunning())
        self.assertEqual(w.resultado.estado, "completa")
        self.assertEqual(w.resultado.texto, "respuesta completa")
        self.assertEqual([m[2] for m in guardados if m[1] == "assistant"], ["respuesta completa"])

    def test_cancelacion_tardia_durante_resumen_no_cancela_operacion(self):
        inicio = threading.Event(); liberar = threading.Event()
        controlador, guardados = controlador_simulado("respuesta", resumen=True)
        controlador.iniciar_generacion("g1", 123)
        async def resumir(identificador, mensajes):
            inicio.set()
            await asyncio.to_thread(liberar.wait)
            return mensajes
        controlador.summary_service.generar_resumen = resumir
        w = self.worker(controlador, conversacion=123)
        try:
            w.start(); esperar(inicio.is_set)
            self.assertFalse(w.solicitar_cancelacion("g1", 123))
        finally:
            liberar.set()
        esperar(lambda: not w.isRunning())
        self.assertEqual(w.resultado.estado, "completa")
        self.assertEqual([m[2] for m in guardados if m[1] == "assistant"], ["respuesta"])

    def test_solicitud_en_cola_pierde_carrera_si_finalizacion_se_confirma_primero(self):
        async def escenario():
            control = ControlRecepcion("g", 7)
            tarea = asyncio.current_task()
            control.publicar(asyncio.get_running_loop(), tarea)
            # call_soon_threadsafe programa, pero no ejecuta, la decisión.
            self.assertTrue(control.solicitar("g", 7))
            control.confirmar_recepcion()
            await asyncio.sleep(0)
            self.assertTrue(control.confirmada)
            control.cerrar()
        asyncio.run(escenario())

    def test_aplicar_stop_antes_de_confirmar_gana_carrera(self):
        async def escenario():
            control = ControlRecepcion("g", 7)
            listo = asyncio.Event()
            async def tarea_lectura():
                listo.set()
                await asyncio.Event().wait()
            tarea = asyncio.create_task(tarea_lectura())
            control.publicar(asyncio.get_running_loop(), tarea)
            await listo.wait()
            self.assertTrue(control.solicitar("g", 7))
            with self.assertRaises(asyncio.CancelledError):
                await tarea
            control.confirmar_recepcion()
            self.assertFalse(control.confirmada)
            control.cerrar()
        asyncio.run(escenario())

    def test_siguiente_generacion_no_hereda_cancelacion(self):
        class Controlador:
            async def enviar_mensaje(self, *args):
                yield "ok"
        primero = self.worker(Controlador())
        self.assertTrue(primero.solicitar_cancelacion("g1", 7)); primero.start()
        esperar(lambda: not primero.isRunning())
        segundo = self.worker(Controlador(), "g2")
        self.assertFalse(segundo.solicitar_cancelacion("g1", 7))
        segundo.start(); esperar(lambda: not segundo.isRunning())
        self.assertEqual((segundo.resultado.estado, segundo.resultado.texto), ("completa", "ok"))

    def test_cancelacion_publicada_antes_de_tarea_y_limpieza_de_referencias(self):
        async def escenario():
            control = ControlRecepcion("g", 7)
            self.assertTrue(control.solicitar("g", 7))
            entro = False
            async def recibir():
                nonlocal entro
                entro = True
                await asyncio.Event().wait()
            tarea = asyncio.create_task(recibir())
            control.publicar(asyncio.get_running_loop(), tarea)
            with self.assertRaises(asyncio.CancelledError):
                await tarea
            self.assertFalse(entro)
            control.cerrar()
            self.assertIsNone(control._loop)
            self.assertIsNone(control._tarea)
        asyncio.run(escenario())

    def test_resultado_completo_si_falla_memoria_despues_de_persistir(self):
        controlador, guardados = controlador_simulado("respuesta")
        controlador.iniciar_generacion("g1", 123)
        async def memoria(prompt):
            raise RuntimeError("memoria fallida")
        controlador.memory_extractor = SimpleNamespace(analizar=memoria)
        w = self.worker(controlador, conversacion=123)
        w.start(); esperar(lambda: not w.isRunning())
        self.assertEqual(w.resultado.estado, "completa")
        self.assertEqual(w.resultado.texto, "respuesta")
        self.assertEqual(w.resultado.error, "memoria fallida")
        self.assertEqual([m[2] for m in guardados if m[1] == "assistant"], ["respuesta"])


class PruebasIntegracionGUI(unittest.TestCase):
    def test_gui_usa_resultado_incluso_con_fragmentos_no_entregados(self):
        with patch("gui.main_window.GUIController", ControladorSimulado), \
             patch("gui.main_window.ChatWorker", WorkerSimulado):
            ventana = MainWindow()
            try:
                ventana.entrada.setText("pregunta")
                ventana.enviar_mensaje()
                worker = ventana.worker
                worker.fragmento.emit(worker.generacion_id, 41, "uno")
                worker.resultado = ResultadoGeneracion(worker.generacion_id, 41, "cancelada", "unodos")
                worker.terminar()
                self.assertEqual(ventana.burbuja_ia.content, "unodos")
                self.assertIsNone(ventana._generacion_activa)
                self.assertTrue(ventana.boton_enviar.isEnabled())
                worker.fragmento.emit(worker.generacion_id, 41, "tardío")
                self.assertEqual(ventana.burbuja_ia.content, "unodos")
            finally:
                ventana.close(); ventana.deleteLater(); APP.processEvents()

    def test_metricas_clasifican_cancelacion_sin_texto_privado(self):
        listo = threading.Event()
        controlador, guardados = controlador_simulado("no usado")
        async def recibir(mensajes):
            yield "SECRETO"
            listo.set()
            await asyncio.Event().wait()
        controlador.llm_service = SimpleNamespace(chat_stream=recibir)
        lineas = []
        with patch.dict(os.environ, {"LOCAL_AI_PERF": "1"}), \
             patch("gui.main_window.GUIController", return_value=controlador), \
             patch.object(performance._LOG, "warning", side_effect=lambda fmt, *args: lineas.append(fmt % args)):
            ventana = MainWindow()
            try:
                ventana.entrada.setText("prompt")
                ventana.enviar_mensaje()
                worker = ventana.worker
                esperar(listo.is_set)
                self.assertTrue(worker.solicitar_cancelacion(worker.generacion_id, worker.conversation_id))
                esperar(lambda: ventana._generacion_activa is None)
                esperar(lambda: bool(lineas))
                self.assertIn("estado=cancelada", lineas[-1])
                self.assertNotIn("SECRETO", lineas[-1])
                self.assertEqual(ventana.burbuja_ia.content, "SECRETO")
                self.assertFalse(any(m[1] == "assistant" for m in guardados))
            finally:
                ventana.close(); ventana.deleteLater(); APP.processEvents()


if __name__ == "__main__": unittest.main()
