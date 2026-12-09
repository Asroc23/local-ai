"""Carreras de recepción y persistencia con recursos y SQLite simulados."""
import asyncio
from contextlib import redirect_stdout
import io
import os
import threading
import unittest
from unittest.mock import patch

import httpx
import shiboken6
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QAbstractSlider, QLabel, QListWidgetItem
import main as cli
from backend.generation_control import CONTROL_ACTUAL
from backend.generation_store import GenerationStore
from backend.database import Database
from backend.llm_service import LLMService
from backend.lmstudio_errors import LMStudioProtocolError, LMStudioTimeout, MENSAJES_TIMEOUT
from gui import performance
from gui.chat_bubble import BloqueCodigo, BloqueTabla, ChatBubble
import test_cancelacion_cooperativa as sse
import test_persistencia_integrada_cli as cli_fixture
import test_ui_stop as gui


class CLILegado(unittest.TestCase):
    def test_timeout_y_continuidad_en_base_sin_migrar(self):
        fixture = cli_fixture.PruebasPersistenciaIntegrada('test_finalizacion_cli_idempotente')
        fixture.setUp()
        original = fixture.db
        antigua = Database(os.path.join(fixture.tmp.name, 'antigua.sqlite'))
        try:
            fixture.db = antigua
            error = LMStudioTimeout('timeout_idle', 'contenido', 1, 1)
            app, modelo = fixture.construir([(['parcial\n'], error), (['respuesta'], None)])
            salida = fixture.ejecutar_cli(app, ['primera', 'segunda', '/salir'])
            self.assertIn(MENSAJES_TIMEOUT['timeout_idle'], salida)
            self.assertIn('IA > parcial\n', salida)
            self.assertEqual(modelo.contextos[1][-1]['content'], 'segunda')
            self.assertFalse(GenerationStore(antigua).disponible())
            with antigua.connect() as c:
                self.assertEqual(c.execute("SELECT role,content FROM messages ORDER BY id").fetchall(),
                                 [('user', 'primera'), ('user', 'segunda'), ('assistant', 'respuesta')])
                self.assertEqual(c.execute('PRAGMA integrity_check').fetchone(), ('ok',))
                self.assertEqual(c.execute('PRAGMA foreign_key_check').fetchall(), [])
        finally:
            antigua.close()
            fixture.db = original
            fixture.tearDown()


