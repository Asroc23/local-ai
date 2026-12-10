import asyncio
import os
import tempfile
import unittest
from threading import RLock
from types import SimpleNamespace
from unittest.mock import Mock, patch

from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from backend.conversation import ConversationService
from backend.database import Database
from backend.document_service import DocumentService
from backend.generation_control import CONTROL_ACTUAL, ControlRecepcion
from gui.controller import GUIController


def pdf(ruta, texto):
    escritor = PdfWriter()
    pagina = escritor.add_blank_page(width=612, height=792)
    fuente = DictionaryObject({NameObject('/Type'): NameObject('/Font'),
                               NameObject('/Subtype'): NameObject('/Type1'),
                               NameObject('/BaseFont'): NameObject('/Helvetica')})
    pagina[NameObject('/Resources')] = DictionaryObject({NameObject('/Font'): DictionaryObject({NameObject('/F1'): fuente})})
    flujo = DecodedStreamObject()
    flujo.set_data(('BT /F1 10 Tf 10 700 Td ' + ' '.join('(' + texto[i:i + 100] + ') Tj' for i in range(0, len(texto), 100)) + ' ET').encode('ascii'))
    pagina[NameObject('/Contents')] = escritor._add_object(flujo)
    with open(ruta, 'wb') as archivo:
        escritor.write(archivo)


class IntegracionRAG(unittest.IsolatedAsyncioTestCase):
    async def test_pdf_mayor_a_50mb_no_se_copia(self):
        c = GUIController.__new__(GUIController)
        c.conversation_id = 1
        c.conversation_file_service = Mock()
        with patch('os.path.getsize', return_value=50 * 1024 * 1024 + 1):
            with self.assertRaisesRegex(ValueError, '50 MB'):
                c._adjuntar_pdf('grande.pdf')
        c.conversation_file_service.guardar_archivo.assert_not_called()

    async def test_controlador_indice_reutilizacion_y_aislamiento(self):
        with tempfile.TemporaryDirectory() as carpeta:
            db = Database(os.path.join(carpeta, 'temporal.db'))
            self.addCleanup(db.close)
            primero = db.create_conversation('uno')
            segundo = db.create_conversation('dos')
            c = GUIController.__new__(GUIController)
            c._bloqueo_generacion = RLock()
            c._generacion_activa = None
            c.conversation_id = primero
            c.conversation = ConversationService(db)
            c.document_service = DocumentService()
            c.system_message = {'role': 'system', 'content': 'Sistema'}
            c.messages = [c.system_message.copy()]
            c.memory_service = SimpleNamespace(limitar_memoria=lambda mensajes, **kw: mensajes,
                                               obtener_contexto_memoria=lambda *a, **kw: '')
            recibidos = []
            async def chat(mensajes):
                recibidos.append(mensajes)
                yield 'respuesta simulada [F1] [F999]'
            c.llm_service = SimpleNamespace(chat_stream=chat)
            for nombre, texto in [('primero.pdf', 'relleno ' * 2000 + 'CLAVEZORRO tesoro remoto'),
                                  ('segundo.pdf', 'CLAVELUNA otro documento')]:
                ruta = os.path.join(carpeta, nombre)
                pdf(ruta, texto)
                c.document_service.guardar(nombre, texto, ruta)
            async def consultar(ident, pregunta):
                c.iniciar_generacion(ident, c.conversation_id)
                try:
                    async for _ in c._generar_principal(pregunta, ident, c.conversation_id, {}):
                        pass
                finally:
                    c.finalizar_generacion(ident, c.conversation_id)
            await consultar('uno', 'CLAVEZORRO CLAVELUNA')
            contenido = recibidos[-1][-1]['content']
            self.assertIn('tesoro remoto', contenido)
            self.assertIn('otro documento', contenido)
            self.assertIn('primero.pdf, página 1', contenido)
            from backend.document_references import leer_referencias
            referencias = leer_referencias(db, primero)
            self.assertEqual(len(referencias), 1)
            fuentes = next(iter(referencias.values()))
            self.assertTrue(fuentes[0]['citada'])
            self.assertNotIn('F999', [fuente['id'] for fuente in fuentes])
            with db.connect() as con:
                self.assertEqual(con.execute('SELECT count(*) FROM rag_documents').fetchone()[0], 2)
                self.assertGreater(con.execute("SELECT inicio FROM rag_chunks WHERE texto LIKE '%tesoro remoto%'").fetchone()[0], 12000)
            with patch('backend.document_service.extraer_pdf', side_effect=AssertionError('índice no reutilizado')):
                await consultar('dos', 'CLAVEZORRO')
            c.conversation_id = segundo
            c.document_service.limpiar()
            c.messages = [c.system_message.copy()]
            with patch.object(c.document_service, 'recuperar_contexto', side_effect=AssertionError('procesamiento sin adjuntos')), \
                 patch('gui.controller.validar_citas', side_effect=AssertionError('referencias sin adjuntos')), \
                 patch('backend.document_service.embeddings', side_effect=AssertionError('embeddings sin adjuntos')):
                await consultar('tres', 'CLAVEZORRO')
            self.assertNotIn('tesoro remoto', recibidos[-1][-1]['content'])
            with db.connect() as con:
                self.assertEqual(con.execute('PRAGMA integrity_check').fetchone(), ('ok',))
                self.assertEqual(con.execute('PRAGMA foreign_key_check').fetchall(), [])

            c.conversation_id = primero
            c.messages = [c.system_message.copy()]
            c.document_service.guardar('primero.pdf', '', os.path.join(carpeta, 'primero.pdf'))
            c.local_ai = SimpleNamespace(client=SimpleNamespace(base_url='http://simulado/v1'))
            c.rag_semantico = True
            c.modelo_embeddings = 'text-embedding-nomic-embed-text-v1.5'
            tipos = []
            async def vectores(url, modelo, textos, tipo='documento'):
                tipos.append(tipo)
                return [[1.0] + [0.0] * 767 for _ in textos]
            with patch('backend.document_service.embeddings', side_effect=vectores):
                await consultar('semantica', 'CLAVEZORRO')
            self.assertEqual(tipos, ['documento', 'consulta'])
            self.assertIn('tesoro remoto', recibidos[-1][-1]['content'])
            control = ControlRecepcion('cancelar', primero)
            token = CONTROL_ACTUAL.set(control)
            c.iniciar_generacion('cancelar', primero)
            def interrumpir(db, conversacion, pregunta, cancelar):
                self.assertTrue(control.solicitar('cancelar', primero))
                self.assertTrue(cancelar())
                raise InterruptedError('cancelado')
            try:
                with patch.object(c.document_service, 'recuperar_contexto', side_effect=interrumpir):
                    with self.assertRaises(asyncio.CancelledError):
                        async for _ in c._generar_principal('pregunta', 'cancelar', primero, {}):
                            pass
                self.assertEqual(len(recibidos), 4)
            finally:
                c.finalizar_generacion('cancelar', primero)
                control.cerrar()
                CONTROL_ACTUAL.reset(token)

