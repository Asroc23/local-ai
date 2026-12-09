"""Clasificación estructurada de SSE e integración con almacenes temporales."""
import unittest
import os
from contextlib import aclosing
from unittest.mock import patch

import httpx
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QListWidgetItem
from backend.lmstudio_errors import LMStudioError, LMStudioProtocolError, LMStudioTimeout
from backend.database import Database
from backend.conversation import ConversationService
from backend.generation_store import GenerationStore
from gui.chat_bubble import ChatBubble
from gui.main_window import MainWindow
from gui import performance
import test_cancelacion_cooperativa as sse
import test_integracion_timeouts as integracion
import test_persistencia_integrada_cli as cli_fixture
import test_ui_stop as gui


class ClasificacionSSE(unittest.IsolatedAsyncioTestCase):
    async def comprobar(self, bloques, tipo, cierre_falla=False):
        stream = sse.FlujoSimulado(bloques, error_cierre=cierre_falla)
        lm, cliente, respuesta = sse.cliente_fake(stream)
        parcial = []
        with patch('backend.lmstudio.httpx.AsyncClient', return_value=cliente):
            with self.assertRaises(tipo) as capturado:
                async with aclosing(lm.chat_stream([])) as flujo:
                    async for texto in flujo:
                        parcial.append(texto)
        self.assertTrue(cliente.is_closed)
        self.assertTrue(respuesta.is_closed)
        self.assertTrue(stream.cerrado)
        return capturado.exception, ''.join(parcial)

    async def test_eventos_invalidos_y_eof(self):
        for evento in (b'data: {invalido}\n\n', b'data: []\n\n',
                       b'data: {"choices":"mal"}\n\n', b''):
            with self.subTest(evento=evento):
                error, texto = await self.comprobar([evento], LMStudioProtocolError)
                self.assertEqual(error.categoria, 'protocolo_sse')
                self.assertEqual(texto, '')

    async def test_parcial_exacto_y_error_limpieza(self):
        error, parcial = await self.comprobar([
            b'data: {"choices":[{"delta":{"content":"  a\\n  "}}]}\n\n',
            b'data: {invalido}\n\n'], LMStudioProtocolError, True)
        self.assertEqual(parcial, '  a\n  ')
        self.assertEqual(error.categoria, 'protocolo_sse')
        self.assertEqual(error._local_ai_incidencia_limpieza, 'RuntimeError')

    async def test_evento_servidor_no_es_error_protocolo(self):
        error, _ = await self.comprobar([b'data: {"error":{"message":"fallo"}}\n\n'], LMStudioError)
        self.assertNotIsInstance(error, LMStudioProtocolError)

    async def test_http_y_conexion_no_son_protocolo(self):
        for respuesta in (httpx.Response(503), httpx.ConnectError('sin red')):
            def responder(request):
                if isinstance(respuesta, Exception):
                    raise respuesta
                return respuesta
            cliente = httpx.AsyncClient(transport=httpx.MockTransport(responder))
            lm, _, _ = sse.cliente_fake(sse.FlujoSimulado([]))
            with patch('backend.lmstudio.httpx.AsyncClient', return_value=cliente):
                with self.assertRaises(LMStudioError) as e:
                    async with aclosing(lm.chat_stream([])) as flujo:
                        _ = [x async for x in flujo]
            self.assertNotIsInstance(e.exception, (LMStudioProtocolError, LMStudioTimeout))
            self.assertTrue(cliente.is_closed)

    async def test_interrupcion_tardia_no_reemplaza_error_confirmado(self):
        class Stack:
            async def aclose(self):
                raise KeyboardInterrupt()
        for principal in (LMStudioProtocolError('inválido'), LMStudioTimeout('timeout_finish', 'finalizacion', 1, 1)):
            with self.subTest(tipo=type(principal).__name__):
                await sse.LMStudioClient._cerrar(Stack(), principal)
                incidencia = (principal.fallo_limpieza if isinstance(principal, LMStudioTimeout)
                              else principal._local_ai_incidencia_limpieza)
                self.assertEqual(incidencia, 'KeyboardInterrupt')