class StopYProtocolo(unittest.TestCase):
    def setUp(self):
        self.f = gui.StopTests('test_cancelacion_sin_texto_no_crea_asistente')
        self.f.setUp()

    def tearDown(self):
        try:
            self.assertTrue(GenerationStore(self.f.db).disponible())
            with self.f.db.connect() as c:
                self.assertEqual(c.execute('PRAGMA integrity_check').fetchone(), ('ok',))
                self.assertEqual(c.execute('PRAGMA foreign_key_check').fetchall(), [])
                self.assertEqual(c.execute('SELECT version FROM generation_schema').fetchone(), (1,))
                self.assertEqual(c.execute("SELECT count(*) FROM generations WHERE status='generando'").fetchone(), (0,))
        finally:
            self.f.tearDown()

    def test_stop_aplicado_antes_de_protocolo_en_cierre(self):
        class Flujo(httpx.AsyncByteStream):
            def __init__(self):
                self.esperando = threading.Event()
                self.aplicada_al_cerrar = None
                self.intento_cierre = False
                self.iterador_finalizado = False
            async def __aiter__(self):
                try:
                    yield b'data: {"choices":[{"delta":{"content":"  parcial\\n"}}]}\n\n'
                    self.esperando.set()
                    await asyncio.Event().wait()
                finally:
                    self.iterador_finalizado = True
            async def aclose(self):
                self.intento_cierre = True
                self.aplicada_al_cerrar = CONTROL_ACTUAL.get().cancelada
                raise LMStudioProtocolError('fallo simulado durante el cierre')

        flujo = Flujo()
        lm, cliente, respuesta = sse.cliente_fake(flujo)
        self.f.c.llm_service = LLMService(lm)
        secundarias = []
        async def secundaria(*_):
            secundarias.append(True)
        self.f.c.memory_extractor.analizar = secundaria
        self.f.c.summary_service.generar_resumen = secundaria
        with patch('backend.lmstudio.httpx.AsyncClient', return_value=cliente):
            worker = self.f.iniciar(lm.chat_stream)
            gui.esperar(flujo.esperando.is_set)
            self.assertTrue(worker.solicitar_cancelacion(worker.generacion_id, self.f.cid))
            gui.esperar(lambda: self.f.w._generacion_activa is None)
        self.assertTrue(flujo.aplicada_al_cerrar)
        self.assertTrue(worker._control_recepcion.cancelada)
        self.assertEqual((worker.resultado.estado, worker.resultado.categoria_error), ('cancelada', None))
        self.assertEqual(worker.resultado.incidencia_limpieza, 'LMStudioProtocolError')
        self.assertEqual(worker.resultado.texto, '  parcial\n')
        self.assertIn('cierre de la conexión', self.f.w.burbuja_ia.aviso_generacion.text())
        self.assertEqual((worker.resultado.generacion_id, worker.resultado.conversation_id), (worker.generacion_id, self.f.cid))
        self.assertEqual(self.f.db.get_messages(self.f.cid), [('user', 'pregunta'), ('assistant', '  parcial\n')])
        self.assertFalse(secundarias)
        self.assertTrue(flujo.iterador_finalizado and flujo.intento_cierre and cliente.is_closed)
        self.assertTrue(not shiboken6.isValid(worker) or not worker.isRunning())
        with self.f.db.connect() as c:
            self.assertEqual(c.execute('SELECT status,error_type FROM generations').fetchone(), ('cancelada', None))
            self.assertEqual(c.execute("SELECT count(*) FROM messages WHERE role='assistant' AND content=''").fetchone(), (0,))
            self.assertEqual(c.execute('PRAGMA integrity_check').fetchone(), ('ok',))
            self.assertEqual(c.execute('PRAGMA foreign_key_check').fetchall(), [])

    def test_sin_memorias_ni_resumen_necesario_no_es_error(self):
        async def flujo(_):
            yield 'respuesta completa'
        memoria = []
        resumen = []
        async def extraer(_):
            memoria.append(True)
            return {'guardar': False}
        async def resumir(*_):
            resumen.append(True)
        self.f.c.memory_extractor.analizar = extraer
        self.f.c.summary_service.generar_resumen = resumir
        worker = self.f.iniciar(flujo)
        gui.esperar(lambda: self.f.w._generacion_activa is None)
        self.assertEqual(memoria, [True])
        self.assertEqual(resumen, [])
        self.assertEqual((worker.resultado.estado, worker.resultado.error_procesamiento), ('completa', None))
        self.assertFalse(self.f.w.burbuja_ia.aviso_generacion.isVisible())
        self.assertEqual(self.f.db.get_messages(self.f.cid), [('user', 'pregunta'), ('assistant', 'respuesta completa')])

    def test_timeout_resumen_preserva_memoria_confirmada(self):
        async def flujo(_):
            yield 'respuesta completa'
        async def extraer(_):
            return {'guardar': True, 'category': 'cat', 'key': 'clave', 'value': 'valor'}
        def guardar(_):
            self.f.db.save_memory('cat', 'clave', 'valor')
        async def resumir(*_):
            raise LMStudioTimeout('timeout_total', 'resumen', 1, 1)
        self.f.c.memory_extractor.analizar = extraer
        self.f.c.memory_service.guardar_memoria_automatica = guardar
        self.f.c.memory_service.contar_mensajes_conversacion = lambda _: 20
        self.f.c.summary_service.obtener_ultimo_resumen = lambda _: 0
        self.f.c.summary_service.generar_resumen = resumir
        worker = self.f.iniciar(flujo)
        gui.esperar(lambda: self.f.w._generacion_activa is None)
        self.assertEqual((worker.resultado.estado, worker.resultado.etapa_procesamiento), ('completa', 'resumen'))
        self.assertTrue(any('valor' in tuple(map(str, fila)) for fila in self.f.db.get_memories()))
        self.assertEqual(self.f.db.get_messages(self.f.cid), [('user', 'pregunta'), ('assistant', 'respuesta completa')])

    def test_instrumentacion_separa_timeout_y_limpieza(self):
        async def flujo(_):
            yield 'TEXTO_PRIVADO'
            error = LMStudioTimeout('timeout_idle', 'contenido', 1, 1)
            error.fallo_limpieza = 'RuntimeError'
            raise error
        with patch.dict(os.environ, {'LOCAL_AI_PERF': '1'}), patch.object(performance._LOG, 'warning') as log:
            self.f.iniciar(flujo)
            gui.esperar(lambda: self.f.w._generacion_activa is None)
            gui.esperar(lambda: log.called)
            diagnostico = str(log.call_args)
        self.assertIn('timeout_categoria=timeout_idle', diagnostico)
        self.assertIn('estado_principal=error', diagnostico)
        self.assertIn('incidencia_limpieza=1', diagnostico)
        self.assertNotIn('TEXTO_PRIVADO', diagnostico)

    def test_instrumentacion_separa_respuesta_de_timeout_secundario(self):
        async def flujo(_):
            yield 'RESPUESTA_PRIVADA'
        async def memoria(_):
            raise LMStudioTimeout('timeout_total', 'memoria', 1, 1)
        self.f.c.memory_extractor.analizar = memoria
        with patch.dict(os.environ, {'LOCAL_AI_PERF': '1'}), patch.object(performance._LOG, 'warning') as log:
            self.f.iniciar(flujo)
            gui.esperar(lambda: self.f.w._generacion_activa is None)
            gui.esperar(lambda: log.called)
            diagnostico = str(log.call_args)
        self.assertIn('estado_principal=completa', diagnostico)
        self.assertIn('incidencia_secundaria=1', diagnostico)
        self.assertIn('timeout_etapa=memoria', diagnostico)
        self.assertNotIn('RESPUESTA_PRIVADA', diagnostico)

    def test_instrumentacion_ausente_del_entorno_desactivada(self):
        async def flujo(_):
            yield 'respuesta'
        with patch.dict(os.environ), patch.object(performance._LOG, 'warning') as log:
            os.environ.pop('LOCAL_AI_PERF', None)
            self.f.iniciar(flujo)
            gui.esperar(lambda: self.f.w._generacion_activa is None)
            QTest.qWait(150)
            log.assert_not_called()

    def test_timeout_reapertura_sin_duplicar_indicador(self):
        async def flujo(_):
            yield 'parcial'
            raise LMStudioTimeout('timeout_idle', 'contenido', 1, 1)
        self.f.iniciar(flujo)
        gui.esperar(lambda: self.f.w._generacion_activa is None)
        self.f.c.abrir_conversacion = lambda identificador: {'conversation_id': identificador}
        item = QListWidgetItem('prueba')
        item.setData(Qt.ItemDataRole.UserRole, self.f.cid)
        for _ in range(2):
            self.f.w.seleccionar_conversacion(item)
            burbujas = [self.f.w.layout_mensajes.itemAt(i).widget() for i in range(self.f.w.layout_mensajes.count())]
            asistentes = [b for b in burbujas if isinstance(b, ChatBubble) and b.role == 'assistant']
            self.assertEqual([(b.content, b.indicador_estado.text()) for b in asistentes], [('parcial', MENSAJES_TIMEOUT['timeout_idle'])])
            self.assertEqual(sum(label.text() == MENSAJES_TIMEOUT['timeout_idle']
                                 for label in asistentes[0].findChildren(QLabel)), 1)

    def test_indicadores_timeout_en_ruta_gui_completa(self):
        for categoria in ('timeout_connect', 'timeout_first_content', 'timeout_idle', 'timeout_finish'):
            with self.subTest(categoria=categoria):
                async def flujo(_, tipo=categoria):
                    raise LMStudioTimeout(tipo, 'contenido', 1, 1)
                    yield ''
                worker = self.f.iniciar(flujo)
                gui.esperar(lambda: self.f.w._generacion_activa is None)
                self.assertEqual(worker.resultado.categoria_error, categoria)
                self.assertEqual(self.f.w.burbuja_usuario_actual.indicador_estado.text(), MENSAJES_TIMEOUT[categoria])
                with self.f.db.connect() as c:
                    self.assertEqual(c.execute('SELECT status,error_type FROM generations ORDER BY rowid DESC LIMIT 1').fetchone(), ('error', categoria))

    def test_historial_categorias_anteriores_desconocidas_y_nulas(self):
        self.f.db.save_message(self.f.cid, 'user', 'prompt antiguo')
        self.f.db.save_message(self.f.cid, 'assistant', 'respuesta antigua')
        for indice, categoria in enumerate(('recepcion', 'desconocida', None)):
            identificador = f'historica-{indice}'
            self.f.store.iniciar(identificador, self.f.cid, f'pregunta {indice}')
            self.f.store.finalizar(identificador, self.f.cid, 'error', f'parcial {indice}', categoria)
        self.f.c.abrir_conversacion = lambda identificador: {'conversation_id': identificador}
        item = QListWidgetItem('historial')
        item.setData(Qt.ItemDataRole.UserRole, self.f.cid)
        self.f.w.seleccionar_conversacion(item)
        burbujas = [self.f.w.layout_mensajes.itemAt(i).widget() for i in range(self.f.w.layout_mensajes.count())]
        asistentes = [b for b in burbujas if isinstance(b, ChatBubble) and b.role == 'assistant']
        self.assertEqual([(b.content, b.indicador_estado.text()) for b in asistentes],
                         [('respuesta antigua', '')] + [(f'parcial {i}', 'Error de recepción') for i in range(3)])
        with self.f.db.connect() as c:
            self.assertEqual(c.execute('SELECT error_type FROM generations ORDER BY rowid').fetchall(),
                             [('recepcion',), ('desconocida',), (None,)])

    def test_timeout_respeta_navegacion_y_copia_de_parcial(self):
        for i in range(14):
            self.f.w.layout_mensajes.insertWidget(self.f.w.layout_mensajes.count() - 1,
                ChatBubble(('Mensaje de prueba ' * 40) + str(i), 'assistant'))
        listo = threading.Event()
        liberar = {}
        texto = '| A | B |\n|---|---|\n| 1 | 2 |\n\n```python\nprint("á")\n```\n'
        async def flujo(_):
            yield texto
            liberar['loop'] = asyncio.get_running_loop()
            liberar['evento'] = asyncio.Event()
            listo.set()
            await liberar['evento'].wait()
            raise LMStudioTimeout('timeout_idle', 'contenido', 1, 1)
        self.f.iniciar(flujo)
        try:
            gui.esperar(listo.is_set)
            QTest.qWait(80)
            barra = self.f.w.area_mensajes.verticalScrollBar()
            self.assertGreater(barra.maximum(), 0)
            barra.triggerAction(QAbstractSlider.SliderAction.SliderToMinimum)
            gui.APP.processEvents()
            self.assertFalse(self.f.w._seguir_final)
            posicion = barra.value()
        finally:
            if liberar:
                liberar['loop'].call_soon_threadsafe(liberar['evento'].set)
        gui.esperar(lambda: self.f.w._generacion_activa is None)
        QTest.qWait(80)
        self.assertFalse(self.f.w._seguir_final)
        self.assertEqual(barra.value(), posicion)
        self.assertLess(barra.value(), barra.maximum())
        self.assertTrue(self.f.w.boton_ir_final.isVisible())
        codigo = self.f.w.burbuja_ia.findChild(BloqueCodigo)
        tabla = self.f.w.burbuja_ia.findChild(BloqueTabla)
        self.assertIsNotNone(codigo)
        self.assertIsNotNone(tabla)
        codigo.boton_copiar.click()
        self.assertEqual(gui.APP.clipboard().text(), 'print("á")\n')
        tabla.boton_copiar.click()
        self.assertIn('1\t2', gui.APP.clipboard().text())
        self.assertNotIn(MENSAJES_TIMEOUT['timeout_idle'], gui.APP.clipboard().text())


