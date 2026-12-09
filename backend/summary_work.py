"""Capturas inmutables y escritura condicional de resúmenes, sin migración."""
from contextlib import closing
from dataclasses import dataclass, field

from backend.generation_store import GenerationStore
from backend.database import DatabaseError


@dataclass(frozen=True)
class TrabajoMemoria:
    generacion_id: str
    conversation_id: int
    prompt: str = field(repr=False)
    memorias_anteriores: tuple = field(default=(), repr=False)
    mensajes_legados: tuple = field(default=(), repr=False)


@dataclass(frozen=True)
class CapturaResumen:
    conversation_id: int
    resumen_anterior: str = field(repr=False)
    contador_anterior: int
    frontera_anterior: int | None
    filas: tuple = field(repr=False)
    migrada: bool
    nuevos: tuple = field(repr=False)
    limite_resumido_id: int | None
    compatibilidad_historica: bool = False

    @property
    def contador_nuevo(self):
        return len(self.filas)


def memoria_vigente_en_transaccion(con, trabajo):
    """Validar dentro del mismo BEGIN IMMEDIATE que aplicará la escritura futura."""
    if not con.in_transaction:
        raise ValueError('La validación requiere una transacción de escritura activa')
    if trabajo.mensajes_legados:
        actuales = tuple(con.execute('SELECT id,role,content FROM messages WHERE conversation_id=? AND id IN (?,?) ORDER BY id',
                                    (trabajo.conversation_id, *[f[0] for f in trabajo.mensajes_legados])))
        return actuales == trabajo.mensajes_legados
    return con.execute('''SELECT 1 FROM generations g
        JOIN conversations c ON c.id=g.conversation_id
        JOIN messages p ON p.id=g.prompt_message_id
        JOIN messages r ON r.id=g.response_message_id
        WHERE g.generation_id=? AND g.conversation_id=? AND g.status='completa'
        AND p.conversation_id=g.conversation_id AND p.role='user' AND p.content=?
        AND r.conversation_id=g.conversation_id AND r.role='assistant' AND r.content<>'' ''',
        (trabajo.generacion_id, trabajo.conversation_id, trabajo.prompt)).fetchone() is not None


def capturar_trabajo_memoria(db, generacion_id, conversation_id, prompt, migrada=True):
    """Congela la identidad y el estado previo, sin mantener una conexión activa."""
    with closing(db.connect()) as con:
        con.execute('BEGIN')
        filas = tuple(con.execute('SELECT id,category,key,value,importance,updated_at FROM memory ORDER BY id'))
        mensajes = ()
        if not migrada:
            mensajes = tuple(reversed(tuple(con.execute(
                "SELECT id,role,content FROM messages WHERE conversation_id=? ORDER BY id DESC LIMIT 2",
                (conversation_id,)))))
            if (len(mensajes) != 2 or mensajes[0][1:] != ('user', prompt)
                    or mensajes[1][1] != 'assistant' or not mensajes[1][2]):
                return None
    return TrabajoMemoria(generacion_id, conversation_id, prompt, filas, mensajes)


def aplicar_memoria(db, trabajo, resultado):
    """Aplica solo si la generación y la memoria concernida siguen vigentes."""
    if not resultado.get('guardar', False):
        return 'sin_cambios'
    categoria, clave, valor = (resultado.get(k) for k in ('category', 'key', 'value'))
    if not categoria or not clave or not valor:
        return 'sin_cambios'
    importancia = resultado.get('importance', 3)
    with closing(db.connect()) as con, con:
        con.execute('BEGIN IMMEDIATE')
        if not memoria_vigente_en_transaccion(con, trabajo):
            return 'descartada'
        previas = tuple(f for f in trabajo.memorias_anteriores if f[1:3] == (categoria, clave))
        actuales = tuple(con.execute('SELECT id,category,key,value,importance,updated_at FROM memory WHERE category=? AND key=? ORDER BY id', (categoria, clave)))
        if previas != actuales:
            return 'descartada'
        if actuales:
            if actuales[0][3] == valor:
                return 'sin_cambios'
            con.execute('UPDATE memory SET value=?,importance=?,updated_at=CURRENT_TIMESTAMP WHERE id=?',
                        (valor, importancia, actuales[0][0]))
        else:
            con.execute('INSERT INTO memory(category,key,value,importance) VALUES (?,?,?,?)',
                        (categoria, clave, valor, importancia))
        return 'guardada'


def _filas(con, conversation_id, migrada):
    if migrada:
        return tuple(con.execute('''SELECT m.id,m.role,m.content,g.status,g.response_message_id
            FROM messages m LEFT JOIN generations g ON g.prompt_message_id=m.id
            WHERE m.conversation_id=? AND m.role IN ('user','assistant') ORDER BY m.id''',
                                 (conversation_id,)).fetchall())
    return tuple(con.execute('''SELECT id,role,content,NULL,NULL FROM messages
            WHERE conversation_id=? AND role IN ('user','assistant') ORDER BY id''',
                             (conversation_id,)).fetchall())


