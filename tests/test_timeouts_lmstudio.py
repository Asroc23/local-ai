"""Límites de aplicación y clasificación HTTPX sin red ni base real."""
import asyncio
import os
import tempfile
import threading
import time
from contextlib import aclosing
from dataclasses import replace
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import httpx

from backend.generation_control import CONTROL_ACTUAL, ControlRecepcion
from backend.lmstudio import LMStudioClient, LMStudioError, LMStudioTimeout
from backend.memory_extractor import MemoryExtractor
from backend.timeout_config import TimeoutConfig


class ConfigTests(unittest.TestCase):
    def test_predeterminados_y_decimales(self):
        self.assertEqual(TimeoutConfig.desde_entorno({}), TimeoutConfig())
        c = TimeoutConfig.desde_entorno({'LM_STUDIO_IDLE_TIMEOUT': '0.25'})
        self.assertEqual(c.idle, .25)
        self.assertEqual(c.first_content, 120)

    def test_valores_invalidos_y_limites(self):
        for valor in ('', 'abc', '0', '-1', 'nan', 'inf', '-inf', '86401'):
            with self.subTest(valor=valor), self.assertRaises(ValueError):
                TimeoutConfig.desde_entorno({'LM_STUDIO_CONNECT_TIMEOUT': valor})
        self.assertEqual(TimeoutConfig.desde_entorno({'LM_STUDIO_CONNECT_TIMEOUT': '86400'}).connect, 86400)


class Stream(httpx.AsyncByteStream):
    def __init__(self, bloques=(), suspendido=False, bucle=None, retraso=0, error_cierre=False):
        self.bloques = bloques
        self.suspendido = suspendido
        self.bucle = bucle
        self.retraso = retraso
        self.error_cierre = error_cierre
        self.cerrado = False
        self.iterador_cerrado = False
        self.esperando = asyncio.Event()
        self.iterador = None
        self.loop = None

    def __aiter__(self):
        self.iterador = self._iterar()
        return self.iterador

    async def _iterar(self):
        self.loop = asyncio.get_running_loop()
        try:
            for bloque in self.bloques:
                if self.retraso:
                    await asyncio.sleep(self.retraso)
                yield bloque
            if self.bucle is not None:
                while True:
                    yield self.bucle
            if self.suspendido:
                self.esperando.set()
                await asyncio.Event().wait()
        finally:
            self.iterador_cerrado = True

    async def aclose(self):
        self.cerrado = True
        if self.iterador is not None:
            await self.iterador.aclose()
        if self.error_cierre:
            raise RuntimeError('cierre simulado')


class CierreBloqueado(Stream):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.cierre_listo = threading.Event()
        self.liberar_cierre = None

    async def aclose(self):
        self.cerrado = True
        if self.iterador is not None:
            await self.iterador.aclose()
        self.loop = asyncio.get_running_loop()
        self.liberar_cierre = asyncio.Event()
        self.cierre_listo.set()
        await self.liberar_cierre.wait()
        raise RuntimeError('cierre simulado')


def evento(texto):
    import json
    return ('data: ' + json.dumps({'choices': [{'delta': {'content': texto}}]}) + '\n\n').encode()


FIN = b'data: {"choices":[{"delta":{},"finish_reason":"stop"}]}\n\n'
DONE = b'data: [DONE]\n\n'


class TimeoutTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.cfg = replace(TimeoutConfig(), first_content=.06, idle=.06, finish=.035,
                           memory_total=.045, summary_total=.045, models_total=.045, read=.08)
        self.lm = LMStudioClient.__new__(LMStudioClient)
        self.lm.model = 'simulado'
        self.lm.base_url = 'http://prueba.local/v1'
        self.lm.last_usage = None
        self.lm._timeout_config = self.cfg

    async def consumir(self, stream):
        response = httpx.Response(200, stream=stream)
        client = httpx.AsyncClient(transport=httpx.MockTransport(lambda request: response))
        partes = []
        with patch('backend.lmstudio.httpx.AsyncClient', return_value=client):
            try:
                async with aclosing(self.lm.chat_stream([])) as flujo:
                    async for parte in flujo:
                        partes.append(parte)
            finally:
                self.assertTrue(client.is_closed)
                self.assertTrue(response.is_closed)
                self.assertTrue(stream.cerrado)
        return partes

    async def test_clasificacion_httpx_simulada(self):
        for tipo, categoria in ((httpx.ConnectTimeout, 'timeout_connect'),
                                (httpx.WriteTimeout, 'timeout_write'),
                                (httpx.PoolTimeout, 'timeout_pool'),
                                (httpx.ReadTimeout, 'timeout_read')):
            with self.subTest(tipo=tipo):
                def handler(request):
                    raise tipo('detalle privado', request=request)
                client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
                with patch('backend.lmstudio.httpx.AsyncClient', return_value=client):
                    with self.assertRaises(LMStudioTimeout) as error:
                        async with aclosing(self.lm.chat_stream([])) as flujo:
                            await anext(flujo)
                self.assertEqual(error.exception.categoria, categoria)
                self.assertNotIn('detalle privado', str(error.exception))
                self.assertTrue(client.is_closed)

    async def test_error_conexion_no_es_timeout(self):
        intentos = []
        def handler(request):
            intentos.append(1)
            raise httpx.ConnectError('simulado', request=request)
        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        with patch('backend.lmstudio.httpx.AsyncClient', return_value=client):
            with self.assertRaises(LMStudioError) as error:
                async with aclosing(self.lm.chat_stream([])) as flujo:
                    await anext(flujo)
        self.assertNotIsInstance(error.exception, LMStudioTimeout)
        self.assertEqual(len(intentos), 1)

    async def test_parametros_httpx_explicitos_por_proposito(self):
        vistos = []
        def handler(request):
            vistos.append(request.extensions['timeout'].copy())
            return httpx.Response(200, stream=Stream([DONE]))
        cliente = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        with patch('backend.lmstudio.httpx.AsyncClient', return_value=cliente):
            async with aclosing(self.lm.chat_stream([])) as flujo:
                self.assertEqual([x async for x in flujo], [])
        self.assertEqual(vistos, [{'connect': self.cfg.connect, 'write': self.cfg.write,
                                  'pool': self.cfg.pool, 'read': None}])
        self.assertEqual(self.lm._transporte(False).read, self.cfg.read)

    async def test_encabezados_suspendidos_vencen(self):
        async def handler(request):
            await asyncio.Event().wait()
        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        with patch('backend.lmstudio.httpx.AsyncClient', return_value=client):
            with self.assertRaises(LMStudioTimeout) as error:
                async with aclosing(self.lm.chat_stream([])) as flujo:
                    await anext(flujo)
        self.assertEqual((error.exception.categoria, error.exception.etapa), ('timeout_first_content', 'encabezados'))
        self.assertEqual(error.exception.limite, self.cfg.first_content)
        self.assertGreaterEqual(error.exception.transcurrido, self.cfg.first_content)
        self.assertTrue(client.is_closed)

    async def test_eventos_vacios_heartbeats_y_metadatos_no_reinician(self):
        for bloque in (b': heartbeat\n\n', b'data: \n\n', b'data: {"choices":[],"usage":{"total_tokens":1}}\n\n'):
            with self.subTest(bloque=bloque):
                stream = Stream(bucle=bloque)
                with self.assertRaises(LMStudioTimeout) as error:
                    await self.consumir(stream)
                self.assertEqual(error.exception.categoria, 'timeout_first_content')
                self.assertTrue(stream.iterador_cerrado)

    async def test_inactividad_con_parcial_y_cierre(self):
        stream = Stream([evento('  \n')], suspendido=True)
        response = httpx.Response(200, stream=stream)
        client = httpx.AsyncClient(transport=httpx.MockTransport(lambda _: response))
        with patch('backend.lmstudio.httpx.AsyncClient', return_value=client):
            with self.assertRaises(LMStudioTimeout) as error:
                async with aclosing(self.lm.chat_stream([])) as flujo:
                    self.assertEqual(await anext(flujo), '  \n')
                    await anext(flujo)
        self.assertEqual(error.exception.categoria, 'timeout_idle')
        self.assertTrue(stream.cerrado and client.is_closed and response.is_closed)

    async def test_consumidor_lento_no_cuenta_como_inactividad(self):
        stream = Stream([evento('uno'), evento('dos'), DONE])
        response = httpx.Response(200, stream=stream)
        client = httpx.AsyncClient(transport=httpx.MockTransport(lambda _: response))
        with patch('backend.lmstudio.httpx.AsyncClient', return_value=client):
            async with aclosing(self.lm.chat_stream([])) as flujo:
                self.assertEqual(await anext(flujo), 'uno')
                await asyncio.sleep(.09)
                self.assertEqual(await anext(flujo), 'dos')
                with self.assertRaises(StopAsyncIteration):
                    await anext(flujo)

    async def test_stream_largo_sin_limite_total(self):
        self.lm._timeout_config = replace(self.cfg, first_content=.10, idle=.08)
        stream = Stream([evento(str(i)) for i in range(9)] + [DONE], retraso=.015)
        self.assertEqual(await self.consumir(stream), [str(i) for i in range(9)])

    async def test_finish_no_cierra_y_repeticiones_no_reinician(self):
        self.lm._timeout_config = replace(self.cfg, idle=.3)
        stream = Stream([evento('x'), FIN], bucle=FIN)
        with self.assertRaises(LMStudioTimeout) as error:
            await self.consumir(stream)
        self.assertEqual(error.exception.categoria, 'timeout_finish')

    async def test_fin_valido_y_eof_prematuro(self):
        self.assertEqual(await self.consumir(Stream([evento('x'), FIN])), ['x'])
        self.assertEqual(await self.consumir(Stream([DONE])), [])
        with self.assertRaises(LMStudioError) as error:
            await self.consumir(Stream([evento('x')]))
        self.assertNotIsInstance(error.exception, LMStudioTimeout)

    async def test_error_ajeno_timeout_no_es_reclasificado(self):
        async def handler(_):
            raise TimeoutError('ajeno')
        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        with patch('backend.lmstudio.httpx.AsyncClient', return_value=client):
            with self.assertRaises(TimeoutError) as error:
                async with aclosing(self.lm.chat_stream([])) as flujo:
                    await anext(flujo)
        self.assertNotIsInstance(error.exception, LMStudioTimeout)

    async def test_timeout_con_fallo_de_cierre_preserva_ambos(self):
        stream = Stream(suspendido=True, error_cierre=True)
        with self.assertRaises(LMStudioTimeout) as error:
            await self.consumir(stream)
        self.assertEqual(error.exception.categoria, 'timeout_first_content')
        self.assertIn('cierre de recursos', str(error.exception))

    async def test_timeout_reserva_decision_y_stop_tardio_rechazado(self):
        control = ControlRecepcion('g', 7)
        token = CONTROL_ACTUAL.set(control)
        try:
            async def tarea():
                return await self.consumir(Stream(suspendido=True))
            task = asyncio.create_task(tarea())
            control.publicar(asyncio.get_running_loop(), task)
            with self.assertRaises(LMStudioTimeout):
                await task
            self.assertFalse(control.solicitar('g', 7))
            control.confirmar_recepcion()
            self.assertFalse(control.confirmada)
        finally:
            control.cerrar()
            CONTROL_ACTUAL.reset(token)

    async def test_stop_antes_del_timeout_permanece_cancelado(self):
        control = ControlRecepcion('g', 7)
        token = CONTROL_ACTUAL.set(control)
        stream = Stream(suspendido=True)
        try:
            task = asyncio.create_task(self.consumir(stream))
            control.publicar(asyncio.get_running_loop(), task)
            await stream.esperando.wait()
            self.assertTrue(control.solicitar('g', 7))
            with self.assertRaises(asyncio.CancelledError):
                await task
            self.assertFalse(control.confirmada)
        finally:
            control.cerrar()
            CONTROL_ACTUAL.reset(token)

    async def test_totales_modelos_y_resumen(self):
        for metodo, etapa in (('get_models', 'modelos'), ('chat', 'resumen')):
            async def handler(_):
                await asyncio.Event().wait()
            client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
            with self.subTest(metodo=metodo), patch('backend.lmstudio.httpx.AsyncClient', return_value=client):
                with self.assertRaises(LMStudioTimeout) as error:
                    await (self.lm.get_models() if metodo == 'get_models' else self.lm.chat([]))
                self.assertEqual((error.exception.categoria, error.exception.etapa), ('timeout_total', etapa))
                self.assertTrue(client.is_closed)

    async def test_total_memoria_aisla_control_principal(self):
        self.lm._timeout_config = replace(self.cfg, first_content=.3, memory_total=.045)
        control = ControlRecepcion('principal', 7)
        token = CONTROL_ACTUAL.set(control)
        stream = Stream(suspendido=True)
        response = httpx.Response(200, stream=stream)
        client = httpx.AsyncClient(transport=httpx.MockTransport(lambda _: response))
        try:
            with patch('backend.lmstudio.httpx.AsyncClient', return_value=client):
                with self.assertRaises(LMStudioTimeout) as error:
                    await MemoryExtractor(self.lm).analizar('sintético')
            self.assertEqual((error.exception.categoria, error.exception.etapa), ('timeout_total', 'memoria'))
            self.assertFalse(control.confirmada)
            self.assertIs(CONTROL_ACTUAL.get(), control)
            self.assertTrue(client.is_closed and response.is_closed)
        finally:
            control.cerrar()
            CONTROL_ACTUAL.reset(token)

    async def test_memoria_final_valido_no_confirma_control_principal(self):
        control = ControlRecepcion('principal', 7)
        token = CONTROL_ACTUAL.set(control)
        stream = Stream([evento('{"guardar": false}'), DONE])
        response = httpx.Response(200, stream=stream)
        client = httpx.AsyncClient(transport=httpx.MockTransport(lambda _: response))
        try:
            with patch('backend.lmstudio.httpx.AsyncClient', return_value=client):
                resultado = await MemoryExtractor(self.lm).analizar('sintético')
            self.assertFalse(resultado['guardar'])
            self.assertFalse(control.confirmada)
            self.assertIs(CONTROL_ACTUAL.get(), control)
        finally:
            control.cerrar()
            CONTROL_ACTUAL.reset(token)

    async def test_total_memoria_y_error_limpieza_conservan_ambos(self):
        self.lm._timeout_config = replace(self.cfg, first_content=.3, memory_total=.04)
        stream = Stream(suspendido=True, error_cierre=True)
        response = httpx.Response(200, stream=stream)
        client = httpx.AsyncClient(transport=httpx.MockTransport(lambda _: response))
        with patch('backend.lmstudio.httpx.AsyncClient', return_value=client):
            with self.assertRaises(LMStudioTimeout) as error:
                await MemoryExtractor(self.lm).analizar('sintético')
        self.assertEqual((error.exception.categoria, error.exception.etapa), ('timeout_total', 'memoria'))
        self.assertEqual(error.exception.fallo_limpieza, 'RuntimeError')
        self.assertTrue(client.is_closed and stream.cerrado)

    async def test_no_quedan_tareas_de_recepcion_tras_timeout(self):
        existentes = asyncio.all_tasks()
        with self.assertRaises(LMStudioTimeout):
            await self.consumir(Stream(suspendido=True))
        await asyncio.sleep(0)
        self.assertEqual(asyncio.all_tasks() - existentes, set())