class CLILimpiezaPersistencia(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.f = cli_fixture.PruebasPersistenciaIntegrada('test_finalizacion_cli_idempotente')
        self.f.setUp()

    def tearDown(self):
        try:
            pendientes_esperadas = int(self._testMethodName == 'test_timeout_limpieza_y_persistencia_sin_tareas_residuales')
            self.assertTrue(GenerationStore(self.f.db).disponible())
            with self.f.db.connect() as c:
                self.assertEqual(c.execute('PRAGMA integrity_check').fetchone(), ('ok',))
                self.assertEqual(c.execute('PRAGMA foreign_key_check').fetchall(), [])
                self.assertEqual(c.execute('SELECT version FROM generation_schema').fetchone(), (1,))
                self.assertEqual(c.execute("SELECT count(*) FROM generations WHERE status='generando'").fetchone(), (pendientes_esperadas,))
        finally:
            self.f.tearDown()

    async def test_carreras_cli_sin_tareas_residuales_antes_de_cerrar_bucle(self):
        class Flujo(httpx.AsyncByteStream):
            def __init__(self, bloques, lectura, cierre):
                self.bloques, self.lectura, self.cierre = bloques, lectura, cierre
                self.tarea_recepcion = None
                self.iterador_finalizado = False
                self.cierre_intentado = False
                self.iterador = None
            def __aiter__(self):
                self.iterador = self._iterar()
                return self.iterador
            async def _iterar(self):
                self.tarea_recepcion = asyncio.current_task()
                try:
                    for bloque in self.bloques:
                        yield bloque
                    if self.lectura:
                        raise self.lectura
                finally:
                    self.iterador_finalizado = True
            async def aclose(self):
                self.cierre_intentado = True
                if self.iterador is not None:
                    await self.iterador.aclose()
                raise self.cierre

        parcial = b'data: {"choices":[{"delta":{"content":"parcial"}}]}\n\n'
        casos = [
            ([], KeyboardInterrupt(), RuntimeError('cierre'), 'cancelada', None),
            ([parcial], KeyboardInterrupt(), RuntimeError('cierre'), 'cancelada', None),
            ([parcial], httpx.ReadTimeout('simulado'), RuntimeError('cierre'), 'error', 'timeout_read'),
            ([parcial], httpx.ReadTimeout('simulado'), KeyboardInterrupt(), 'error', 'timeout_read'),
            ([parcial, b'data: {invalido}\n\n'], None, KeyboardInterrupt(), 'error', 'protocolo_sse'),
            ([parcial, b'data: [DONE]\n\n'], None, RuntimeError('cierre'), 'completa', None),
        ]
        loop = asyncio.get_running_loop()
        for bloques, lectura, cierre, estado, categoria in casos:
            with self.subTest(estado=estado, categoria=categoria, lectura=type(lectura).__name__, parcial=bool(bloques)):
                flujo = Flujo(bloques, lectura, cierre)
                lm, cliente, respuesta = sse.cliente_fake(flujo)
                app, _ = self.f.construir([])
                app.llm_service = lm
                excepciones = []
                anterior = loop.get_exception_handler()
                loop.set_exception_handler(lambda _, contexto: excepciones.append(contexto))
                antes = set(asyncio.all_tasks())
                resultado = []
                async def ejecutar():
                    try:
                        await cli.main()
                    except KeyboardInterrupt as exc:
                        resultado.append(type(exc))
                try:
                    with patch.object(cli, 'LocalAI', return_value=app), \
                         patch('backend.database_lock.registrar_instancia', return_value=object()), \
                         patch('backend.lmstudio.httpx.AsyncClient', return_value=cliente), \
                         patch('builtins.input', side_effect=['pregunta', '/salir']), redirect_stdout(io.StringIO()):
                        tarea = asyncio.create_task(ejecutar())
                        await tarea
                        await asyncio.sleep(0)
                        pendientes = {t for t in asyncio.all_tasks() if t not in antes and not t.done()}
                finally:
                    loop.set_exception_handler(anterior)
                self.assertEqual(resultado, [KeyboardInterrupt] if estado == 'cancelada' else [])
                self.assertTrue(tarea.done() and flujo.tarea_recepcion.done())
                self.assertFalse(pendientes)
                self.assertFalse(excepciones)
                self.assertTrue(flujo.iterador_finalizado and flujo.cierre_intentado and cliente.is_closed)
                with self.f.db.connect() as c:
                    self.assertEqual(c.execute('SELECT status,error_type FROM generations ORDER BY rowid DESC LIMIT 1').fetchone(), (estado, categoria))

    async def test_timeout_limpieza_y_persistencia_sin_tareas_residuales(self):
        class Flujo(httpx.AsyncByteStream):
            def __init__(self):
                self.cierre_intentado = False
                self.iterador_finalizado = False
                self.tarea_recepcion = None
            async def __aiter__(self):
                self.tarea_recepcion = asyncio.current_task()
                try:
                    yield b'data: {"choices":[{"delta":{"content":"  parcial\\n"}}]}\n\n'
                    raise httpx.ReadTimeout('timeout simulado')
                finally:
                    self.iterador_finalizado = True
            async def aclose(self):
                self.cierre_intentado = True
                raise RuntimeError('fallo de cierre simulado')

        with self.f.db.connect() as c:
            c.execute("CREATE TRIGGER fallo_finalizacion BEFORE UPDATE ON generations BEGIN SELECT RAISE(ABORT, 'fallo simulado'); END")
        flujo = Flujo()
        lm, cliente, respuesta = sse.cliente_fake(flujo)
        app, _ = self.f.construir([])
        app.llm_service = lm
        secundarias = []
        async def memoria(*_):
            secundarias.append('memoria')
        async def resumen(*_):
            secundarias.append('resumen')
        app.memory_extractor.analizar = memoria
        app.summary_service.generar_resumen = resumen
        loop = asyncio.get_running_loop()
        excepciones = []
        anterior = loop.get_exception_handler()
        loop.set_exception_handler(lambda _, contexto: excepciones.append(contexto))
        tareas_antes = set(asyncio.all_tasks())
        salida = io.StringIO()
        try:
            with patch.object(cli, 'LocalAI', return_value=app), \
                 patch('backend.database_lock.registrar_instancia', return_value=object()), \
                 patch('backend.lmstudio.httpx.AsyncClient', return_value=cliente), \
                 patch.object(cli, '_finalizar_recepcion_cli', wraps=cli._finalizar_recepcion_cli) as finalizar, \
                 patch('builtins.input', side_effect=['pregunta', '/salir']), redirect_stdout(salida):
                tarea = asyncio.create_task(cli.main())
                await tarea
                await asyncio.sleep(0)
                pendientes = {t for t in asyncio.all_tasks() if t not in tareas_antes and not t.done()}
        finally:
            loop.set_exception_handler(anterior)
        texto = salida.getvalue()
        self.assertIn(MENSAJES_TIMEOUT['timeout_read'], texto)
        self.assertEqual(texto.count('Incidencia durante el cierre'), 1)
        self.assertIn('No se pudo guardar la respuesta', texto)
        self.assertNotIn('parcial se conservó', texto)
        self.assertIn('IA >   parcial\n', texto)
        self.assertEqual(finalizar.call_args.args[3:], ('error', '  parcial\n', 'timeout_read'))
        self.assertIn('Cerrando Local AI', texto)
        self.assertEqual(secundarias, [])
        self.assertTrue(tarea.done() and flujo.tarea_recepcion.done())
        self.assertFalse(pendientes)
        self.assertFalse(excepciones)
        self.assertTrue(flujo.iterador_finalizado and flujo.cierre_intentado and cliente.is_closed)
        with self.f.db.connect() as c:
            self.assertEqual(c.execute('SELECT status,error_type,response_message_id FROM generations').fetchone(), ('generando', None, None))
            self.assertEqual(c.execute("SELECT role,content FROM messages ORDER BY id").fetchall(), [('user', 'pregunta')])
            self.assertEqual(c.execute('SELECT version FROM generation_schema').fetchone(), (1,))
            self.assertEqual(c.execute('PRAGMA integrity_check').fetchone(), ('ok',))
            self.assertEqual(c.execute('PRAGMA foreign_key_check').fetchall(), [])
