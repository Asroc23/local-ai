"""Índice documental optativo. Su creación es siempre explícita."""
from contextlib import closing
import json
import sqlite3
from backend.document_chunks import Fragmento
from backend.document_vectors import validar_vectores


def crear_indice(db):
    """Instala tablas aditivas transaccionalmente; no se ejecuta al abrir GUI/CLI."""
    with closing(db.connect()) as con:
        con.execute('PRAGMA foreign_keys=ON')
        con.execute('BEGIN IMMEDIATE')
        try:
            nombres = {row[0] for row in con.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name IN ('rag_documents','rag_chunks')")}
            if nombres and nombres != {'rag_documents', 'rag_chunks'}:
                raise ValueError('El esquema documental existente está incompleto.')
            if nombres:
                esperadas = {
                    'rag_documents': ['id', 'conversation_id', 'nombre', 'sha256', 'modelo', 'configuracion', 'dimension', 'estado'],
                    'rag_chunks': ['document_id', 'posicion', 'pagina', 'inicio', 'fin', 'texto', 'vector'],
                }
                for nombre, columnas in esperadas.items():
                    existentes = [row[1] for row in con.execute(f'PRAGMA table_info({nombre})')]
                    if existentes != columnas:
                        raise ValueError('El esquema documental existente es incompatible.')
                for tabla, destino in (('rag_documents', 'conversations'), ('rag_chunks', 'rag_documents')):
                    if not any(row[2] == destino and row[6] == 'CASCADE' for row in con.execute(f'PRAGMA foreign_key_list({tabla})')):
                        raise ValueError('Las claves foráneas del índice documental son incompatibles.')
            con.execute('''CREATE TABLE IF NOT EXISTS rag_documents (
                id INTEGER PRIMARY KEY, conversation_id INTEGER NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
                nombre TEXT NOT NULL, sha256 TEXT NOT NULL, modelo TEXT NOT NULL,
                configuracion TEXT NOT NULL, dimension INTEGER, estado TEXT NOT NULL,
                UNIQUE(conversation_id, sha256, modelo, configuracion))''')
            con.execute('''CREATE TABLE IF NOT EXISTS rag_chunks (
                document_id INTEGER NOT NULL REFERENCES rag_documents(id) ON DELETE CASCADE,
                posicion INTEGER NOT NULL, pagina INTEGER NOT NULL, inicio INTEGER NOT NULL,
                fin INTEGER NOT NULL, texto TEXT NOT NULL, vector TEXT,
                PRIMARY KEY(document_id, posicion))''')
            con.commit()
        except Exception:
            con.rollback()
            raise


def guardar_indice(db, conversation_id, documento, fragmentos, modelo, configuracion, vectores=None):
    if not fragmentos:
        raise ValueError('No hay fragmentos para indexar.')
    if vectores is not None:
        vectores = validar_vectores({'data': [{'index': i, 'embedding': v} for i, v in enumerate(vectores)]}, len(fragmentos))
    dimension = len(vectores[0]) if vectores else None
    with closing(db.connect()) as con:
        con.execute('PRAGMA foreign_keys=ON')
        con.execute('BEGIN IMMEDIATE')
        try:
            fila = con.execute('SELECT id FROM rag_documents WHERE conversation_id=? AND sha256=? AND modelo=? AND configuracion=?',
                               (conversation_id, documento.sha256, modelo, configuracion)).fetchone()
            if fila:
                con.rollback()
                return fila[0], False
            cursor = con.execute('INSERT INTO rag_documents(conversation_id,nombre,sha256,modelo,configuracion,dimension,estado) VALUES(?,?,?,?,?,?,?)',
                                 (conversation_id, documento.nombre, documento.sha256, modelo, configuracion, dimension, 'listo'))
            identificador = cursor.lastrowid
            con.executemany('INSERT INTO rag_chunks(document_id,posicion,pagina,inicio,fin,texto,vector) VALUES(?,?,?,?,?,?,?)',
                [(identificador, f.posicion, f.pagina, f.inicio, f.fin, f.texto,
                  json.dumps(vectores[i], allow_nan=False, separators=(',', ':')) if vectores else None)
                 for i, f in enumerate(fragmentos)])
            con.commit()
            return identificador, True
        except Exception:
            con.rollback()
            raise


def leer_fragmentos(db, conversation_id, document_id):
    with closing(db.connect()) as con:
        rows = con.execute('''SELECT c.pagina,c.posicion,c.inicio,c.fin,c.texto
          FROM rag_chunks c JOIN rag_documents d ON d.id=c.document_id
          WHERE d.conversation_id=? AND d.id=? ORDER BY c.posicion''', (conversation_id, document_id)).fetchall()
    return [Fragmento(*row) for row in rows]