class ProtocoloCLI(unittest.TestCase):
    setUp = integracion.IntegracionTimeoutCLI.setUp

    def tearDown(self):
        with self.f.db.connect() as c:
            self.assertEqual(c.execute('SELECT version FROM generation_schema').fetchone(), (1,))
            self.assertEqual(c.execute("SELECT count(*) FROM generations WHERE status='generando'").fetchone(), (0,))
        integracion.IntegracionTimeoutCLI.tearDown(self)

    def test_protocolo_con_y_sin_parcial_y_contexto(self):
        for parcial in ('', '  parcial\n'):
            with self.subTest(parcial=parcial):
                self.f.guardados_memoria.clear()
                app, modelo = self.f.construir([([parcial] if parcial else [], LMStudioProtocolError('inválido')), (['ok'], None)])
                salida = self.f.ejecutar_cli(app, ['pregunta', 'continuar', '/salir'])
                self.assertIn('Error en el protocolo de transmisión', salida)
                with self.f.db.connect() as c:
                    fila = c.execute('SELECT generation_id,conversation_id,status,error_type FROM generations ORDER BY rowid DESC LIMIT 1 OFFSET 1').fetchone()
                    self.assertEqual(fila[2:], ('error', 'protocolo_sse'))
                    self.assertEqual(c.execute("SELECT count(*) FROM messages WHERE role='assistant' AND content=''").fetchone()[0], 0)
                GenerationStore(self.f.db).finalizar(fila[0], fila[1], 'cancelada', 'distinto')
                self.assertEqual(GenerationStore(self.f.db).obtener(fila[0], fila[1])[4], 'error')
                self.assertEqual(self.f.guardados_memoria, ['continuar'])
                if parcial:
                    self.assertEqual(modelo.contextos[1][-2]['content'], parcial)
                else:
                    self.assertNotIn('pregunta', [m['content'] for m in modelo.contextos[1]])

    def test_cierre_fallido_final_valido_y_protocolo(self):
        for bloques, estado, categoria in (
            ([b'data: {"choices":[{"delta":{"content":"parcial"}}]}\n\n', b'data: [DONE]\n\n'], 'completa', None),
            ([b'data: {"choices":[{"delta":{"content":"parcial"}}]}\n\n', b'data: {invalido}\n\n'], 'error', 'protocolo_sse'),
        ):
            with self.subTest(estado=estado):
                stream = sse.FlujoSimulado(bloques, error_cierre=True)
                lm, cliente, respuesta = sse.cliente_fake(stream)
                app, _ = self.f.construir([])
                app.llm_service = lm
                with patch('backend.lmstudio.httpx.AsyncClient', return_value=cliente):
                    salida = self.f.ejecutar_cli(app, ['pregunta', '/salir'])
                self.assertEqual(salida.count('Incidencia durante el cierre'), 1)
                with self.f.db.connect() as c:
                    self.assertEqual(c.execute('SELECT status,error_type FROM generations ORDER BY rowid DESC LIMIT 1').fetchone(), (estado, categoria))
                    self.assertEqual(c.execute("SELECT content FROM messages WHERE role='assistant' ORDER BY rowid DESC LIMIT 1").fetchone(), ('parcial',))
                self.assertTrue(cliente.is_closed and respuesta.is_closed and stream.cerrado)

    def test_carreras_cli_interrupcion_y_errores_con_cierre(self):
        class Stream(httpx.AsyncByteStream):
            def __init__(self, bloques, error_lectura, error_cierre):
                self.bloques = bloques
                self.error_lectura = error_lectura
                self.error_cierre = error_cierre
                self.cerrado = False
            async def __aiter__(self):
                for bloque in self.bloques:
                    yield bloque
                if self.error_lectura:
                    raise self.error_lectura
            async def aclose(self):
                self.cerrado = True
                raise self.error_cierre

        parcial = b'data: {"choices":[{"delta":{"content":"parcial"}}]}\n\n'
        casos = [
            ([], KeyboardInterrupt(), RuntimeError('cierre'), 'cancelada', None),
            ([parcial], KeyboardInterrupt(), RuntimeError('cierre'), 'cancelada', None),
            ([parcial], httpx.ReadTimeout('simulado'), RuntimeError('cierre'), 'error', 'timeout_read'),
            ([parcial], httpx.ReadTimeout('simulado'), KeyboardInterrupt(), 'error', 'timeout_read'),
            ([parcial, b'data: {invalido}\n\n'], None, KeyboardInterrupt(), 'error', 'protocolo_sse'),
        ]
        for bloques, lectura, cierre, estado, categoria in casos:
            with self.subTest(estado=estado, categoria=categoria, lectura=type(lectura).__name__, parcial=bool(bloques)):
                stream = Stream(bloques, lectura, cierre)
                lm, cliente, respuesta = sse.cliente_fake(stream)
                app, _ = self.f.construir([])
                app.llm_service = lm
                with patch('backend.lmstudio.httpx.AsyncClient', return_value=cliente):
                    if estado == 'cancelada':
                        with self.assertRaises(KeyboardInterrupt):
                            self.f.ejecutar_cli(app, ['pregunta'])
                    else:
                        salida = self.f.ejecutar_cli(app, ['pregunta', '/salir'])
                        self.assertEqual(salida.count('Incidencia durante el cierre'), 1)
                with self.f.db.connect() as c:
                    gid, status, tipo = c.execute('SELECT generation_id,status,error_type FROM generations ORDER BY rowid DESC LIMIT 1').fetchone()
                    self.assertEqual((status, tipo), (estado, categoria))
                    self.assertEqual(c.execute('SELECT count(*) FROM messages WHERE id IN (SELECT response_message_id FROM generations WHERE generation_id=?)', (gid,)).fetchone()[0], int(bool(bloques)))
                self.assertTrue(cliente.is_closed and respuesta.is_closed and stream.cerrado)

    def test_cli_a_gui_timeout_y_protocolo_con_parcial(self):
        for error, categoria in ((LMStudioTimeout('timeout_idle', 'contenido', 1, 1), 'timeout_idle'),
                                 (LMStudioProtocolError('inválido'), 'protocolo_sse')):
            with self.subTest(categoria=categoria):
                app, _ = self.f.construir([(['  parcial\n'], error)])
                self.f.ejecutar_cli(app, ['pregunta', '/salir'])
                with self.f.db.connect() as con:
                    cid = con.execute('SELECT conversation_id FROM generations ORDER BY rowid DESC LIMIT 1').fetchone()[0]
                ruta = self.f.db.db_path
                self.f.db.close()
                self.f.db = Database(ruta)
                c, _ = gui.controlador_simulado('respuesta gui')
                c.conversation_id = cid
                c.conversation = ConversationService(self.f.db)
                c.local_ai = type('Local', (), {'db': self.f.db})()
                app_gui, _ = self.f.construir([])
                c.memory_service = app_gui.memory_service
                c.messages = app_gui.memory.cargar_memoria(cid)
                contextos = []
                async def continuar(mensajes):
                    contextos.extend(mensajes)
                    yield 'respuesta gui'
                c.llm_service.chat_stream = continuar
                c.abrir_conversacion = lambda identificador: {'conversation_id': identificador}
                with patch('gui.main_window.GUIController', return_value=c):
                    ventana = MainWindow()
                try:
                    item = QListWidgetItem('prueba')
                    item.setData(Qt.ItemDataRole.UserRole, cid)
                    ventana.seleccionar_conversacion(item)
                    burbujas = [ventana.layout_mensajes.itemAt(i).widget() for i in range(ventana.layout_mensajes.count())]
                    asistente = next(b for b in burbujas if isinstance(b, ChatBubble) and b.role == 'assistant')
                    self.assertEqual(asistente.content, '  parcial\n')
                    esperado = ('Error en el protocolo de transmisión.' if categoria == 'protocolo_sse'
                                else integracion.MENSAJES_TIMEOUT[categoria])
                    self.assertEqual(asistente.indicador_estado.text(), esperado)
                    self.assertEqual(self.f.db.get_context_messages(cid), [('user', 'pregunta'), ('assistant', '  parcial\n')])
                    ventana.entrada.setText('continuar')
                    ventana.enviar_mensaje()
                    gui.esperar(lambda: ventana._generacion_activa is None)
                    self.assertEqual(contextos[-2:], [{'role': 'assistant', 'content': '  parcial\n'},
                                                       {'role': 'user', 'content': 'continuar'}])
                finally:
                    ventana.close()
                    ventana.deleteLater()
                    gui.APP.processEvents()
                self.f.db = Database(ruta)


