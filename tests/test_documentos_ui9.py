import math
import os
import tempfile
import unittest
from backend.database import Database
from backend.document_chunks import Pagina, DocumentoExtraido, fragmentar, extraer_pdf
from backend.document_vectors import validar_vectores, similitud_coseno, recuperar_lexico
from backend.document_index import crear_indice, guardar_indice, leer_fragmentos


class DocumentosUI9(unittest.TestCase):
    def test_fragmentacion_sin_perdida_y_recuperacion_final(self):
        texto = ('Texto genérico sin relevancia. ' * 900) + ' CLAVEZORRO: secreto conocido al final.'
        fragmentos = fragmentar([Pagina(4, texto)], objetivo=100, solapamiento=15)
        self.assertGreater(len(fragmentos), 100)
        self.assertEqual(fragmentos[0].inicio, 0)
        self.assertEqual(fragmentos[-1].fin, len(texto))
        for anterior, siguiente in zip(fragmentos, fragmentos[1:]):
            self.assertLessEqual(siguiente.inicio, anterior.fin)
            self.assertEqual(siguiente.texto, texto[siguiente.inicio:siguiente.fin])
        candidatos = recuperar_lexico('CLAVEZORRO', fragmentos)
        self.assertTrue(candidatos)
        self.assertIn('secreto conocido al final', candidatos[-1].texto)
        self.assertGreater(candidatos[-1].inicio, 12000)

    def test_vectores_y_dimensiones(self):
        self.assertEqual(validar_vectores({'data':[{'index':1,'embedding':[0.,1.]},{'index':0,'embedding':[1.,0.]}]}, 2), [[1.,0.],[0.,1.]])
        self.assertAlmostEqual(similitud_coseno([1.,0.],[1.,0.]), 1.)
        for data in ({'data':[]}, {'data':[{'index':0,'embedding':[math.nan]}]}, {'data':[{'index':0,'embedding':[1.]},{'index':1,'embedding':[1.,2.]}]}):
            with self.assertRaises(ValueError): validar_vectores(data, 2)

    def test_esquema_explicito_transaccional_y_aislamiento(self):
        with tempfile.TemporaryDirectory() as ruta:
            db=Database(os.path.join(ruta,'test.sqlite'))
            try:
                primero=db.create_conversation('uno'); segundo=db.create_conversation('dos')
                crear_indice(db); crear_indice(db)
                doc=DocumentoExtraido('a.pdf','a'*64,10,(Pagina(1,'dato'),))
                partes=fragmentar(doc.paginas, objetivo=32, solapamiento=0)
                docid, nuevo=guardar_indice(db, primero, doc, partes, 'simulado', 'v1', [[1., 0.]])
                self.assertTrue(nuevo)
                self.assertEqual(guardar_indice(db, primero, doc, partes, 'simulado', 'v1', [[1., 0.]]), (docid,False))
                self.assertEqual(leer_fragmentos(db, segundo, docid), [])
                self.assertEqual(leer_fragmentos(db, primero, docid), partes)
                with db.connect() as con:
                    self.assertEqual(con.execute('PRAGMA integrity_check').fetchone(), ('ok',))
                    self.assertEqual(con.execute('PRAGMA foreign_key_check').fetchall(), [])
                    con.execute('DELETE FROM conversations WHERE id=?', (primero,))
                    self.assertEqual(con.execute('SELECT count(*) FROM rag_chunks').fetchone()[0], 0)
            finally: db.close()

    def test_esquema_incompleto_se_rechaza_sin_alterarlo(self):
        with tempfile.TemporaryDirectory() as ruta:
            db = Database(os.path.join(ruta, 'incompatible.sqlite'))
            try:
                with db.connect() as con:
                    con.execute('CREATE TABLE rag_documents (id INTEGER)')
                with self.assertRaisesRegex(ValueError, 'incompleto'):
                    crear_indice(db)
                with db.connect() as con:
                    self.assertIsNone(con.execute("SELECT name FROM sqlite_master WHERE name='rag_chunks'").fetchone())
            finally:
                db.close()

    def test_pdf_sintetico_paginas_y_ocr(self):
        from pypdf import PdfWriter
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as ruta:
            archivo = os.path.join(ruta, 'documento.pdf')
            escritor = PdfWriter()
            escritor.add_blank_page(width=300, height=300)
            escritor.add_blank_page(width=300, height=300)
            with open(archivo, 'wb') as f:
                escritor.write(f)
            # Páginas sin texto se comunican como posibles documentos escaneados.
            with self.assertRaisesRegex(ValueError, 'OCR'):
                extraer_pdf(archivo)
            # La extracción conserva el número físico, incluso con páginas vacías.
            from pypdf._page import PageObject
            with patch.object(PageObject, 'extract_text', side_effect=['Primera página', 'Final conocido']):
                doc = extraer_pdf(archivo)
            self.assertEqual([p.numero for p in doc.paginas], [1, 2])
            self.assertEqual(doc.paginas[1].texto, 'Final conocido')
            self.assertEqual(len(doc.sha256), 64)

    def test_pdf_protegido_y_limite_tamano(self):
        from pypdf import PdfWriter
        with tempfile.TemporaryDirectory() as ruta:
            archivo = os.path.join(ruta, 'protegido.pdf')
            escritor = PdfWriter()
            escritor.add_blank_page(width=300, height=300)
            escritor.encrypt('clave-sintetica')
            with open(archivo, 'wb') as f:
                escritor.write(f)
            with self.assertRaisesRegex(ValueError, 'protegido'):
                extraer_pdf(archivo)
            with self.assertRaisesRegex(ValueError, 'tamaño'):
                extraer_pdf(archivo, max_bytes=1)

    def test_pdf_invalido_y_cancelacion(self):
        with tempfile.TemporaryDirectory() as ruta:
            archivo=os.path.join(ruta, 'invalido.pdf')
            with open(archivo,'wb') as f: f.write(b'no es pdf')
            with self.assertRaises(ValueError): extraer_pdf(archivo)
            with self.assertRaises(InterruptedError): extraer_pdf(archivo, cancelar=lambda: True)