def _valida_actual(fila):
    _, _, _, estado, respuesta = fila
    return not (estado in ('generando', 'cancelada', 'error', 'interrumpida') and respuesta is None)


def contexto_confirmado(db, conversation_id):
    """En ausencia de frontera fiable conserva el historial, incluso con redundancia."""
    with closing(db.connect()) as con:
        con.execute('BEGIN')
        columnas = {fila[1] for fila in con.execute('PRAGMA table_info(conversations)')}
        frontera_sql = 'summary_last_message_id' if 'summary_last_message_id' in columnas else 'NULL'
        actual = con.execute('SELECT summary,' + frontera_sql + ' FROM conversations WHERE id=?',
                             (conversation_id,)).fetchone()
        if actual is None:
            return '', (), False
        resumen, frontera = actual[0] or '', actual[1]
        filas = _filas(con, conversation_id, GenerationStore._validar(con))
        if frontera is not None and not any(f[0] == frontera for f in filas):
            frontera = None
        pendientes = tuple((f[1], f[2]) for f in filas if _valida_actual(f)
                           and (frontera is None or f[0] > frontera))
        return resumen, pendientes, frontera is not None


def capturar_resumen(db, conversation_id):
    """Captura una vista coherente; None significa que no es seguro o necesario resumir."""
    with closing(db.connect()) as con:
        con.execute('BEGIN')
        migrada = GenerationStore._validar(con)
        columnas = {fila[1] for fila in con.execute('PRAGMA table_info(conversations)')}
        if 'summary_last_message_id' not in columnas:
            raise DatabaseError('La base requiere la migración explícita de frontera de resumen.')
        conversacion = con.execute('SELECT summary,summary_message_count,summary_last_message_id FROM conversations WHERE id=?',
                                   (conversation_id,)).fetchone()
        if conversacion is None:
            return None
        resumen, contador, frontera = conversacion[0] or '', conversacion[1] or 0, conversacion[2]
        filas = _filas(con, conversation_id, migrada)
    if contador < 0 or contador > len(filas) or (contador and not resumen) or len(filas) < 20 or len(filas) - contador < 20:
        return None
    actuales = tuple(fila for fila in filas if _valida_actual(fila))
    candidatos = actuales[:-20]
    procesables = []
    # Ante un historial irregular no saltar registros para avanzar la frontera.
    for indice in range(0, len(candidatos) - 1, 2):
        pareja = candidatos[indice:indice + 2]
        if pareja[0][1] != 'user' or pareja[1][1] != 'assistant':
            break
        procesables.extend(pareja)
    if not procesables:
        return None
    compatibilidad = bool(resumen and contador == 0)
    if frontera is not None and not any(f[0] == frontera for f in filas):
        return None
    nuevos = tuple((f[1], f[2]) for f in procesables if frontera is None or f[0] > frontera)
    if not nuevos:
        return None
    return CapturaResumen(conversation_id, resumen, contador, frontera, filas, bool(migrada), nuevos,
                          procesables[-1][0], compatibilidad)


def aplicar_resumen(db, captura, resumen):
    """Acepta solo la captura vigente y guarda ambos campos en una transacción."""
    if not isinstance(resumen, str) or not resumen.strip():
        raise ValueError('El resumen generado está vacío; se conserva el historial anterior.')
    with closing(db.connect()) as con, con:
        con.execute('BEGIN IMMEDIATE')
        vigente = con.execute('SELECT summary,summary_message_count,summary_last_message_id FROM conversations WHERE id=?',
                              (captura.conversation_id,)).fetchone()
        if vigente is None or (vigente[0] or '', vigente[1] or 0, vigente[2]) != (captura.resumen_anterior, captura.contador_anterior, captura.frontera_anterior):
            return False
        migrada = GenerationStore._validar(con)
        if bool(migrada) != captura.migrada:
            return False
        filas = _filas(con, captura.conversation_id, migrada)
        if filas[:len(captura.filas)] != captura.filas or len(filas) < captura.contador_nuevo:
            return False
        cursor = con.execute('UPDATE conversations SET summary=?,summary_message_count=?,summary_last_message_id=? WHERE id=?',
                             (resumen, captura.contador_nuevo, captura.limite_resumido_id, captura.conversation_id))
        return cursor.rowcount == 1


def mensajes_posteriores(db, captura):
    """Incluye los mensajes válidos añadidos durante la inferencia."""
    with closing(db.connect()) as con:
        con.execute('BEGIN')
        if not con.execute('SELECT 1 FROM conversations WHERE id=?', (captura.conversation_id,)).fetchone():
            return ()
        migrada = GenerationStore._validar(con)
        filas = _filas(con, captura.conversation_id, migrada)
    return tuple((fila[1], fila[2]) for fila in filas
                 if fila[0] > captura.limite_resumido_id and _valida_actual(fila))