class ProtocoloGUI(unittest.TestCase):
    setUp = integracion.IntegracionTimeoutGUI.setUp

    def tearDown(self):
        with self.f.db.connect() as c:
            self.assertEqual(c.execute('SELECT version FROM generation_schema').fetchone(), (1,))
            self.assertEqual(c.execute("SELECT count(*) FROM generations WHERE status='generando'").fetchone(), (0,))
        integracion.IntegracionTimeoutGUI.tearDown(self)

    def test_protocolo_reapertura_y_contexto(self):
        parcial = '  parcial\n'
        secundarias = []
        async def secundaria(*_):
            secundarias.append(True)
        self.f.c.memory_extractor.analizar = secundaria
        self.f.c.summary_service.generar_resumen = secundaria
        async def flujo(_):
            yield parcial
            raise LMStudioProtocolError('inválido')
        trabajador = self.f.iniciar(flujo)
        gui.esperar(lambda: self.f.w._generacion_activa is None)
        self.assertEqual(trabajador.resultado.categoria_error, 'protocolo_sse')
        self.assertEqual(trabajador.resultado.texto, parcial)
        with self.f.db.connect() as c:
            self.assertEqual(c.execute('SELECT status,error_type FROM generations').fetchone(), ('error', 'protocolo_sse'))
        self.assertEqual(self.f.db.get_context_messages(self.f.cid), [('user', 'pregunta'), ('assistant', parcial)])
        self.f.c.abrir_conversacion = lambda identificador: {'conversation_id': identificador}
        item = QListWidgetItem('prueba')
        item.setData(Qt.ItemDataRole.UserRole, self.f.cid)
        self.f.w.seleccionar_conversacion(item)
        burbujas = [self.f.w.layout_mensajes.itemAt(i).widget() for i in range(self.f.w.layout_mensajes.count())]
        asistente = next(b for b in burbujas if isinstance(b, ChatBubble) and b.role == 'assistant')
        self.assertEqual(asistente.indicador_estado.text(), 'Error en el protocolo de transmisión.')
        self.assertEqual(asistente.content, parcial)
        self.assertFalse(secundarias)

    def test_indicadores_diferentes(self):
        burbuja = ChatBubble('texto', 'assistant')
        try:
            mensajes = []
            for categoria in ('protocolo_sse', 'recepcion', 'timeout_finish', None, 'desconocida'):
                burbuja.establecer_estado_generacion('error', categoria)
                mensajes.append(burbuja.indicador_estado.text())
            self.assertEqual(len(set(mensajes[:3])), 3)
            self.assertEqual(mensajes[1], mensajes[3])
            self.assertEqual(mensajes[1], mensajes[4])
        finally:
            burbuja.deleteLater()

    def test_sin_parcial_instrumentacion_y_contexto(self):
        async def flujo(_):
            raise LMStudioProtocolError('inválido')
            yield ''
        with patch.dict(os.environ, {'LOCAL_AI_PERF': '1'}), patch.object(performance._LOG, 'warning') as log:
            trabajador = self.f.iniciar(flujo)
            gui.esperar(lambda: self.f.w._generacion_activa is None)
            gui.esperar(lambda: log.called)
            diagnostico = str(log.call_args)
        self.assertEqual(trabajador.resultado.categoria_error, 'protocolo_sse')
        self.assertEqual(self.f.db.get_messages(self.f.cid), [('user', 'pregunta')])
        self.assertEqual(self.f.db.get_context_messages(self.f.cid), [])
        self.assertEqual(self.f.w.burbuja_usuario_actual.indicador_estado.text(), 'Error en el protocolo de transmisión.')
        self.assertIn('error_categoria=protocolo_sse', diagnostico)
        self.assertNotIn('pregunta', diagnostico)

    def test_gui_timeout_sin_parcial_a_cli(self):
        async def flujo(_):
            raise LMStudioTimeout('timeout_first_content', 'primer_contenido', 1, 1)
            yield ''
        self.f.iniciar(flujo)
        gui.esperar(lambda: self.f.w._generacion_activa is None)
        ruta, cid = self.f.db.db_path, self.f.cid
        self.f.w.close()
        gui.APP.processEvents()
        self.f.db.close()
        self.f.db = Database(ruta)
        fixture = cli_fixture.PruebasPersistenciaIntegrada('test_finalizacion_cli_idempotente')
        fixture.db = self.f.db
        fixture.guardados_memoria = []
        app, modelo = fixture.construir([(['respuesta'], None)])
        salida = fixture.ejecutar_cli(app, [f'/abrir {cid}', 'continuar', '/salir'])
        self.assertIn('pregunta', salida)
        self.assertEqual(modelo.contextos[0][-1]['content'], 'continuar')
        self.assertNotIn('pregunta', [m['content'] for m in modelo.contextos[0]])
        with self.f.db.connect() as c:
            self.assertEqual(c.execute("SELECT count(*) FROM messages WHERE role='assistant' AND content=''").fetchone(), (0,))
            self.assertEqual(c.execute('SELECT status,error_type FROM generations ORDER BY rowid').fetchall(), [('error', 'timeout_first_content'), ('completa', None)])
