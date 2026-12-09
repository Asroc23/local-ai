"""Resumen incremental y aplicación condicional sobre SQLite temporal."""
import asyncio
from contextlib import closing, redirect_stdout
import io
import os
import sqlite3
import tempfile
import unittest

from backend.database import Database
from backend.generation_store import GenerationStore
from backend.lmstudio_errors import LMStudioTimeout
from backend.memory import Memory
from backend.memory_service import MemoryService
from backend.summary_work import (TrabajoMemoria, aplicar_memoria, capturar_resumen,
                                  capturar_trabajo_memoria, memoria_vigente_en_transaccion)


class Cliente:
    def __init__(self):
        self.prompts = []
    async def chat(self, mensajes, **_):
        self.prompts.append(mensajes[-1]['content'])
        return f'resumen-{len(self.prompts)}'


class ResumenIncremental(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Database(os.path.join(self.tmp.name, 'temporal.sqlite'))
        self.store = GenerationStore(self.db)
        self.store.migrar()
        self.cid = self.db.create_conversation('sintética')
        self.client = Cliente()
        self.memory = Memory(self.db, {'role': 'system', 'content': 'sistema'}, self.client)

    def tearDown(self):
        try:
            with closing(self.db.connect()) as con:
                self.assertEqual(con.execute('PRAGMA integrity_check').fetchone(), ('ok',))
                self.assertEqual(con.execute('PRAGMA foreign_key_check').fetchall(), [])
                self.assertEqual(con.execute('SELECT version FROM generation_schema').fetchone(), (1,))
        finally:
            self.db.close()
            self.tmp.cleanup()

    def agregar(self, inicio, fin, cid=None):
        for i in range(inicio, fin):
            self.db.save_message(cid or self.cid, 'user' if i % 2 == 0 else 'assistant', f'mensaje-{i:03d}')

    async def resumir(self, cid=None):
        cid = cid or self.cid
        return await self.memory.generar_resumen(cid, self.memory.cargar_memoria(cid))

    async def test_umbrales_primer_resumen(self):
        for cantidad in (19, 20, 21, 22, 40, 42, 62):
            with self.subTest(cantidad=cantidad):
                cid = self.db.create_conversation(str(cantidad))
                self.agregar(0, cantidad, cid)
                antes = len(self.client.prompts)
                await self.resumir(cid)
                self.assertEqual(len(self.client.prompts) - antes, int(cantidad >= 22))
                self.assertEqual(self.db.get_summary_message_count(cid), cantidad if cantidad >= 22 else 0)
                if cantidad >= 22:
                    prompt = self.client.prompts[-1]
                    self.assertIn('mensaje-000', prompt)
                    self.assertIn(f'mensaje-{cantidad-21:03d}', prompt)
                    self.assertNotIn(f'mensaje-{cantidad-20:03d}', prompt)

    async def test_tres_resumenes_sin_repetir_historial(self):
        self.agregar(0, 42)
        await self.resumir()
        self.agregar(42, 62)
        await self.resumir()
        self.agregar(62, 82)
        await self.resumir()
        self.assertEqual(self.db.get_summary_message_count(self.cid), 82)
        segundo, tercero = self.client.prompts[1:]
        self.assertIn('resumen-1', segundo)
        self.assertNotIn('mensaje-000', segundo)
        self.assertIn('mensaje-022', segundo)
        self.assertIn('mensaje-041', segundo)
        self.assertIn('resumen-2', tercero)
        self.assertNotIn('mensaje-022', tercero)
        self.assertIn('mensaje-042', tercero)
        self.assertIn('mensaje-061', tercero)

    async def test_reapertura_con_resumen_atrasado_conserva_pendientes(self):
        self.agregar(0, 42)
        await self.resumir()
        self.agregar(42, 72)
        nueva = Memory(self.db, {'role': 'system', 'content': 'sistema'}, self.client)
        contexto = MemoryService(nueva).cargar_memoria(self.cid)
        contenidos = [m['content'] for m in contexto[1:]]
        self.assertEqual(contenidos, [f'mensaje-{i:03d}' for i in range(22, 72)])
        self.assertIn('resumen-1', contexto[0]['content'])

    async def test_reapertura_no_omite_respuesta_si_frontera_divide_par(self):
        self.agregar(0, 21)
        await self.resumir()
        contexto = MemoryService(self.memory).cargar_memoria(self.cid)
        self.assertIn('mensaje-001', [m['content'] for m in contexto])

    async def test_frontera_dividida_persistida_conserva_rol_y_no_duplica_prompt(self):
        self.agregar(0, 22)
        with closing(self.db.connect()) as con, con:
            primer_id = con.execute('SELECT min(id) FROM messages WHERE conversation_id=?', (self.cid,)).fetchone()[0]
            con.execute('UPDATE conversations SET summary=?, summary_message_count=?, summary_last_message_id=? WHERE id=?',
                        ('histórico', 21, primer_id, self.cid))
        contexto = MemoryService(self.memory).cargar_memoria(self.cid)
        self.assertEqual(contexto[1], {'role': 'assistant', 'content': 'mensaje-001'})
        self.assertNotIn('mensaje-000', [m['content'] for m in contexto[1:]])

    async def test_migracion_aditiva_idempotente_sin_inventar_frontera(self):
        self.db.save_summary(self.cid, 'resumen histórico')
        self.db.create_tables()
        self.db.create_tables()
        with closing(self.db.connect()) as con:
            fila = con.execute('SELECT summary,summary_last_message_id FROM conversations WHERE id=?', (self.cid,)).fetchone()
            self.assertEqual(fila, ('resumen histórico', None))

    async def test_resumen_vacio_no_avanza_frontera(self):
        self.agregar(0, 42)
        class Vacio:
            async def chat(self, mensajes, **kwargs):
                return '  '
        self.memory.client = Vacio()
        with self.assertRaises(ValueError):
            await self.resumir()
        with closing(self.db.connect()) as con:
            self.assertEqual(con.execute('SELECT summary,summary_message_count,summary_last_message_id FROM conversations WHERE id=?',
                                         (self.cid,)).fetchone(), ('', 0, None))

    async def test_roles_consecutivos_conservan_contenido_orden_y_filtro(self):
        for role, content in [('user', 'u1'), ('user', 'u2'), ('assistant', 'a1'), ('assistant', 'a2')]:
            self.db.save_message(self.cid, role, content)
        self.store.iniciar('excluida', self.cid, 'NO ENVIAR')
        self.store.finalizar('excluida', self.cid, 'cancelada', '')
        contexto = MemoryService(self.memory).cargar_memoria(self.cid)
        self.assertEqual(contexto[1:], [{'role': 'user', 'content': 'u1'}, {'role': 'user', 'content': 'u2'},
                                        {'role': 'assistant', 'content': 'a1'}, {'role': 'assistant', 'content': 'a2'}])
        self.assertEqual(self.memory.limitar_memoria(contexto), contexto)

    async def test_memoria_validacion_y_escritura_atomicas(self):
        self.store.iniciar('memoria', self.cid, 'consulta sintética')
        self.store.finalizar('memoria', self.cid, 'completa', 'respuesta')
        trabajo = capturar_trabajo_memoria(self.db, 'memoria', self.cid, 'consulta sintética')
        dato = {'guardar': True, 'category': 'sintética', 'key': 'k', 'value': 'v'}
        self.assertEqual(aplicar_memoria(self.db, trabajo, dato), 'guardada')
        self.assertEqual(aplicar_memoria(self.db, trabajo, dato), 'descartada')
        with closing(self.db.connect()) as con:
            self.assertEqual(con.execute('SELECT count(*) FROM memory').fetchone(), (1,))
        trabajo2 = capturar_trabajo_memoria(self.db, 'memoria', self.cid, 'consulta sintética')
        self.db.delete_conversation(self.cid)
        self.assertEqual(aplicar_memoria(self.db, trabajo2, dict(dato, value='nuevo')), 'descartada')
        with closing(self.db.connect()) as con:
            self.assertEqual(con.execute('SELECT value FROM memory').fetchall(), [('v',)])

    async def test_base_historica_sin_migrar_lectura_y_migracion_explicita(self):
        ruta = os.path.join(self.tmp.name, 'sin-frontera.sqlite')
        with sqlite3.connect(ruta) as con:
            con.execute("CREATE TABLE conversations (id INTEGER PRIMARY KEY, title TEXT, summary TEXT, summary_message_count INTEGER, created_at TEXT)")
            con.execute("INSERT INTO conversations VALUES (1,'histórica','resumen',2,'2020')")
        with self.assertWarns(RuntimeWarning):
            db = Database(ruta)
        try:
            with closing(db.connect()) as con:
                self.assertNotIn('summary_last_message_id', [f[1] for f in con.execute('PRAGMA table_info(conversations)')])
            memoria = Memory(db, {'role': 'system', 'content': 's'}, self.client)
            self.assertIn('resumen', memoria.cargar_memoria(1)[0]['content'])
            db.migrar_frontera_resumen()
            db.migrar_frontera_resumen()
            with closing(db.connect()) as con:
                self.assertEqual(con.execute('SELECT summary,summary_last_message_id FROM conversations').fetchone(), ('resumen', None))
                self.assertEqual(con.execute('PRAGMA integrity_check').fetchone(), ('ok',))
                self.assertEqual(con.execute('PRAGMA foreign_key_check').fetchall(), [])
        finally:
            db.close()

    async def test_contador_historico_con_y_sin_esquema_generaciones(self):
        for migrada in (False, True):
            with self.subTest(migrada=migrada):
                db = Database(os.path.join(self.tmp.name, f'historica-{migrada}.sqlite'))
                try:
                    if migrada:
                        GenerationStore(db).migrar()
                    cid = db.create_conversation('histórica sintética')
                    for i in range(62):
                        db.save_message(cid, 'user' if i % 2 == 0 else 'assistant', f'historico-{i:03d}')
                    db.save_summary(cid, 'resumen anterior')
                    db.save_summary_message_count(cid, 42)
                    cliente = Cliente()
                    memoria = Memory(db, {'role': 'system', 'content': 'sistema'}, cliente)
                    await memoria.generar_resumen(cid, memoria.cargar_memoria(cid))
                    # Sin frontera persistida no se presupone qué cubre el resumen histórico.
                    self.assertIn('historico-021', cliente.prompts[0])
                    self.assertIn('historico-022', cliente.prompts[0])
                    self.assertIn('historico-041', cliente.prompts[0])
                    self.assertNotIn('historico-042', cliente.prompts[0])
                    self.assertEqual(db.get_summary_message_count(cid), 62)
                    with closing(db.connect()) as con:
                        self.assertEqual(con.execute('PRAGMA integrity_check').fetchone(), ('ok',))
                        self.assertEqual(con.execute('PRAGMA foreign_key_check').fetchall(), [])
                        self.assertEqual(GenerationStore._validar(con), migrada)
                finally:
                    db.close()
    async def test_diferencias_persistidos_contexto_parciales_y_reapertura(self):
        self.agregar(0, 26)
        self.store.iniciar('sin', self.cid, 'NO-INCLUIR')
        self.store.finalizar('sin', self.cid, 'cancelada', '')
        self.store.iniciar('con', self.cid, 'PREGUNTA-PARCIAL')
        self.store.finalizar('con', self.cid, 'cancelada', 'PARCIAL-EXACTO')
        self.agregar(26, 48)
        await self.resumir()
        self.assertEqual(self.db.get_summary_message_count(self.cid), 51)
        primero = self.client.prompts[-1]
        self.assertNotIn('NO-INCLUIR', primero)
        self.assertIn('PREGUNTA-PARCIAL', primero)
        self.assertIn('PARCIAL-EXACTO', primero)
        self.agregar(48, 68)
        otra = Memory(self.db, {'role': 'system', 'content': 's'}, self.client)
        await otra.generar_resumen(self.cid, otra.cargar_memoria(self.cid))
        segundo = self.client.prompts[-1]
        self.assertIn('resumen-1', segundo)
        self.assertNotIn('PREGUNTA-PARCIAL', segundo)
        self.assertNotIn('PARCIAL-EXACTO', segundo)
        self.assertNotIn('NO-INCLUIR', segundo)

    async def test_resultado_antiguo_descartado_sin_retroceso(self):
        class Barrera:
            def __init__(self):
                self.started = [asyncio.Event(), asyncio.Event()]
                self.release = [asyncio.Event(), asyncio.Event()]
                self.i = 0
            async def chat(self, *_args, **_kwargs):
                i = self.i; self.i += 1
                self.started[i].set(); await self.release[i].wait()
                return ('antiguo', 'nuevo')[i]
        b = Barrera(); self.memory.client = b
        self.agregar(0, 42)
        viejo = asyncio.create_task(self.resumir()); await b.started[0].wait()
        self.agregar(42, 62)
        nuevo = asyncio.create_task(self.resumir()); await b.started[1].wait()
        with redirect_stdout(io.StringIO()) as salida:
            b.release[1].set(); await nuevo
            b.release[0].set(); await viejo
        self.assertEqual(self.db.get_summary(self.cid), 'nuevo')
        self.assertEqual(self.db.get_summary_message_count(self.cid), 62)
        self.assertEqual(salida.getvalue().count('Resumen de conversación actualizado'), 1)

    async def test_mensajes_anadidos_durante_inferencia_se_conservan(self):
        started, release = asyncio.Event(), asyncio.Event()
        class ClienteBloqueado:
            async def chat(self, *_args, **_kwargs):
                started.set(); await release.wait(); return 'resumen'
        self.memory.client = ClienteBloqueado()
        self.agregar(0, 42)
        tarea = asyncio.create_task(self.resumir()); await started.wait()
        self.agregar(42, 72)
        release.set(); contexto = await tarea
        self.assertEqual(self.db.get_summary_message_count(self.cid), 42)
        self.assertIn({'role': 'user', 'content': 'mensaje-042'}, contexto)
        self.assertIn({'role': 'assistant', 'content': 'mensaje-071'}, contexto)
        self.assertEqual(len(self.db.get_messages(self.cid)), 72)

    async def test_conversacion_eliminada_no_se_recrea(self):
        started, release = asyncio.Event(), asyncio.Event()
        class ClienteBloqueado:
            async def chat(self, *_args, **_kwargs):
                started.set(); await release.wait(); return 'resumen'
        self.memory.client = ClienteBloqueado(); self.agregar(0, 42)
        tarea = asyncio.create_task(self.resumir()); await started.wait()
        self.db.delete_conversation(self.cid)
        release.set()
        with redirect_stdout(io.StringIO()) as salida:
            await tarea
        self.assertNotIn('Resumen de conversación actualizado', salida.getvalue())
        self.assertIsNone(self.db.get_conversation(self.cid))

    async def test_fallo_persistencia_atomica_y_timeout(self):
        self.agregar(0, 42)
        with self.db.connect() as con:
            con.execute("CREATE TRIGGER fallo_resumen BEFORE UPDATE OF summary_message_count ON conversations BEGIN SELECT RAISE(ABORT,'fallo'); END")
        with self.assertRaises(sqlite3.IntegrityError):
            await self.resumir()
        self.assertEqual((self.db.get_summary(self.cid), self.db.get_summary_message_count(self.cid)), ('', 0))
        self.assertEqual(len(self.db.get_messages(self.cid)), 42)
        with self.db.connect() as con:
            con.execute('DROP TRIGGER fallo_resumen')
        class ClienteTimeout:
            async def chat(self, *_args, **_kwargs):
                raise LMStudioTimeout('timeout_total', 'resumen', 1, 1)
        self.memory.client = ClienteTimeout()
        with self.assertRaises(LMStudioTimeout):
            await self.resumir()
        self.assertEqual((self.db.get_summary(self.cid), self.db.get_summary_message_count(self.cid)), ('', 0))
        self.assertEqual(len(self.db.get_messages(self.cid)), 42)

    async def test_operacion_repetida_y_compatibilidad_historica(self):
        self.db.save_summary(self.cid, 'resumen histórico')
        self.agregar(0, 42)
        captura = capturar_resumen(self.db, self.cid)
        self.assertTrue(captura.compatibilidad_historica)
        await self.resumir()
        self.assertIn('resumen histórico', self.client.prompts[0])
        self.assertEqual(self.db.get_summary_message_count(self.cid), 42)
        await self.resumir()
        self.assertEqual(len(self.client.prompts), 1)

    async def test_validacion_memoria_ligada_a_generacion_en_transaccion(self):
        self.store.iniciar('g', self.cid, 'pregunta')
        self.store.finalizar('g', self.cid, 'completa', 'respuesta')
        trabajo = TrabajoMemoria('g', self.cid, 'pregunta')
        self.assertNotIn('pregunta', repr(trabajo))
        with closing(self.db.connect()) as con:
            with self.assertRaises(ValueError):
                memoria_vigente_en_transaccion(con, trabajo)
            con.execute('BEGIN IMMEDIATE')
            self.assertTrue(memoria_vigente_en_transaccion(con, trabajo))
            self.assertFalse(memoria_vigente_en_transaccion(con, TrabajoMemoria('g', self.cid, 'otro')))
            con.rollback()
        self.db.delete_conversation(self.cid)
        with closing(self.db.connect()) as con:
            con.execute('BEGIN IMMEDIATE')
            self.assertFalse(memoria_vigente_en_transaccion(con, trabajo))
            con.rollback()