class SemanticaDocumental(unittest.IsolatedAsyncioTestCase):
    async def test_indices_vectores_reutilizados_y_alternativa_lexica(self):
        with tempfile.TemporaryDirectory() as carpeta:
            db = Database(os.path.join(carpeta, 'temporal.db'))
            try:
                cid = db.create_conversation('documentos')
                ruta = os.path.join(carpeta, 'archivo.pdf')
                pdf(ruta, 'palabraunica contenido verificable')
                servicio = DocumentService()
                servicio.guardar('archivo.pdf', '', ruta)
                llamadas = []
                async def simular(url, modelo, textos, tipo='documento'):
                    llamadas.append(tipo)
                    return [[1.0] + [0.0] * 767 for _ in textos]
                contexto, alternativa = await servicio.recuperar_contexto_semantico(
                    db, cid, 'palabraunica', 'http://simulado/v1', cliente_embeddings=simular)
                self.assertFalse(alternativa)
                self.assertIn('contenido verificable', contexto)
                self.assertEqual(llamadas, ['documento', 'consulta'])
                llamadas.clear()
                await servicio.recuperar_contexto_semantico(db, cid, 'palabraunica', 'http://simulado/v1', cliente_embeddings=simular)
                self.assertEqual(llamadas, ['consulta'])
                async def fallar(*args, **kwargs):
                    raise OSError('servidor simulado no disponible')
                contexto, alternativa = await servicio.recuperar_contexto_semantico(
                    db, cid, 'palabraunica', 'http://simulado/v1', cliente_embeddings=fallar)
                self.assertTrue(alternativa)
                self.assertIn('contenido verificable', contexto)
                with db.connect() as con:
                    self.assertEqual(con.execute('PRAGMA integrity_check').fetchone(), ('ok',))
                    self.assertEqual(con.execute('PRAGMA foreign_key_check').fetchall(), [])
            finally:
                db.close()
