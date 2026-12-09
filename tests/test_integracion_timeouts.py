"""Integración de categorías con SQLite temporal, CLI y widgets Qt simulados."""
import asyncio
import os
import unittest
from unittest.mock import patch

from backend.lmstudio_errors import LMStudioTimeout, MENSAJES_TIMEOUT
from backend.generation_store import GenerationStore
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QListWidgetItem
from gui.chat_bubble import ChatBubble
from gui import performance
import test_persistencia_integrada_cli as cli_fixture
import test_ui_stop as gui_fixture


class IntegracionTimeoutCLI(unittest.TestCase):
    def setUp(self):
        self.f = cli_fixture.PruebasPersistenciaIntegrada('test_finalizacion_cli_idempotente')
        self.f.setUp()

    def tearDown(self):
        with self.f.db.connect() as c:
            self.assertEqual(c.execute('PRAGMA integrity_check').fetchone(), ('ok',))
            self.assertEqual(c.execute('PRAGMA foreign_key_check').fetchall(), [])
        self.f.tearDown()

    def test_categorias_parcial_y_contexto(self):
        for i, categoria in enumerate(MENSAJES_TIMEOUT):
            with self.subTest(categoria=categoria):
                parcial = '  código á\n' if i % 2 else ''
                error = LMStudioTimeout(categoria, 'contenido', 1, 1)
                app, modelo = self.f.construir([([parcial] if parcial else [], error), (['ok'], None)])
                salida = self.f.ejecutar_cli(app, ['pregunta', 'continuar', '/salir'])
                self.assertIn(MENSAJES_TIMEOUT[categoria], salida)
                with self.f.db.connect() as c:
                    gid, cid, estado, tipo, respuesta = c.execute(
                        'SELECT generation_id, conversation_id, status, error_type, response_message_id '
                        'FROM generations ORDER BY rowid DESC LIMIT 1 OFFSET 1').fetchone()
                    self.assertEqual((estado, tipo), ('error', categoria))
                    self.assertEqual(respuesta is not None, bool(parcial))
                    self.assertEqual(c.execute("SELECT count(*) FROM messages WHERE role='assistant' AND content=''").fetchone()[0], 0)
                    self.assertEqual(c.execute('SELECT version FROM generation_schema').fetchone()[0], 1)
                self.assertEqual(modelo.contextos[1][-1]['content'], 'continuar')
                if parcial:
                    self.assertEqual(modelo.contextos[1][-2]['content'], parcial)
                    self.assertIn('parcial se conservó', salida)
                else:
                    self.assertNotIn('pregunta', [m['content'] for m in modelo.contextos[1]])
                store = GenerationStore(self.f.db)
                store.finalizar(gid, cid, 'cancelada', 'diferente')
                terminal = store.obtener(gid, cid)
                self.assertEqual((terminal[4], terminal[7]), ('error', categoria))
                with self.f.db.connect() as c:
                    self.assertEqual(c.execute('SELECT count(*) FROM messages WHERE id=?', (terminal[3],)).fetchone()[0], int(bool(parcial)))
                    self.assertEqual(c.execute("SELECT count(*) FROM messages WHERE conversation_id=? AND content='diferente'", (cid,)).fetchone()[0], 0)

    def test_cancelacion_con_error_de_cierre_permanece_cancelada(self):
        error = RuntimeError('cierre simulado')
        error._local_ai_cancelacion_durante_cierre = True
        app, _ = self.f.construir([(['parcial\n'], error)])
        with self.assertRaises(asyncio.CancelledError):
            self.f.ejecutar_cli(app, ['pregunta'])
        with self.f.db.connect() as c:
            self.assertEqual(c.execute('SELECT status,error_type FROM generations').fetchone(), ('cancelada', None))
            self.assertEqual(c.execute("SELECT content FROM messages WHERE role='assistant'").fetchone(), ('parcial\n',))
        self.assertEqual(self.f.guardados_memoria, [])

    def test_timeout_secundario_no_cambia_generacion_completa(self):
        app, _ = self.f.construir([(['completa'], None)])
        async def memoria(_):
            error = LMStudioTimeout('timeout_total', 'memoria', 1, 1)
            error.fallo_limpieza = 'RuntimeError'
            raise error
        app.memory_extractor.analizar = memoria
        salida = self.f.ejecutar_cli(app, ['pregunta', '/salir'])
        self.assertIn('procesamiento de memoria', salida)
        self.assertIn('guardó correctamente', salida)
        with self.f.db.connect() as c:
            self.assertEqual(c.execute('SELECT status,error_type FROM generations').fetchone(), ('completa', None))

    def test_timeout_con_fallo_de_cierre_se_comunica_por_separado(self):
        error = LMStudioTimeout('timeout_idle', 'contenido', 1, 1)
        error.fallo_limpieza = 'RuntimeError'
        app, _ = self.f.construir([(['parcial'], error)])
        salida = self.f.ejecutar_cli(app, ['pregunta', '/salir'])
        self.assertIn(MENSAJES_TIMEOUT['timeout_idle'], salida)
        self.assertEqual(salida.count('Incidencia durante el cierre'), 1)
        with self.f.db.connect() as c:
            self.assertEqual(c.execute('SELECT status,error_type FROM generations').fetchone(), ('error', 'timeout_idle'))
            self.assertEqual(c.execute("SELECT content FROM messages WHERE role='assistant'").fetchone(), ('parcial',))


