"""Referencias recuperadas y citas por identificador, sin inferir respaldo semántico."""
from contextlib import closing
import json
import re


def validar_citas(respuesta, fuentes):
    usados = set(re.findall(r'\[(F[1-9][0-9]*)\]', respuesta))
    return [{**fuente, 'citada': fuente['id'] in usados} for fuente in fuentes]


def crear_tabla_referencias(con):
    con.execute('''CREATE TABLE IF NOT EXISTS document_references (
            message_id INTEGER PRIMARY KEY REFERENCES messages(id) ON DELETE CASCADE,
            conversation_id INTEGER NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
            fuentes TEXT NOT NULL)''')
    info = con.execute('PRAGMA table_info(document_references)').fetchall()
    columnas = [fila[1] for fila in info]
    claves = {(fila[2], fila[3], fila[6]) for fila in con.execute('PRAGMA foreign_key_list(document_references)')}
    if (columnas != ['message_id', 'conversation_id', 'fuentes']
        or info[0][5] != 1 or not info[1][3] or not info[2][3] or not {
        ('messages', 'message_id', 'CASCADE'), ('conversations', 'conversation_id', 'CASCADE')
        }.issubset(claves)):
        raise ValueError('El esquema de referencias documentales es incompatible.')


def guardar_referencias_en_transaccion(con, conversation_id, message_id, fuentes):
    if not fuentes or message_id is None:
        return
    crear_tabla_referencias(con)
    if not con.execute("SELECT 1 FROM messages WHERE id=? AND conversation_id=? AND role='assistant'", (message_id, conversation_id)).fetchone():
        raise ValueError('La respuesta no pertenece a la conversación.')
    con.execute('INSERT INTO document_references VALUES (?, ?, ?)',
                (message_id, conversation_id, json.dumps(fuentes, ensure_ascii=False)))


def guardar_referencias(db, conversation_id, message_id, fuentes):
    with closing(db.connect()) as con, con:
        con.execute('BEGIN IMMEDIATE')
        guardar_referencias_en_transaccion(con, conversation_id, message_id, fuentes)


def leer_referencias(db, conversation_id):
    with closing(db.connect()) as con:
        if not con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='document_references'").fetchone():
            return {}
        return {row[0]: json.loads(row[1]) for row in con.execute('''
            SELECT r.message_id, r.fuentes FROM document_references r
            JOIN messages m ON m.id=r.message_id AND m.conversation_id=r.conversation_id
            WHERE r.conversation_id=? AND m.role='assistant'
        ''', (conversation_id,))}