class EmbeddingsSimulados(unittest.IsolatedAsyncioTestCase):
    async def test_lote_prefijos_y_respuesta_vacia(self):
        import httpx
        import json
        from backend.document_embeddings import embeddings, NOMIC
        recibidos=[]
        def handler(request):
            data=json.loads(request.content)
            recibidos.append(data)
            return httpx.Response(200, json={'model': NOMIC, 'data':[{'index':i,'embedding':[1.,2.]} for i in range(len(data['input']))]})
        vectores=await embeddings('http://simulado/v1', NOMIC, ['uno','dos'], transport=httpx.MockTransport(handler))
        self.assertEqual(vectores, [[1.,2.], [1.,2.]])
        self.assertEqual(recibidos[0]['input'], ['search_document: uno','search_document: dos'])
        await embeddings('http://simulado/v1', NOMIC, ['pregunta'], tipo='consulta', transport=httpx.MockTransport(handler))
        self.assertEqual(recibidos[1]['input'], ['search_query: pregunta'])
        with self.assertRaisesRegex(ValueError, 'distinto'):
            await embeddings('http://simulado/v1', NOMIC, ['x'], transport=httpx.MockTransport(lambda request: httpx.Response(200, json={'model':'otro','data':[{'index':0,'embedding':[1.]}]})))
        with self.assertRaises(ValueError):
            await embeddings('http://simulado/v1', NOMIC, [], transport=httpx.MockTransport(handler))
        with self.assertRaises(ValueError):
            await embeddings('http://simulado/v1', NOMIC, ['algo'], transport=httpx.MockTransport(lambda request: httpx.Response(200, json={'model':NOMIC, 'data':[]})))


class RecuperacionHibrida(unittest.TestCase):
    def test_semantica_lexica_y_cobertura_por_documento(self):
        from backend.document_chunks import Fragmento
        from backend.document_vectors import recuperar_hibrido
        candidatos = [
            {'documento_id':1, 'fragmento':Fragmento(1,0,0,15,'manzana madura'), 'vector':[1.,0.], 'identidad':('modelo','v1')},
            {'documento_id':2, 'fragmento':Fragmento(2,1,0,14,'naranja dulce'), 'vector':[0.,1.], 'identidad':('modelo','v1')},
        ]
        seleccion, cobertura = recuperar_hibrido('naranja', candidatos, [0., 1.], identidad=('modelo','v1'))
        self.assertEqual(seleccion[0]['documento_id'], 2)
        with self.assertRaisesRegex(ValueError, 'incompatible'):
            recuperar_hibrido('naranja', candidatos, [0., 1.], identidad=('otro','v1'))
        seleccion, cobertura = recuperar_hibrido('resumen', candidatos, cobertura=True)
        self.assertEqual({c['documento_id'] for c in seleccion}, {1, 2})
        self.assertEqual(cobertura['documentos_cubiertos'], 2)
        seleccion, cobertura = recuperar_hibrido('resumen', candidatos, presupuesto=1, cobertura=True)
        self.assertEqual(seleccion, [])
        self.assertEqual(cobertura['documentos_cubiertos'], 0)