class WorkerSecundarioTests(unittest.TestCase):
    def test_stop_tardio_durante_limpieza_no_sobrescribe_error_o_timeout(self):
        from PySide6.QtTest import QTest
        from backend.llm_service import LLMService
        from gui.main_window import ChatWorker
        from test_instrumentacion_rendimiento import controlador_simulado
        for caso in ('protocolo', 'timeout'):
            with self.subTest(caso=caso):
                c, _ = controlador_simulado('sin usar')
                c.iniciar_generacion('g', 123)
                lm = LMStudioClient.__new__(LMStudioClient)
                lm.model, lm.base_url, lm.last_usage = 'simulado', 'http://prueba.local/v1', None
                lm._timeout_config = replace(TimeoutConfig(), first_content=.15)
                c.llm_service = LLMService(lm)
                stream = (CierreBloqueado([evento('parcial'), b'data: {invalido}\n\n'])
                          if caso == 'protocolo' else CierreBloqueado(suspendido=True))
                response = httpx.Response(200, stream=stream)
                client = httpx.AsyncClient(transport=httpx.MockTransport(lambda _: response))
                worker = ChatWorker(c, 'prompt', 'g', 123)
                with patch('backend.lmstudio.httpx.AsyncClient', return_value=client):
                    worker.start()
                    try:
                        limite = time.monotonic() + 5
                        while not stream.cierre_listo.is_set() and time.monotonic() < limite:
                            QTest.qWait(5)
                        self.assertTrue(stream.cierre_listo.is_set())
                        self.assertFalse(worker.solicitar_cancelacion('g', 123))
                    finally:
                        if stream.liberar_cierre is not None:
                            stream.loop.call_soon_threadsafe(stream.liberar_cierre.set)
                    self.assertTrue(worker.wait(5000))
                self.assertEqual(worker.resultado.estado, 'error')
                self.assertIn('JSON inválido' if caso == 'protocolo' else 'timeout_first_content', worker.resultado.error)
                self.assertEqual(worker.resultado.categoria_error, 'protocolo_sse' if caso == 'protocolo' else 'timeout_first_content')
                self.assertEqual(worker.resultado.incidencia_limpieza, 'RuntimeError')
                self.assertEqual(worker.resultado.texto, 'parcial' if caso == 'protocolo' else '')
                self.assertTrue(response.is_closed and client.is_closed)

    def test_timeout_memoria_conserva_respuesta_principal_completa(self):
        from gui.main_window import ChatWorker
        from test_instrumentacion_rendimiento import controlador_simulado
        controlador, guardados = controlador_simulado('respuesta')
        controlador.iniciar_generacion('g', 123)
        cliente_lm = LMStudioClient.__new__(LMStudioClient)
        cliente_lm.model = 'simulado'
        cliente_lm.base_url = 'http://prueba.local/v1'
        cliente_lm.last_usage = None
        cliente_lm._timeout_config = replace(TimeoutConfig(), first_content=.3, memory_total=.04)
        controlador.memory_extractor = MemoryExtractor(cliente_lm)
        stream = Stream(suspendido=True)
        response = httpx.Response(200, stream=stream)
        client = httpx.AsyncClient(transport=httpx.MockTransport(lambda _: response))
        worker = ChatWorker(controlador, 'prompt', 'g', 123)
        with patch('backend.lmstudio.httpx.AsyncClient', return_value=client):
            worker.start()
            self.assertTrue(worker.wait(5000))
        self.assertEqual(worker.resultado.estado, 'completa')
        self.assertEqual(worker.resultado.texto, 'respuesta')
        self.assertIn('timeout_total', worker.resultado.error)
        self.assertEqual([x[2] for x in guardados if x[1] == 'assistant'], ['respuesta'])
        self.assertTrue(client.is_closed and response.is_closed)

    def test_timeout_principal_persiste_parcial_y_no_ejecuta_memoria(self):
        from backend.conversation import ConversationService
        from backend.database import Database
        from backend.generation_store import GenerationStore
        from backend.llm_service import LLMService
        from gui.main_window import ChatWorker
        from test_instrumentacion_rendimiento import controlador_simulado
        with tempfile.TemporaryDirectory() as carpeta:
            db = Database(os.path.join(carpeta, 'prueba.sqlite'))
            try:
                store = GenerationStore(db)
                store.migrar()
                cid = db.create_conversation('simulada')
                controlador, _ = controlador_simulado('sin usar')
                controlador.conversation = ConversationService(db)
                controlador.conversation_id = cid
                controlador.iniciar_generacion('g', cid)
                cliente_lm = LMStudioClient.__new__(LMStudioClient)
                cliente_lm.model = 'simulado'
                cliente_lm.base_url = 'http://prueba.local/v1'
                cliente_lm.last_usage = None
                cliente_lm._timeout_config = replace(TimeoutConfig(), first_content=.3, idle=.04)
                controlador.llm_service = LLMService(cliente_lm)
                llamado = []
                async def memoria(_):
                    llamado.append(True)
                    return {'guardar': False}
                controlador.memory_extractor = SimpleNamespace(analizar=memoria)
                stream = Stream([evento('parcial\n')], suspendido=True)
                response = httpx.Response(200, stream=stream)
                client = httpx.AsyncClient(transport=httpx.MockTransport(lambda _: response))
                worker = ChatWorker(controlador, 'prompt', 'g', cid)
                with patch('backend.lmstudio.httpx.AsyncClient', return_value=client):
                    worker.start()
                    self.assertTrue(worker.wait(5000))
                self.assertEqual(worker.resultado.estado, 'error')
                self.assertEqual(worker.resultado.texto, 'parcial\n')
                self.assertIn('timeout_idle', worker.resultado.error)
                self.assertEqual(store.obtener('g', cid)[4], 'error')
                self.assertEqual(db.get_context_messages(cid), [('user', 'prompt'), ('assistant', 'parcial\n')])
                self.assertEqual(llamado, [])
                with db.connect() as con:
                    self.assertEqual(con.execute('PRAGMA integrity_check').fetchone(), ('ok',))
                    self.assertEqual(con.execute('PRAGMA foreign_key_check').fetchall(), [])
            finally:
                db.close()

    def test_timeout_y_fallo_de_cierre_preservan_causa_y_parcial(self):
        from backend.llm_service import LLMService
        from gui.main_window import ChatWorker
        from test_instrumentacion_rendimiento import controlador_simulado
        c, guardados = controlador_simulado('sin usar')
        c.iniciar_generacion('g', 123)
        lm = LMStudioClient.__new__(LMStudioClient)
        lm.model, lm.base_url, lm.last_usage = 'simulado', 'http://prueba.local/v1', None
        lm._timeout_config = replace(TimeoutConfig(), first_content=.3, idle=.04)
        c.llm_service = LLMService(lm)
        memoria = []
        resumen = []
        async def extraer(_):
            memoria.append(True)
            return {'guardar': False}
        async def resumir(*_):
            resumen.append(True)
            return []
        c.memory_extractor.analizar = extraer
        c.summary_service.generar_resumen = resumir
        c.memory_service.contar_mensajes_conversacion = lambda _: 20
        stream = Stream([evento('parcial\n')], suspendido=True, error_cierre=True)
        response = httpx.Response(200, stream=stream)
        client = httpx.AsyncClient(transport=httpx.MockTransport(lambda _: response))
        worker = ChatWorker(c, 'prompt', 'g', 123)
        with patch('backend.lmstudio.httpx.AsyncClient', return_value=client):
            worker.start()
            self.assertTrue(worker.wait(5000))
        self.assertEqual((worker.resultado.estado, worker.resultado.texto), ('error', 'parcial\n'))
        self.assertIn('timeout_idle', worker.resultado.error)
        self.assertEqual(worker.resultado.categoria_error, 'timeout_idle')
        self.assertEqual(worker.resultado.incidencia_limpieza, 'RuntimeError')
        self.assertFalse(worker.solicitar_cancelacion('g', 123))
        self.assertFalse(memoria)
        self.assertFalse(resumen)
        self.assertTrue(client.is_closed and response.is_closed and stream.cerrado)
        self.assertTrue(stream.loop.is_closed())
        self.assertEqual(asyncio.all_tasks(stream.loop), set())
        self.assertFalse(any(x[1] == 'assistant' for x in guardados))

    def test_final_valido_y_fallo_cierre_conservan_completa_y_persisten(self):
        from backend.llm_service import LLMService
        from gui.main_window import ChatWorker
        from test_instrumentacion_rendimiento import controlador_simulado
        c, guardados = controlador_simulado('sin usar')
        c.iniciar_generacion('g', 123)
        lm = LMStudioClient.__new__(LMStudioClient)
        lm.model, lm.base_url, lm.last_usage = 'simulado', 'http://prueba.local/v1', None
        lm._timeout_config = TimeoutConfig()
        c.llm_service = LLMService(lm)
        stream = Stream([evento('final\n'), DONE], error_cierre=True)
        response = httpx.Response(200, stream=stream)
        client = httpx.AsyncClient(transport=httpx.MockTransport(lambda _: response))
        worker = ChatWorker(c, 'prompt', 'g', 123)
        with patch('backend.lmstudio.httpx.AsyncClient', return_value=client):
            worker.start()
            self.assertTrue(worker.wait(5000))
        self.assertTrue(worker._control_recepcion.confirmada)
        self.assertFalse(worker.solicitar_cancelacion('g', 123))
        self.assertEqual((worker.resultado.estado, worker.resultado.texto), ('completa', 'final\n'))
        self.assertIsNone(worker.resultado.error)
        self.assertIsNone(worker.resultado.error_persistencia)
        self.assertEqual(worker.resultado.incidencia_limpieza, 'RuntimeError')
        self.assertIn('RuntimeError', worker.error_mensaje)
        self.assertEqual([x[2] for x in guardados if x[1] == 'assistant'], ['final\n'])
        self.assertTrue(client.is_closed and response.is_closed and stream.cerrado)

    def test_stop_tardio_durante_cierre_de_final_valido(self):
        from PySide6.QtTest import QTest
        from backend.llm_service import LLMService
        from gui.main_window import ChatWorker
        from test_instrumentacion_rendimiento import controlador_simulado
        c, guardados = controlador_simulado('sin usar')
        c.iniciar_generacion('g', 123)
        lm = LMStudioClient.__new__(LMStudioClient)
        lm.model, lm.base_url, lm.last_usage = 'simulado', 'http://prueba.local/v1', None
        lm._timeout_config = TimeoutConfig()
        c.llm_service = LLMService(lm)
        stream = CierreBloqueado([evento('final'), DONE])
        response = httpx.Response(200, stream=stream)
        client = httpx.AsyncClient(transport=httpx.MockTransport(lambda _: response))
        worker = ChatWorker(c, 'prompt', 'g', 123)
        with patch('backend.lmstudio.httpx.AsyncClient', return_value=client):
            worker.start()
            try:
                limite = time.monotonic() + 5
                while not stream.cierre_listo.is_set() and time.monotonic() < limite:
                    QTest.qWait(5)
                self.assertTrue(stream.cierre_listo.is_set())
                self.assertTrue(worker._control_recepcion.confirmada)
                self.assertFalse(worker.solicitar_cancelacion('g', 123))
            finally:
                if stream.liberar_cierre is not None:
                    stream.loop.call_soon_threadsafe(stream.liberar_cierre.set)
            self.assertTrue(worker.wait(5000))
        self.assertEqual((worker.resultado.estado, worker.resultado.texto), ('completa', 'final'))
        self.assertEqual(worker.resultado.incidencia_limpieza, 'RuntimeError')
        self.assertEqual([x[2] for x in guardados if x[1] == 'assistant'], ['final'])
        self.assertTrue(client.is_closed and response.is_closed)
        self.assertTrue(stream.loop.is_closed())
        self.assertEqual(asyncio.all_tasks(stream.loop), set())

    def test_error_sse_previo_stop_no_se_convierte_en_cancelacion(self):
        from backend.llm_service import LLMService
        from gui.main_window import ChatWorker
        from test_instrumentacion_rendimiento import controlador_simulado
        c, _ = controlador_simulado('sin usar')
        c.iniciar_generacion('g', 123)
        lm = LMStudioClient.__new__(LMStudioClient)
        lm.model, lm.base_url, lm.last_usage = 'simulado', 'http://prueba.local/v1', None
        lm._timeout_config = TimeoutConfig()
        c.llm_service = LLMService(lm)
        stream = Stream([evento('parcial'), b'data: {invalido}\n\n'], error_cierre=True)
        response = httpx.Response(200, stream=stream)
        client = httpx.AsyncClient(transport=httpx.MockTransport(lambda _: response))
        worker = ChatWorker(c, 'prompt', 'g', 123)
        with patch('backend.lmstudio.httpx.AsyncClient', return_value=client):
            worker.start()
            self.assertTrue(worker.wait(5000))
        self.assertFalse(worker.solicitar_cancelacion('g', 123))
        self.assertEqual(worker.resultado.estado, 'error')
        self.assertEqual(worker.resultado.categoria_error, 'protocolo_sse')
        self.assertEqual(worker.resultado.texto, 'parcial')
        self.assertIn('JSON inválido', worker.resultado.error)
        self.assertEqual(worker.resultado.incidencia_limpieza, 'RuntimeError')
        self.assertTrue(client.is_closed and response.is_closed)

    def test_stop_antes_del_primer_fragmento_con_fallo_de_cierre(self):
        from PySide6.QtTest import QTest
        from backend.conversation import ConversationService
        from backend.database import Database
        from backend.generation_store import GenerationStore
        from backend.llm_service import LLMService
        from gui.main_window import ChatWorker
        from test_instrumentacion_rendimiento import controlador_simulado
        with tempfile.TemporaryDirectory() as carpeta:
            db = Database(os.path.join(carpeta, 'temporal.sqlite'))
            try:
                store = GenerationStore(db)
                store.migrar()
                cid = db.create_conversation('simulada')
                c, _ = controlador_simulado('sin usar')
                c.conversation, c.conversation_id = ConversationService(db), cid
                c.iniciar_generacion('g', cid)
                lm = LMStudioClient.__new__(LMStudioClient)
                lm.model, lm.base_url, lm.last_usage = 'simulado', 'http://prueba.local/v1', None
                lm._timeout_config = replace(TimeoutConfig(), first_content=2)
                c.llm_service = LLMService(lm)
                memoria = []
                async def extraer(_):
                    memoria.append(True)
                    return {'guardar': False}
                c.memory_extractor.analizar = extraer
                stream = Stream(suspendido=True, error_cierre=True)
                response = httpx.Response(200, stream=stream)
                client = httpx.AsyncClient(transport=httpx.MockTransport(lambda _: response))
                worker = ChatWorker(c, 'prompt', 'g', cid)
                with patch('backend.lmstudio.httpx.AsyncClient', return_value=client):
                    worker.start()
                    limite = time.monotonic() + 5
                    while not stream.esperando.is_set() and time.monotonic() < limite:
                        QTest.qWait(5)
                    self.assertTrue(stream.esperando.is_set())
                    self.assertTrue(worker.solicitar_cancelacion('g', cid))
                    self.assertTrue(worker.wait(5000))
                self.assertTrue(worker._control_recepcion.cancelada)
                self.assertEqual((worker.resultado.estado, worker.resultado.texto), ('cancelada', ''))
                self.assertEqual(worker.resultado.incidencia_limpieza, 'RuntimeError')
                self.assertEqual((worker.resultado.generacion_id, worker.resultado.conversation_id), ('g', cid))
                self.assertEqual(db.get_messages(cid), [('user', 'prompt')])
                self.assertEqual(db.get_context_messages(cid), [])
                self.assertEqual(store.obtener('g', cid)[4], 'cancelada')
                self.assertEqual(memoria, [])
                self.assertTrue(client.is_closed and response.is_closed and stream.cerrado)
                self.assertTrue(stream.loop.is_closed())
                self.assertEqual(asyncio.all_tasks(stream.loop), set())
                with db.connect() as con:
                    self.assertEqual(con.execute('PRAGMA integrity_check').fetchone(), ('ok',))
                    self.assertEqual(con.execute('PRAGMA foreign_key_check').fetchall(), [])
            finally:
                db.close()

    def test_final_valido_con_fallo_persistencia_no_afirma_guardado(self):
        from backend.conversation import ConversationService
        from backend.database import Database
        from backend.generation_store import GenerationStore
        from backend.llm_service import LLMService
        from gui.main_window import ChatWorker
        from test_instrumentacion_rendimiento import controlador_simulado
        with tempfile.TemporaryDirectory() as carpeta:
            db = Database(os.path.join(carpeta, 'temporal.sqlite'))
            try:
                store = GenerationStore(db)
                store.migrar()
                cid = db.create_conversation('simulada')
                with db.connect() as con:
                    con.execute("CREATE TRIGGER fallo_persistencia BEFORE UPDATE ON generations BEGIN SELECT RAISE(ABORT, 'fallo simulado'); END")
                c, _ = controlador_simulado('sin usar')
                c.conversation, c.conversation_id = ConversationService(db), cid
                c.iniciar_generacion('g', cid)
                lm = LMStudioClient.__new__(LMStudioClient)
                lm.model, lm.base_url, lm.last_usage = 'simulado', 'http://prueba.local/v1', None
                lm._timeout_config = TimeoutConfig()
                c.llm_service = LLMService(lm)
                stream = Stream([evento('respuesta'), DONE], error_cierre=True)
                response = httpx.Response(200, stream=stream)
                client = httpx.AsyncClient(transport=httpx.MockTransport(lambda _: response))
                worker = ChatWorker(c, 'prompt', 'g', cid)
                with patch('backend.lmstudio.httpx.AsyncClient', return_value=client):
                    worker.start()
                    self.assertTrue(worker.wait(5000))
                self.assertTrue(worker._control_recepcion.confirmada)
                self.assertEqual(worker.resultado.estado, 'completa')
                self.assertEqual(worker.resultado.texto, 'respuesta')
                self.assertEqual(worker.resultado.incidencia_limpieza, 'RuntimeError')
                self.assertIn('No se pudo guardar', worker.resultado.error_persistencia)
                self.assertIn('No se pudo guardar', worker.error_mensaje)
                self.assertEqual(db.get_messages(cid), [('user', 'prompt')])
                self.assertEqual(store.obtener('g', cid)[4], 'generando')
                self.assertTrue(client.is_closed and response.is_closed)
            finally:
                db.close()

    def test_controles_se_restauran_tras_stop_y_error_de_cierre(self):
        from PySide6.QtTest import QTest
        from backend.conversation import ConversationService
        from backend.database import Database
        from backend.generation_store import GenerationStore
        from backend.llm_service import LLMService
        from gui.main_window import MainWindow
        from test_instrumentacion_rendimiento import controlador_simulado
        with tempfile.TemporaryDirectory() as carpeta:
            db = Database(os.path.join(carpeta, 'temporal.sqlite'))
            try:
                store = GenerationStore(db)
                store.migrar()
                cid = db.create_conversation('simulada')
                c, _ = controlador_simulado('sin usar')
                c.conversation, c.conversation_id = ConversationService(db), cid
                c.local_ai = SimpleNamespace(db=db)
                lm = LMStudioClient.__new__(LMStudioClient)
                lm.model, lm.base_url, lm.last_usage = 'simulado', 'http://prueba.local/v1', None
                lm._timeout_config = replace(TimeoutConfig(), first_content=2)
                c.llm_service = LLMService(lm)
                stream = Stream(suspendido=True, error_cierre=True)
                response = httpx.Response(200, stream=stream)
                client = httpx.AsyncClient(transport=httpx.MockTransport(lambda _: response))
                with patch('gui.main_window.GUIController', return_value=c), \
                     patch('backend.lmstudio.httpx.AsyncClient', return_value=client):
                    ventana = MainWindow()
                    try:
                        ventana.entrada.setText('prompt')
                        ventana.enviar_mensaje()
                        worker = ventana.worker
                        limite = time.monotonic() + 5
                        while not stream.esperando.is_set() and time.monotonic() < limite:
                            QTest.qWait(5)
                        self.assertTrue(stream.esperando.is_set())
                        ventana.boton_enviar.click()
                        self.assertEqual(ventana._estado_generacion, 'deteniendo')
                        limite = time.monotonic() + 5
                        while ventana._generacion_activa is not None and time.monotonic() < limite:
                            QTest.qWait(5)
                        self.assertIsNone(ventana._generacion_activa)
                        self.assertEqual(worker.resultado.estado, 'cancelada')
                        self.assertEqual(worker.resultado.incidencia_limpieza, 'RuntimeError')
                        self.assertEqual(ventana.boton_enviar.text(), '')
                        self.assertFalse(ventana.boton_enviar.icon().isNull())
                        self.assertTrue(ventana.boton_enviar.isEnabled())
                        self.assertEqual(ventana.burbuja_usuario_actual.indicador_estado.text(), 'Generación detenida')
                        self.assertEqual(store.obtener(worker.generacion_id, cid)[4], 'cancelada')
                        self.assertIsNone(ventana.worker)
                    finally:
                        ventana.close()
                        ventana.deleteLater()
                        QTest.qWait(10)
            finally:
                db.close()
