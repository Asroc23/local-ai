import os
import sqlite3
import tempfile
import unittest
import asyncio
import threading
from unittest.mock import patch

from backend.database import Database
from backend.generation_store import GenerationStore
from backend.memory import Memory
from backend.conversation import ConversationService
from gui.main_window import ChatWorker
from test_instrumentacion_rendimiento import controlador_simulado


class PersistenciaGeneraciones(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, 'temporal.sqlite')
        self.db = Database(self.path)
        self.store = GenerationStore(self.db)
        self.cid = self.db.create_conversation('Ejemplo')

    def tearDown(self):
        self.tmp.cleanup()

    def test_migracion_explicita_idempotente_y_conservacion(self):
        self.db.save_message(self.cid, 'user', 'histórico')
        self.assertFalse(self.store.disponible())
        antes = self.db.get_messages(self.cid)
        self.store.migrar()
        self.store.migrar()
        self.assertEqual(antes, self.db.get_messages(self.cid))
        with self.db.connect() as c:
            self.assertEqual(c.execute('PRAGMA foreign_keys').fetchone(), (1,))
            self.assertEqual(c.execute('PRAGMA integrity_check').fetchone(), ('ok',))
            self.assertEqual(c.execute('PRAGMA foreign_key_check').fetchall(), [])

    def test_migracion_rollback_si_falla(self):
        from backend.generation_store import MIGRATION_SQL
        with patch('backend.generation_store.MIGRATION_SQL', MIGRATION_SQL + ('INVALID SQL',)):
            with self.assertRaises(sqlite3.Error):
                self.store.migrar()
        self.assertFalse(self.store.disponible())

    def test_estados_y_contexto(self):
        self.store.migrar()
        self.db.save_message(self.cid, 'user', 'histórico')
        for gid, estado, texto in [('a', 'completa', 'total'), ('b', 'cancelada', 'parcial\n'), ('c', 'cancelada', ''), ('d', 'error', 'interrumpido'), ('e', 'error', '')]:
            self.store.iniciar(gid, self.cid, 'pregunta ' + gid)
            self.store.finalizar(gid, self.cid, estado, texto)
        visible = self.db.get_messages(self.cid)
        contexto = self.db.get_context_messages(self.cid)
        self.assertIn(('user', 'pregunta c'), visible)
        self.assertNotIn(('user', 'pregunta c'), contexto)
        self.assertNotIn(('user', 'pregunta e'), contexto)
        self.assertIn(('assistant', 'parcial\n'), contexto)
        self.assertIn(('assistant', 'interrumpido'), contexto)
        self.assertNotIn(('assistant', ''), visible)
        self.assertIn(('user', 'histórico'), contexto)

    def test_finalizacion_idempotente_y_conversacion(self):
        self.store.migrar()
        self.store.iniciar('x', self.cid, 'p')
        primera = self.store.finalizar('x', self.cid, 'completa', 'r')
        self.assertEqual(primera, self.store.finalizar('x', self.cid, 'cancelada', 'otro'))
        self.assertEqual(self.db.get_messages(self.cid), [('user', 'p'), ('assistant', 'r')])
        with self.assertRaises(ValueError):
            self.store.finalizar('x', self.cid + 1, 'error', '')
        self.assertEqual(self.store.obtener('x', self.cid)[4], 'completa')

    def test_asociacion_incorrecta_y_atomica(self):
        self.store.migrar()
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.iniciar('x', self.cid + 99, 'p')
        self.assertEqual(self.db.get_messages(self.cid), [])
        otro = self.db.create_conversation('otro')
        self.store.iniciar('x', self.cid, 'p')
        with self.db.connect() as c:
            msg = c.execute("INSERT INTO messages(conversation_id,role,content) VALUES (?, 'assistant', 'r')", (otro,)).lastrowid
            with self.assertRaises(sqlite3.IntegrityError):
                c.execute("UPDATE generations SET response_message_id=? WHERE generation_id='x'", (msg,))

    def test_fallo_actualizacion_revierte_respuesta(self):
        self.store.migrar()
        self.store.iniciar('x', self.cid, 'p')
        with self.db.connect() as c:
            c.execute("CREATE TRIGGER fallo BEFORE UPDATE ON generations BEGIN SELECT RAISE(ABORT, 'fallo'); END")
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.finalizar('x', self.cid, 'error', 'parcial')
        self.assertEqual(self.db.get_messages(self.cid), [('user', 'p')])
        self.assertEqual(self.store.obtener('x', self.cid)[4], 'generando')

    def test_reabrir_y_eliminar(self):
        self.store.migrar()
        self.store.iniciar('x', self.cid, 'p')
        self.assertEqual(len(GenerationStore(Database(self.path)).pendientes()), 1)
        self.assertEqual(self.db.get_context_messages(self.cid), [])
        self.assertEqual(self.store.obtener('x', self.cid)[4], 'generando')
        self.db.delete_conversation(self.cid)
        self.assertEqual(self.store.pendientes(), [])
        with self.db.connect() as c:
            self.assertEqual(c.execute('PRAGMA foreign_key_check').fetchall(), [])

    def test_finalizaciones_concurrentes_no_duplican(self):
        self.store.migrar()
        self.store.iniciar('x', self.cid, 'p')
        barrera = threading.Barrier(3)
        resultados = []
        def finalizar(estado):
            barrera.wait()
            resultados.append(self.store.finalizar('x', self.cid, estado, estado))
        hilos = [threading.Thread(target=finalizar, args=(estado,)) for estado in ('completa', 'cancelada')]
        for hilo in hilos:
            hilo.start()
        barrera.wait()
        for hilo in hilos:
            hilo.join(5)
            self.assertFalse(hilo.is_alive())
        self.assertEqual(len(resultados), 2)
        self.assertEqual(resultados[0], resultados[1])
        self.assertEqual(len(self.db.get_messages(self.cid)), 2)

    def test_fallo_insercion_respuesta_no_cierra_generacion(self):
        self.store.migrar()
        self.store.iniciar('x', self.cid, 'p')
        with self.db.connect() as c:
            c.execute("CREATE TRIGGER fallo_insert BEFORE INSERT ON messages WHEN NEW.role='assistant' BEGIN SELECT RAISE(ABORT, 'fallo'); END")
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.finalizar('x', self.cid, 'error', 'r')
        self.assertEqual(self.store.obtener('x', self.cid)[4], 'generando')
        self.assertEqual(self.db.get_messages(self.cid), [('user', 'p')])

    def test_memoria_y_resumen_se_conservan(self):
        self.db.save_memory('cat', 'clave', 'valor')
        self.db.save_summary(self.cid, 'resumen')
        self.db.save_summary_message_count(self.cid, 12)
        antes = self.db.get_memories()
        self.store.migrar()
        self.assertEqual(self.db.get_memories(), antes)
        self.assertEqual(self.db.get_summary(self.cid), 'resumen')
        self.assertEqual(self.db.get_summary_message_count(self.cid), 12)

    def test_ultimo_prompt_no_se_pierde(self):
        m = Memory(self.db, {'role': 'system', 'content': 's'}, None)
        msgs = [{'role': 'system', 'content': 's'}, {'role': 'user', 'content': 'anterior'}, {'role': 'user', 'content': 'nuevo'}]
        self.assertEqual(m.limitar_memoria(msgs)[-1]['content'], 'nuevo')

    def test_worker_cancelacion_previa_conserva_prompt_sin_respuesta(self):
        self.store.migrar()
        c, _ = controlador_simulado('sin usar')
        c.conversation_id = self.cid
        c.conversation = ConversationService(self.db)
        c.iniciar_generacion('x', self.cid)
        w = ChatWorker(c, 'prompt', 'x', self.cid)
        self.assertTrue(w.solicitar_cancelacion('x', self.cid))
        w.start()
        self.assertTrue(w.wait(5000))
        self.assertEqual(w.resultado.estado, 'cancelada')
        self.assertEqual(self.db.get_messages(self.cid), [('user', 'prompt')])
        self.assertEqual(self.db.get_context_messages(self.cid), [])
        self.assertEqual(self.store.obtener('x', self.cid)[4], 'cancelada')

    def test_worker_cancelacion_durante_recepcion_y_siguiente_generacion(self):
        self.store.migrar()
        c, _ = controlador_simulado('sin usar')
        c.conversation_id = self.cid
        c.conversation = ConversationService(self.db)
        recibido = threading.Event()
        async def transmitir(_):
            yield 'parcial\n'
            recibido.set()
            await asyncio.Event().wait()
        c.llm_service.chat_stream = transmitir
        c.iniciar_generacion('x', self.cid)
        w = ChatWorker(c, 'prompt', 'x', self.cid)
        w.start()
        self.assertTrue(recibido.wait(5))
        self.assertTrue(w.solicitar_cancelacion('x', self.cid))
        self.assertTrue(w.wait(5000))
        self.assertEqual(w.resultado.estado, 'cancelada')
        self.assertEqual(self.db.get_context_messages(self.cid), [('user', 'prompt'), ('assistant', 'parcial\n')])
        self.assertEqual(c.messages[-1]['content'], 'parcial\n')
        c.finalizar_generacion('x', self.cid)
        c.iniciar_generacion('y', self.cid)
        self.assertEqual(self.store.obtener('x', self.cid)[4], 'cancelada')

    def test_worker_error_con_parcial_y_sin_memoria(self):
        self.store.migrar()
        c, _ = controlador_simulado('datos', fallo=True)
        c.conversation_id = self.cid
        c.conversation = ConversationService(self.db)
        memoria = threading.Event()
        async def extraer(_):
            memoria.set()
            return {}
        c.memory_extractor.analizar = extraer
        c.iniciar_generacion('x', self.cid)
        w = ChatWorker(c, 'prompt', 'x', self.cid)
        w.start()
        self.assertTrue(w.wait(5000))
        self.assertEqual(w.resultado.estado, 'error')
        self.assertEqual(self.store.obtener('x', self.cid)[4], 'error')
        self.assertEqual(self.db.get_context_messages(self.cid), [('user', 'prompt'), ('assistant', 'datos')])
        self.assertFalse(memoria.is_set())
