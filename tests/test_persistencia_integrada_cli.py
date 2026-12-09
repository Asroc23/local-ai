"""Ejercita la CLI real con SQLite temporal y modelo simulado, sin red."""
import asyncio
from contextlib import redirect_stdout
import io
import os
import sqlite3
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import main as cli
from backend.command_service import CommandService
from backend.conversation import ConversationService
from backend.database import Database
from backend.database_lock import adquirir
from backend.generation_store import GenerationStore, GenerationSchemaError
from backend.memory import Memory
from backend.memory_service import MemoryService
from backend.summary_service import SummaryService
from gui.main_window import ChatWorker
from test_instrumentacion_rendimiento import controlador_simulado


class Modelo:
    model = 'simulado'
    base_url = 'sin-red'
    last_usage = None
    def __init__(self, planes):
        self.planes = iter(planes)
        self.contextos = []
        self.resumenes = []
    async def chat_stream(self, mensajes):
        self.contextos.append([m.copy() for m in mensajes])
        fragmentos, error = next(self.planes)
        for fragmento in fragmentos:
            yield fragmento
        if error:
            raise error
    async def chat(self, mensajes, **kwargs):
        self.resumenes.append(mensajes)
        return 'resumen sintético'


class PruebasPersistenciaIntegrada(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Database(os.path.join(self.tmp.name, 'temporal.sqlite'))
        GenerationStore(self.db).migrar()
        self.guardados_memoria = []

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def construir(self, planes):
        modelo = Modelo(planes)
        conversacion = ConversationService(self.db)
        memoria = Memory(self.db, cli.SYSTEM_MESSAGE, modelo)
        servicio_memoria = MemoryService(memoria)
        comandos = CommandService(conversacion, servicio_memoria, cli.SYSTEM_MESSAGE)
        async def analizar(prompt):
            self.guardados_memoria.append(prompt)
            return {'guardar': False}
        app = SimpleNamespace(client=modelo, conversation=conversacion, llm_service=modelo,
            memory=memoria, memory_service=servicio_memoria, summary_service=SummaryService(memoria),
            command_service=comandos, memory_extractor=SimpleNamespace(analizar=analizar))
        return app, modelo

    def ejecutar_cli(self, app, entradas):
        with patch.object(cli, 'LocalAI', return_value=app), \
             patch('backend.database_lock.registrar_instancia', return_value=object()), \
             patch('builtins.input', side_effect=entradas), redirect_stdout(io.StringIO()) as salida:
            asyncio.run(cli.main())
        return salida.getvalue()

    def test_completa_y_error_parcial_continuan_con_contexto_exacto(self):
        app, modelo = self.construir([(['uno\n', 'dos'], RuntimeError('desconexión')), (['listo'], None)])
        self.ejecutar_cli(app, ['primero', 'segundo', '/salir'])
        self.assertEqual(modelo.contextos[1][1:], [
            {'role': 'user', 'content': 'primero'}, {'role': 'assistant', 'content': 'uno\ndos'},
            {'role': 'user', 'content': 'segundo'}])
        with self.db.connect() as c:
            self.assertEqual(c.execute('SELECT status FROM generations ORDER BY rowid').fetchall(), [('error',), ('completa',)])
            cid = c.execute('SELECT id FROM conversations').fetchone()[0]
        self.assertEqual(self.db.get_messages(cid), [('user', 'primero'), ('assistant', 'uno\ndos'), ('user', 'segundo'), ('assistant', 'listo')])
        self.assertEqual(self.guardados_memoria, ['segundo'])

    def test_cli_envia_roles_consecutivos_sin_perder_fragmentos(self):
        cid = self.db.create_conversation('roles sintéticos')
        historial = [('user', 'u1'), ('user', 'u2'), ('assistant', 'a1'), ('assistant', 'a2')]
        for rol, texto in historial:
            self.db.save_message(cid, rol, texto)
        app, modelo = self.construir([(['ok'], None)])
        self.ejecutar_cli(app, [f'/abrir {cid}', 'nueva', '/salir'])
        self.assertEqual(modelo.contextos[0][1:], [{'role': r, 'content': t} for r, t in historial] +
                         [{'role': 'user', 'content': 'nueva'}])

    def test_gui_envia_roles_consecutivos_sin_perder_fragmentos(self):
        cid = self.db.create_conversation('roles sintéticos')
        historial = [('user', 'u1'), ('user', 'u2'), ('assistant', 'a1'), ('assistant', 'a2')]
        for rol, texto in historial:
            self.db.save_message(cid, rol, texto)
        app, modelo = self.construir([(['ok'], None)])
        c, _ = controlador_simulado('ignorado')
        c.conversation_id, c.conversation = cid, app.conversation
        c.memory_service, c.summary_service = app.memory_service, app.summary_service
        c.memory_extractor, c.llm_service = app.memory_extractor, modelo
        c.messages = app.memory_service.cargar_memoria(cid)
        c.iniciar_generacion('gui-roles', cid)
        async def recibir():
            return [parte async for parte in c.enviar_mensaje('nueva', 'gui-roles', cid)]
        self.assertEqual(asyncio.run(recibir()), ['ok'])
        self.assertEqual(modelo.contextos[0][1:], [{'role': r, 'content': t} for r, t in historial] +
                         [{'role': 'user', 'content': 'nueva'}])

    def test_error_sin_texto_excluye_prompt_y_no_inserta_respuesta(self):
        app, modelo = self.construir([([], RuntimeError('error')), (['ok'], None)])
        self.ejecutar_cli(app, ['fallida', 'nueva', '/salir'])
        self.assertEqual(modelo.contextos[1][1:], [{'role': 'user', 'content': 'nueva'}])
        with self.db.connect() as c:
            self.assertEqual(c.execute("SELECT count(*) FROM messages WHERE role='assistant' AND content=''").fetchone(), (0,))
            self.assertEqual(c.execute('SELECT status FROM generations ORDER BY rowid').fetchall(), [('error',), ('completa',)])
        self.assertEqual(self.guardados_memoria, ['nueva'])

    def test_cancelacion_asyncio_persiste_parcial_y_no_ejecuta_memoria(self):
        app, _ = self.construir([(['parcial'], asyncio.CancelledError())])
        with self.assertRaises(asyncio.CancelledError):
            self.ejecutar_cli(app, ['pregunta'])
        with self.db.connect() as c:
            self.assertEqual(c.execute('SELECT status FROM generations').fetchone(), ('cancelada',))
            self.assertEqual(c.execute("SELECT content FROM messages WHERE role='assistant'").fetchone(), ('parcial',))
        self.assertEqual(self.guardados_memoria, [])

    def test_keyboard_interrupt_persiste_parcial(self):
        app, _ = self.construir([(['parcial'], KeyboardInterrupt())])
        with self.assertRaises(KeyboardInterrupt):
            self.ejecutar_cli(app, ['pregunta'])
        with self.db.connect() as c:
            self.assertEqual(c.execute('SELECT status FROM generations').fetchone(), ('cancelada',))
            self.assertEqual(c.execute("SELECT content FROM messages WHERE role='assistant'").fetchone(), ('parcial',))
        self.assertEqual(self.guardados_memoria, [])

    def test_finalizacion_cli_idempotente(self):
        cid = self.db.create_conversation('idempotencia')
        store = GenerationStore(self.db)
        store.iniciar('unica', cid, 'prompt')
        self.assertIsNone(cli._finalizar_recepcion_cli(store, 'unica', cid, 'error', 'parcial'))
        self.assertIsNone(cli._finalizar_recepcion_cli(store, 'unica', cid, 'cancelada', 'distinto'))
        self.assertEqual(self.db.get_messages(cid), [('user', 'prompt'), ('assistant', 'parcial')])
        self.assertEqual(store.obtener('unica', cid)[4], 'error')

    def test_error_persistencia_conserva_texto_en_contexto_ram(self):
        app, modelo = self.construir([(['no guardado'], None), (['siguiente'], None)])
        original = GenerationStore.finalizar
        def fallo_una_vez(store, *args, **kwargs):
            if not hasattr(fallo_una_vez, 'invocado'):
                fallo_una_vez.invocado = True
                raise sqlite3.OperationalError('fallo simulado')
            return original(store, *args, **kwargs)
        with patch.object(GenerationStore, 'finalizar', fallo_una_vez):
            salida = self.ejecutar_cli(app, ['primero', 'segundo', '/salir'])
        self.assertIn('No se pudo guardar la respuesta', salida)
        self.assertEqual(modelo.contextos[1][-2:], [{'role': 'assistant', 'content': 'no guardado'}, {'role': 'user', 'content': 'segundo'}])
        self.assertEqual(self.guardados_memoria, ['segundo'])

    def test_error_parcial_y_fallo_al_guardar_no_pierde_texto_ram(self):
        app, modelo = self.construir([(['parcial exacto\n'], RuntimeError('red')), (['ok'], None)])
        original = GenerationStore.finalizar
        def fallo(store, *args, **kwargs):
            if args[2] == 'error':
                raise sqlite3.OperationalError('fallo sintético')
            return original(store, *args, **kwargs)
        with patch.object(GenerationStore, 'finalizar', fallo):
            salida = self.ejecutar_cli(app, ['primero', 'segundo', '/salir'])
        self.assertIn('No se pudo guardar la respuesta', salida)
        self.assertEqual(modelo.contextos[1][-2:], [{'role': 'assistant', 'content': 'parcial exacto\n'}, {'role': 'user', 'content': 'segundo'}])
        self.assertEqual(self.guardados_memoria, ['segundo'])

    def test_cli_reabre_resumen_y_cuenta_registros_sin_resumir_cancelados(self):
        cid = self.db.create_conversation('larga')
        self.db.save_summary(cid, 'resumen histórico')
        for indice in range(38):
            self.db.save_message(cid, 'user' if indice % 2 == 0 else 'assistant', f'válido {indice}')
        store = GenerationStore(self.db)
        store.iniciar('omitido', cid, 'NO RESUMIR')
        store.finalizar('omitido', cid, 'cancelada', '')
        app, modelo = self.construir([(['respuesta'], None)])
        self.ejecutar_cli(app, [f'/abrir {cid}', 'nuevo prompt', '/salir'])
        self.assertEqual(modelo.contextos[0][-1], {'role': 'user', 'content': 'nuevo prompt'})
        self.assertFalse(any('NO RESUMIR' in mensaje['content'] for mensaje in modelo.contextos[0]))
        self.assertEqual(len(modelo.resumenes), 1)
        self.assertNotIn('NO RESUMIR', modelo.resumenes[0][1]['content'])
        self.assertIn('resumen histórico', modelo.resumenes[0][1]['content'])
        self.assertEqual(self.db.get_summary_message_count(cid), 41)

    def test_continuidad_cli_a_gui_con_parcial(self):
        app, _ = self.construir([(['parcial'], RuntimeError('red'))])
        self.ejecutar_cli(app, ['pregunta', '/salir'])
        with self.db.connect() as con:
            cid = con.execute('SELECT id FROM conversations').fetchone()[0]
        c, _ = controlador_simulado('respuesta gui')
        c.conversation_id = cid
        c.conversation = app.conversation
        c.memory_service = app.memory_service
        c.messages = app.memory.cargar_memoria(cid)
        recibidos = []
        async def emitir(mensajes):
            recibidos.extend(mensajes)
            yield 'respuesta gui'
        c.llm_service.chat_stream = emitir
        c.iniciar_generacion('gui', cid)
        w = ChatWorker(c, 'continuar', 'gui', cid)
        w.run()
        self.assertEqual(w.resultado.estado, 'completa')
        self.assertEqual(recibidos[1:], [{'role': 'user', 'content': 'pregunta'}, {'role': 'assistant', 'content': 'parcial'}, {'role': 'user', 'content': 'continuar'}])

    def test_continuidad_gui_a_cli_con_cancelacion_parcial(self):
        cid = self.db.create_conversation('anterior')
        store = GenerationStore(self.db)
        store.iniciar('gui', cid, 'pregunta gui')
        store.finalizar('gui', cid, 'cancelada', 'parcial gui')
        app, modelo = self.construir([(['respuesta cli'], None)])
        self.ejecutar_cli(app, [f'/abrir {cid}', 'pregunta cli', '/salir'])
        self.assertEqual(modelo.contextos[0][1:], [
            {'role': 'user', 'content': 'pregunta gui'},
            {'role': 'assistant', 'content': 'parcial gui'},
            {'role': 'user', 'content': 'pregunta cli'}])

    def test_error_cli_sin_respuesta_no_alcanza_gui(self):
        app, _ = self.construir([([], RuntimeError('interrupción'))])
        self.ejecutar_cli(app, ['omitido', '/salir'])
        with self.db.connect() as con:
            cid = con.execute('SELECT id FROM conversations').fetchone()[0]
        c, _ = controlador_simulado('respuesta')
        c.conversation_id, c.conversation, c.memory_service = cid, app.conversation, app.memory_service
        c.messages = app.memory.cargar_memoria(cid)
        recibidos = []
        async def emitir(mensajes):
            recibidos.extend(mensajes)
            yield 'respuesta'
        c.llm_service.chat_stream = emitir
        c.iniciar_generacion('gui-error', cid)
        w = ChatWorker(c, 'nuevo', 'gui-error', cid)
        w.run()
        self.assertEqual(recibidos[1:], [{'role': 'user', 'content': 'nuevo'}])

    def test_documento_gui_conserva_prompt_guardado_y_contexto_simulado(self):
        cid = self.db.create_conversation('documento')
        app, _ = self.construir([])
        c, _ = controlador_simulado('respuesta')
        c.conversation_id, c.conversation, c.memory_service = cid, app.conversation, app.memory_service
        c.document_service = SimpleNamespace(tiene_documento=lambda: True,
                                              preparar_contexto=lambda limite: 'DOCUMENTO SINTÉTICO')
        recibidos = []
        async def emitir(mensajes):
            recibidos.extend(mensajes)
            yield 'respuesta'
        c.llm_service.chat_stream = emitir
        c.iniciar_generacion('gui-doc', cid)
        w = ChatWorker(c, 'pregunta', 'gui-doc', cid)
        w.run()
        self.assertIn('DOCUMENTO SINTÉTICO', recibidos[-1]['content'])
        self.assertEqual(self.db.get_messages(cid), [('user', 'pregunta'), ('assistant', 'respuesta')])

    def test_excepcion_inicio_libera_bloqueo_y_cierre_repetido(self):
        ruta = os.path.join(self.tmp.name, 'incompatible.sqlite')
        db = Database(ruta)
        with db.connect() as con:
            con.execute('CREATE TABLE generations(incompatible TEXT)')
        db.close()
        db.close()
        with self.assertRaises(GenerationSchemaError):
            Database(ruta)
        with sqlite3.connect(ruta) as con:
            con.execute('DROP TABLE generations')
        db2 = Database(ruta)
        db2.close()

    def test_bloqueo_se_mantiene_durante_worker_activo(self):
        import subprocess
        import sys
        from pathlib import Path
        cid = self.db.create_conversation('activa')
        app, _ = self.construir([])
        c, _ = controlador_simulado('no usado')
        c.conversation_id, c.conversation, c.memory_service = cid, app.conversation, app.memory_service
        listo = threading.Event()
        async def esperar(_):
            yield 'parcial'
            listo.set()
            await asyncio.Event().wait()
        c.llm_service.chat_stream = esperar
        c.iniciar_generacion('activa', cid)
        w = ChatWorker(c, 'pregunta', 'activa', cid)
        w.start()
        try:
            self.assertTrue(listo.wait(5))
            root = str(Path(__file__).resolve().parents[1])
            env = dict(os.environ, PYTHONPATH=root, PYTHONDONTWRITEBYTECODE='1')
            prueba = subprocess.run([sys.executable, '-B', '-c',
                'from backend.database import Database; import sys; Database(sys.argv[1])', self.db.db_path],
                cwd=self.tmp.name, env=env, capture_output=True, text=True, timeout=10)
            self.assertNotEqual(prueba.returncode, 0)
            self.assertIn('ya está utilizando esta base', prueba.stderr)
        finally:
            w.solicitar_cancelacion('activa', cid)
            self.assertTrue(w.wait(5000))

    def test_base_sin_migrar_mantiene_ruta_historica(self):
        antigua = Database(os.path.join(self.tmp.name, 'antigua.sqlite'))
        original = self.db
        try:
            self.db = antigua
            app, _ = self.construir([(['respuesta'], None)])
            self.ejecutar_cli(app, ['pregunta', '/salir'])
            self.assertFalse(GenerationStore(antigua).disponible())
            with antigua.connect() as c:
                self.assertEqual(c.execute('SELECT role,content FROM messages ORDER BY id').fetchall(),
                                 [('user', 'pregunta'), ('assistant', 'respuesta')])
        finally:
            self.db = original
            antigua.close()

    def test_ensayo_respaldo_migracion_continuidad_recuperacion_y_restauracion(self):
        origen = os.path.join(self.tmp.name, 'historica.sqlite')
        respaldo = os.path.join(self.tmp.name, 'respaldo.sqlite')
        trabajo = os.path.join(self.tmp.name, 'trabajo.sqlite')
        with sqlite3.connect(origen) as c:
            c.executescript("""
                CREATE TABLE conversations(id INTEGER PRIMARY KEY, title TEXT NOT NULL, summary TEXT DEFAULT '', summary_message_count INTEGER DEFAULT 0, created_at TIMESTAMP);
                CREATE TABLE messages(id INTEGER PRIMARY KEY, conversation_id INTEGER NOT NULL REFERENCES conversations(id), role TEXT NOT NULL, content TEXT NOT NULL, created_at TIMESTAMP);
                CREATE TABLE memory(id INTEGER PRIMARY KEY, category TEXT, key TEXT, value TEXT, importance INTEGER, created_at TIMESTAMP, updated_at TIMESTAMP);
                CREATE TABLE conversation_files(id INTEGER PRIMARY KEY, conversation_id INTEGER NOT NULL REFERENCES conversations(id), original_name TEXT, stored_path TEXT, char_count INTEGER, created_at TIMESTAMP, after_message_id INTEGER);
                INSERT INTO conversations VALUES(1,'histórica','resumen',2,'2020-01-01');
                INSERT INTO messages VALUES(1,1,'user','hola','2020-01-02');
                INSERT INTO messages VALUES(2,1,'assistant','buenas','2020-01-03');
                INSERT INTO memory VALUES(1,'tema','clave','valor',3,'2020-01-04','2020-01-05');
                INSERT INTO conversation_files VALUES(1,1,'archivo.pdf','ruta',9,'2020-01-06',2);
            """)
        bytes_antes = Path(origen).read_bytes()
        lock, _ = adquirir(origen)
        try:
            with sqlite3.connect(Path(origen).as_uri() + '?mode=ro', uri=True) as src, sqlite3.connect(respaldo) as dst:
                src.backup(dst)
            self.assertEqual(Path(origen).read_bytes(), bytes_antes)
            with sqlite3.connect(respaldo) as src, sqlite3.connect(trabajo) as dst:
                self.assertEqual(src.execute('PRAGMA integrity_check').fetchone(), ('ok',))
                self.assertEqual(src.execute('PRAGMA foreign_key_check').fetchall(), [])
                src.backup(dst)
            original = self.db
            self.db = Database(trabajo)
            try:
                self.db.migrar_frontera_resumen()
                store = GenerationStore(self.db)
                store.migrar()
                self.assertTrue(store.disponible())
                with sqlite3.connect(respaldo) as antes, self.db.connect() as despues:
                    for tabla in ('conversations', 'messages', 'memory', 'conversation_files'):
                        columnas = [fila[1] for fila in antes.execute('PRAGMA table_info(' + tabla + ')')]
                        seleccion = ','.join('"' + nombre.replace('"', '""') + '"' for nombre in columnas)
                        self.assertEqual(antes.execute('SELECT ' + seleccion + ' FROM ' + tabla).fetchall(),
                                         despues.execute('SELECT ' + seleccion + ' FROM ' + tabla).fetchall())
                    self.assertEqual(despues.execute('SELECT summary_last_message_id FROM conversations').fetchall(), [(None,)])
                app, _ = self.construir([(['respuesta cli'], None)])
                self.ejecutar_cli(app, ['/abrir 1', 'cli', '/salir'])
                c, _ = controlador_simulado('respuesta gui')
                c.conversation_id = 1
                c.conversation = app.conversation
                c.memory_service = app.memory_service
                c.messages = app.memory.cargar_memoria(1)
                c.iniciar_generacion('gui', 1)
                worker = ChatWorker(c, 'gui', 'gui', 1)
                worker.run()
                self.assertEqual(worker.resultado.estado, 'completa')
                store.iniciar('parcial', 1, 'cancelación')
                store.finalizar('parcial', 1, 'cancelada', 'parcial exacto\n')
                store.iniciar('abandonada', 1, 'sin respuesta')
                self.db.close()
                self.db = Database(trabajo)
                store = GenerationStore(self.db)
                self.assertEqual(store.obtener('abandonada', 1)[4], 'interrumpida')
                self.assertIn(('assistant', 'parcial exacto\n'), self.db.get_context_messages(1))
                self.assertNotIn(('user', 'sin respuesta'), self.db.get_context_messages(1))
                with self.db.connect() as c:
                    self.assertEqual(c.execute('PRAGMA integrity_check').fetchone(), ('ok',))
                    self.assertEqual(c.execute('PRAGMA foreign_key_check').fetchall(), [])
            finally:
                self.db.close()
                self.db = original
            lock_restauracion, _ = adquirir(trabajo)
            try:
                with sqlite3.connect(respaldo) as src, sqlite3.connect(trabajo) as dst:
                    src.backup(dst)
                    self.assertEqual(dst.execute('PRAGMA integrity_check').fetchone(), ('ok',))
                    self.assertEqual(dst.execute('PRAGMA foreign_key_check').fetchall(), [])
                    for tabla in ('conversations', 'messages', 'memory', 'conversation_files'):
                        self.assertEqual(dst.execute('SELECT * FROM ' + tabla).fetchall(), src.execute('SELECT * FROM ' + tabla).fetchall())
                    self.assertIsNone(dst.execute("SELECT name FROM sqlite_schema WHERE name='generations'").fetchone())
            finally:
                del lock_restauracion
        finally:
            del lock