class IntegracionTimeoutGUI(unittest.TestCase):
    def setUp(self):
        self.f = gui_fixture.StopTests('test_cancelacion_sin_texto_no_crea_asistente')
        self.f.setUp()

    def tearDown(self):
        with self.f.db.connect() as c:
            self.assertEqual(c.execute('PRAGMA integrity_check').fetchone(), ('ok',))
            self.assertEqual(c.execute('PRAGMA foreign_key_check').fetchall(), [])
        self.f.tearDown()

    def test_parcial_categoria_y_reapertura(self):
        parcial = 'Texto\n\n```python\nprint("á")\n'
        async def flujo(_):
            yield parcial
            raise LMStudioTimeout('timeout_idle', 'contenido', 1, 1)
        trabajador = self.f.iniciar(flujo)
        gui_fixture.esperar(lambda: self.f.w._generacion_activa is None)
        self.assertEqual(trabajador.resultado.categoria_error, 'timeout_idle')
        self.assertEqual(trabajador.resultado.texto, parcial)
        self.assertTrue(trabajador.resultado.persistida)
        self.assertEqual(self.f.w.burbuja_ia.indicador_estado.text(), MENSAJES_TIMEOUT['timeout_idle'])
        self.assertIn('conserv', self.f.w.burbuja_ia.aviso_generacion.text().lower())
        self.assertEqual(self.f.db.get_context_messages(self.f.cid), [('user', 'pregunta'), ('assistant', parcial)])
        self.f.c.abrir_conversacion = lambda identificador: {'conversation_id': identificador}
        item = QListWidgetItem('prueba')
        item.setData(Qt.ItemDataRole.UserRole, self.f.cid)
        self.f.w.seleccionar_conversacion(item)
        burbujas = [self.f.w.layout_mensajes.itemAt(i).widget() for i in range(self.f.w.layout_mensajes.count())]
        asistentes = [b for b in burbujas if isinstance(b, ChatBubble) and b.role == 'assistant']
        self.assertEqual(len(asistentes), 1)
        self.assertEqual(asistentes[0].indicador_estado.text(), MENSAJES_TIMEOUT['timeout_idle'])
        self.assertEqual(asistentes[0].content, parcial)

    def test_sin_contenido_indicador_en_prompt_y_sin_memoria(self):
        async def flujo(_):
            raise LMStudioTimeout('timeout_first_content', 'contenido', 1, 1)
            yield ''
        memoria = []
        async def extraer(_):
            memoria.append(True)
            return {'guardar': False}
        self.f.c.memory_extractor.analizar = extraer
        trabajador = self.f.iniciar(flujo)
        gui_fixture.esperar(lambda: self.f.w._generacion_activa is None)
        self.assertEqual(trabajador.resultado.estado, 'error')
        self.assertEqual(self.f.w.burbuja_usuario_actual.indicador_estado.text(), MENSAJES_TIMEOUT['timeout_first_content'])
        self.assertEqual(self.f.db.get_messages(self.f.cid), [('user', 'pregunta')])
        self.assertEqual(self.f.db.get_context_messages(self.f.cid), [])
        self.assertFalse(memoria)

    def test_instrumentacion_identifica_timeout_sin_incluir_contenido(self):
        async def flujo(_):
            yield 'CONTENIDO_SINTETICO_PRIVADO'
            raise LMStudioTimeout('timeout_idle', 'contenido', 1, 1)
        with patch.dict(os.environ, {'LOCAL_AI_PERF': '1'}), patch.object(performance._LOG, 'warning') as log:
            self.f.iniciar(flujo)
            gui_fixture.esperar(lambda: self.f.w._generacion_activa is None)
            gui_fixture.esperar(lambda: log.called)
            texto = str(log.call_args)
        self.assertIn('timeout_categoria=timeout_idle', texto)
        self.assertIn('timeout_etapa=contenido', texto)
        self.assertIn('estado_principal=error', texto)
        self.assertNotIn('CONTENIDO_SINTETICO_PRIVADO', texto)

    def test_timeout_memoria_preserva_respuesta_completa(self):
        async def flujo(_):
            yield 'respuesta completa'
        async def memoria(_):
            error = LMStudioTimeout('timeout_total', 'memoria', 1, 1)
            error.fallo_limpieza = 'RuntimeError'
            raise error
        self.f.c.memory_extractor.analizar = memoria
        trabajador = self.f.iniciar(flujo)
        gui_fixture.esperar(lambda: self.f.w._generacion_activa is None)
        self.assertEqual(trabajador.resultado.estado, 'completa')
        self.assertEqual(trabajador.resultado.etapa_procesamiento, 'memoria')
        self.assertTrue(trabajador.resultado.persistida)
        self.assertIn('memoria', self.f.w.burbuja_ia.aviso_generacion.text())
        self.assertIn('cierre de la conexión', self.f.w.burbuja_ia.aviso_generacion.text())
        with self.f.db.connect() as c:
            self.assertEqual(c.execute('SELECT status,error_type FROM generations').fetchone(), ('completa', None))
            self.assertEqual(c.execute("SELECT count(*) FROM messages WHERE role='assistant'").fetchone(), (1,))

    def test_timeout_resumen_preserva_respuesta_completa(self):
        async def flujo(_):
            yield 'respuesta completa'
        async def memoria(_):
            return {'guardar': False}
        async def resumen(*_):
            raise LMStudioTimeout('timeout_total', 'resumen', 1, 1)
        self.f.c.memory_extractor.analizar = memoria
        self.f.c.memory_service.contar_mensajes_conversacion = lambda _: 20
        self.f.c.summary_service.obtener_ultimo_resumen = lambda _: 0
        self.f.c.summary_service.generar_resumen = resumen
        trabajador = self.f.iniciar(flujo)
        gui_fixture.esperar(lambda: self.f.w._generacion_activa is None)
        self.assertEqual((trabajador.resultado.estado, trabajador.resultado.etapa_procesamiento), ('completa', 'resumen'))
        self.assertIn('resumen', self.f.w.burbuja_ia.aviso_generacion.text())
        with self.f.db.connect() as c:
            self.assertEqual(c.execute('SELECT status,error_type FROM generations').fetchone(), ('completa', None))

    def test_fallo_guardado_no_oculta_timeout_ni_promete_persistencia(self):
        async def flujo(_):
            yield 'parcial'
            with self.f.db.connect() as con:
                con.execute("CREATE TRIGGER fallo_timeout BEFORE UPDATE ON generations BEGIN SELECT RAISE(ABORT, 'fallo'); END")
            raise LMStudioTimeout('timeout_idle', 'contenido', 1, 1)
        trabajador = self.f.iniciar(flujo)
        gui_fixture.esperar(lambda: self.f.w._generacion_activa is None)
        self.assertEqual(trabajador.resultado.texto, 'parcial')
        self.assertFalse(trabajador.resultado.persistida)
        self.assertIsNotNone(trabajador.resultado.error_persistencia)
        self.assertEqual(self.f.w.burbuja_ia.indicador_estado.text(), MENSAJES_TIMEOUT['timeout_idle'])
        aviso = self.f.w.burbuja_ia.aviso_generacion.text()
        self.assertIn('No se pudo guardar', aviso)
        self.assertNotIn('conservó', aviso)

    def test_categorias_desconocidas_no_modifican_contenido(self):
        burbuja = ChatBubble('texto', 'assistant')
        try:
            for categoria, mensaje in MENSAJES_TIMEOUT.items():
                burbuja.establecer_estado_generacion('error', categoria)
                self.assertEqual(burbuja.indicador_estado.text(), mensaje)
            for categoria in ('recepcion', 'desconocida', None):
                burbuja.establecer_estado_generacion('error', categoria)
                self.assertEqual(burbuja.indicador_estado.text(), 'Error de recepción')
            self.assertEqual(burbuja.content, 'texto')
        finally:
            burbuja.deleteLater()
