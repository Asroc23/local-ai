#!/usr/bin/env python3
"""Ensayo y migración explícita con bloqueo y respaldo. Nunca selecciona una base por defecto."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import tempfile
from contextlib import closing

from backend.database import Database
from backend.database_lock import adquirir
from backend.generation_store import GenerationStore

TABLAS = ('conversations', 'messages', 'memory', 'conversation_files', 'generations', 'generation_schema',
          'rag_documents', 'rag_chunks', 'document_references')


def sha(path):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for bloque in iter(lambda: f.read(1024 * 1024), b''):
            h.update(bloque)
    return h.hexdigest()


def archivos(root):
    result = {}
    for p in sorted(root.rglob('*')):
        if p.is_symlink():
            raise ValueError('No se admiten enlaces simbólicos en los adjuntos: ' + str(p))
        if p.is_file():
            result[str(p.relative_to(root))] = sha(p)
        elif not p.is_dir():
            raise ValueError('Tipo de adjunto no compatible: ' + str(p))
    return result


def conectar_ro(path):
    return sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)


def validar(con):
    if con.execute('PRAGMA integrity_check').fetchall() != [('ok',)]:
        raise ValueError('Falló integrity_check')
    if con.execute('PRAGMA foreign_key_check').fetchall():
        raise ValueError('Hay claves foráneas huérfanas')
    return GenerationStore._validar(con)


def inventario(con):
    nombres = {x[0] for x in con.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
    result = {}
    for nombre in TABLAS:
        if nombre in nombres:
            columnas = [x[1] for x in con.execute('PRAGMA table_info("' + nombre + '")')]
            filas = con.execute('SELECT * FROM "' + nombre + '" ORDER BY rowid').fetchall()
            result[nombre] = (columnas, filas)
    return result


def comprobar_igual(antes, despues):
    for nombre, (columnas, filas) in antes.items():
        if nombre not in despues:
            raise ValueError('Desapareció la tabla ' + nombre)
        nuevas_columnas, nuevas_filas = despues[nombre]
        if not set(columnas) <= set(nuevas_columnas):
            raise ValueError('Desaparecieron columnas de ' + nombre)
        indices = [nuevas_columnas.index(col) for col in columnas]
        normalizadas = [tuple(row[i] for i in indices) for row in nuevas_filas]
        if nombre == 'generations':
            status, fin = columnas.index('status'), columnas.index('finished_at')
            if len(filas) != len(normalizadas):
                raise ValueError('Cambió el número de generaciones')
            for anterior, actual in zip(filas, normalizadas):
                if anterior[status] == 'generando':
                    if actual[status] != 'interrumpida' or not actual[fin]:
                        raise ValueError('Recuperación de generación incompleta')
                    actual = list(actual); actual[status], actual[fin] = anterior[status], anterior[fin]
                    actual = tuple(actual)
                if anterior != actual:
                    raise ValueError('Cambió una generación existente')
        elif filas != normalizadas:
            raise ValueError('Cambió contenido de ' + nombre)


def respaldar_db(origen, destino):
    with closing(conectar_ro(origen)) as fuente, closing(sqlite3.connect(destino)) as copia:
        fuente.backup(copia)
        validar(copia)


def migrar(ruta, lock):
    lock.verificar(str(ruta))
    with closing(conectar_ro(ruta)) as con:
        antes = inventario(con)
        migrada = validar(con)
    db = Database(str(ruta))
    try:
        db.migrar_frontera_resumen()
        from backend.document_index import crear_indice
        from backend.document_references import crear_tabla_referencias
        crear_indice(db)
        with closing(db.connect()) as con, con:
            con.execute('BEGIN IMMEDIATE')
            crear_tabla_referencias(con)
        if migrada:
            # Database reutiliza el bloqueo ya adquirido y no recupera en __init__.
            GenerationStore(db)._recuperar_abandonadas()
        with closing(db.connect()) as con:
            validar(con)
            if 'summary_last_message_id' not in {x[1] for x in con.execute('PRAGMA table_info(conversations)')}:
                raise ValueError('Falta la frontera del resumen')
            comprobar_igual(antes, inventario(con))
        lock.verificar(str(ruta))
    finally:
        db.close()


def restaurar(ruta, respaldo, lock):
    lock.verificar(str(ruta))
    with closing(conectar_ro(respaldo)) as fuente, closing(sqlite3.connect(ruta)) as destino:
        fuente.backup(destino)
        validar(destino)
    lock.verificar(str(ruta))


def ejecutar(ruta, adjuntos, destino, aplicar=False, fallo=False):
    ruta, adjuntos, destino = map(lambda p: Path(p).absolute(), (ruta, adjuntos, destino))
    if not ruta.is_file() or ruta.is_symlink() or not adjuntos.is_dir() or adjuntos.is_symlink():
        raise ValueError('Se requieren una base existente y un directorio de adjuntos, sin enlaces simbólicos')
    ruta, adjuntos = ruta.resolve(), adjuntos.resolve()
    if destino.exists() or destino.resolve().is_relative_to(adjuntos) or ruta.is_relative_to(destino.resolve()):
        raise ValueError('El destino del respaldo debe ser nuevo y estar fuera de los datos')
    if fallo and (not aplicar or not ruta.is_relative_to(Path(tempfile.gettempdir()).resolve())):
        raise ValueError('El fallo simulado requiere --aplicar sobre una base temporal')
    lock, _ = adquirir(str(ruta))
    lock.verificar(str(ruta))
    try:
        with closing(conectar_ro(ruta)) as con:
            esquema_generaciones = validar(con)
            antes = inventario(con)
            if 'conversation_files' in antes:
                for (almacenado,) in con.execute('SELECT stored_path FROM conversation_files'):
                    archivo = Path(almacenado)
                    if not archivo.is_absolute():
                        archivo = ruta.parent.parent / archivo
                    archivo = archivo.resolve()
                    if not archivo.is_relative_to(adjuntos) or not archivo.is_file():
                        raise ValueError('Hay adjuntos ausentes o fuera del directorio respaldado')
            if esquema_generaciones:
                invalidas = con.execute("""SELECT count(*) FROM generations g
                    LEFT JOIN messages p ON p.id=g.prompt_message_id
                    LEFT JOIN messages r ON r.id=g.response_message_id
                    WHERE p.id IS NULL OR p.role!='user' OR p.conversation_id!=g.conversation_id
                    OR (g.response_message_id IS NOT NULL AND
                        (r.id IS NULL OR r.role!='assistant' OR r.conversation_id!=g.conversation_id))""").fetchone()[0]
                if invalidas:
                    raise ValueError('Hay asociaciones de generaciones inconsistentes')
        originales = archivos(adjuntos)
        destino.mkdir(mode=0o700, parents=False)
        respaldo = destino / 'base.sqlite'
        respaldar_db(ruta, respaldo)
        with closing(conectar_ro(respaldo)) as copia:
            if inventario(copia) != antes:
                raise ValueError('El respaldo no coincide con el inventario previo')
        lock.verificar(str(ruta))
        shutil.copytree(adjuntos, destino / 'adjuntos')
        if archivos(destino / 'adjuntos') != originales:
            raise ValueError('La copia de adjuntos no coincide')
        manifiesto = {'version': 1, 'base_original': str(ruta), 'identidad': list(lock.identity),
                      'adjuntos_originales': str(adjuntos), 'generaciones_existentes': esquema_generaciones,
                      'sha256_base_respaldo': sha(respaldo), 'sha256_adjuntos': originales,
                      'filas_antes': {k: len(v[1]) for k, v in antes.items()}}
        archivo_manifiesto = destino / 'manifiesto.json'
        archivo_manifiesto.write_text(json.dumps(manifiesto, indent=2, ensure_ascii=False) + '\n')
        os.chmod(archivo_manifiesto, 0o600)
        ensayo = destino / 'ensayo.sqlite'
        respaldar_db(respaldo, ensayo)
        ensayo_lock, _ = adquirir(str(ensayo))
        try:
            migrar(ensayo, ensayo_lock)
            migrar(ensayo, ensayo_lock)
        finally:
            ensayo_lock = None
        if aplicar:
            try:
                migrar(ruta, lock)
                if fallo:
                    raise RuntimeError('Fallo simulado después de migrar')
                if archivos(adjuntos) != originales:
                    raise ValueError('Los adjuntos cambiaron durante la migración')
            except BaseException:
                if sha(respaldo) != manifiesto['sha256_base_respaldo']:
                    raise RuntimeError('Respaldo alterado: restauración automática cancelada')
                restaurar(ruta, respaldo, lock)
                with closing(conectar_ro(ruta)) as con:
                    if inventario(con) != antes:
                        raise RuntimeError('La restauración requiere revisión manual')
                raise
        print(json.dumps({'modo': 'aplicada' if aplicar else 'ensayo', 'respaldo': str(destino),
                          'inventario': manifiesto['filas_antes'], 'ensayo_idempotente': True}, ensure_ascii=False))
    finally:
        lock = None


def restaurar_desde_manifiesto(ruta, adjuntos, destino):
    ruta, adjuntos, destino = (Path(p).resolve() for p in (ruta, adjuntos, destino))
    manifiesto = json.loads((destino / 'manifiesto.json').read_text())
    respaldo = destino / 'base.sqlite'
    if manifiesto.get('version') != 1 or str(ruta) != manifiesto['base_original'] or str(adjuntos) != manifiesto['adjuntos_originales']:
        raise ValueError('Las rutas no coinciden con el manifiesto')
    if sha(respaldo) != manifiesto['sha256_base_respaldo']:
        raise ValueError('El respaldo de SQLite no coincide con SHA256')
    if archivos(destino / 'adjuntos') != manifiesto['sha256_adjuntos']:
        raise ValueError('El respaldo de adjuntos no coincide con SHA256')
    if archivos(adjuntos) != manifiesto['sha256_adjuntos']:
        raise ValueError('Los adjuntos actuales cambiaron; se requiere recuperación manual')
    lock, _ = adquirir(str(ruta))
    try:
        if list(lock.identity) != manifiesto['identidad']:
            raise ValueError('La identidad del archivo cambió; restauración cancelada')
        restaurar(ruta, respaldo, lock)
        with closing(conectar_ro(ruta)) as actual, closing(conectar_ro(respaldo)) as copia:
            if inventario(actual) != inventario(copia):
                raise ValueError('Los datos restaurados no coinciden')
        print('Respaldo restaurado y verificado sin sustituir el inode.')
    finally:
        lock = None


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--base', required=True)
    p.add_argument('--adjuntos', required=True)
    p.add_argument('--respaldo', required=True, help='Directorio nuevo para respaldo y ensayo')
    p.add_argument('--aplicar', action='store_true', help='Modifica la base indicada tras un ensayo correcto')
    p.add_argument('--restaurar', action='store_true', help='Restaurar desde el manifiesto indicado')
    p.add_argument('--simular-fallo', action='store_true', help=argparse.SUPPRESS)
    a = p.parse_args()
    if a.restaurar:
        if a.aplicar or a.simular_fallo:
            p.error("--restaurar no se combina con --aplicar")
        restaurar_desde_manifiesto(a.base, a.adjuntos, a.respaldo)
    else:
        ejecutar(a.base, a.adjuntos, a.respaldo, a.aplicar, a.simular_fallo)


if __name__ == '__main__':
    main()
