"""Persistencia optativa de generaciones; nunca migra al importar o iniciar."""
from contextlib import closing
import re


class GenerationSchemaError(RuntimeError):
    """El esquema de generaciones existe pero no es compatible."""


class GenerationSchemaVersionError(GenerationSchemaError):
    """La versión de generaciones no es conocida por esta aplicación."""

MIGRATION_SQL = (
    """CREATE TABLE IF NOT EXISTS generation_schema (version INTEGER PRIMARY KEY)""",
    """CREATE TABLE IF NOT EXISTS generations (
        generation_id TEXT PRIMARY KEY,
        conversation_id INTEGER NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
        prompt_message_id INTEGER NOT NULL UNIQUE REFERENCES messages(id),
        response_message_id INTEGER UNIQUE REFERENCES messages(id),
        status TEXT NOT NULL CHECK(status IN ('generando','completa','cancelada','error','interrumpida')),
        started_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        finished_at TEXT,
        error_type TEXT,
        CHECK ((status = 'generando' AND finished_at IS NULL) OR
               (status != 'generando' AND finished_at IS NOT NULL))
    )""",
    "CREATE INDEX IF NOT EXISTS generations_conversation_idx ON generations(conversation_id)",
    """CREATE TRIGGER IF NOT EXISTS generations_validate_insert BEFORE INSERT ON generations
       WHEN NOT EXISTS (SELECT 1 FROM messages WHERE id=NEW.prompt_message_id
                        AND conversation_id=NEW.conversation_id AND role='user')
         OR (NEW.response_message_id IS NOT NULL AND NOT EXISTS
             (SELECT 1 FROM messages WHERE id=NEW.response_message_id
              AND conversation_id=NEW.conversation_id AND role='assistant'))
       BEGIN SELECT RAISE(ABORT, 'generation message mismatch'); END""",
    """CREATE TRIGGER IF NOT EXISTS generations_validate_update BEFORE UPDATE ON generations
       WHEN NOT EXISTS (SELECT 1 FROM messages WHERE id=NEW.prompt_message_id
                        AND conversation_id=NEW.conversation_id AND role='user')
         OR (NEW.response_message_id IS NOT NULL AND NOT EXISTS
             (SELECT 1 FROM messages WHERE id=NEW.response_message_id
              AND conversation_id=NEW.conversation_id AND role='assistant'))
       BEGIN SELECT RAISE(ABORT, 'generation message mismatch'); END""",
    """CREATE TRIGGER IF NOT EXISTS generations_validate_prompt_message
       BEFORE UPDATE OF role, conversation_id ON messages
       WHEN EXISTS (SELECT 1 FROM generations WHERE prompt_message_id=OLD.id
                    AND (NEW.role != 'user' OR NEW.conversation_id != generations.conversation_id))
       BEGIN SELECT RAISE(ABORT, 'generation prompt mismatch'); END""",
    """CREATE TRIGGER IF NOT EXISTS generations_validate_response_message
       BEFORE UPDATE OF role, conversation_id ON messages
       WHEN EXISTS (SELECT 1 FROM generations WHERE response_message_id=OLD.id
                    AND (NEW.role != 'assistant' OR NEW.conversation_id != generations.conversation_id))
       BEGIN SELECT RAISE(ABORT, 'generation response mismatch'); END""",
    "INSERT OR IGNORE INTO generation_schema(version) VALUES (1)",
)


class GenerationStore:
    def __init__(self, db):
        self.db = db

    @staticmethod
    def _normalizar_sql(sql):
        partes = re.split(r"('(?:''|[^'])*')", sql)
        for indice in range(0, len(partes), 2):
            partes[indice] = re.sub(r'\s+', '', re.sub(
                r'\bIF\s+NOT\s+EXISTS\b', '', partes[indice], flags=re.I)).lower()
        return ''.join(partes).rstrip(';')

    @classmethod
    def _validar(cls, con):
        nombres = ('generation_schema', 'generations', 'generations_conversation_idx',
                   'generations_validate_insert', 'generations_validate_update',
                   'generations_validate_prompt_message', 'generations_validate_response_message')
        encontrados = dict(con.execute(
            "SELECT name,sql FROM sqlite_schema WHERE name IN (?,?,?,?,?,?,?)", nombres
        ).fetchall())
        if not encontrados:
            return False
        if 'generation_schema' in encontrados:
            try:
                versiones = con.execute('SELECT version FROM generation_schema').fetchall()
            except Exception as exc:
                raise GenerationSchemaError('Tabla de versiones incompatible') from exc
            if versiones and versiones != [(1,)]:
                raise GenerationSchemaVersionError('Versión de generaciones desconocida')
        if set(encontrados) != set(nombres):
            raise GenerationSchemaError('Esquema de generaciones incompleto')
        esperado = dict(zip(nombres, MIGRATION_SQL[:7]))
        for nombre in nombres:
            if cls._normalizar_sql(encontrados[nombre] or '') != cls._normalizar_sql(esperado[nombre]):
                raise GenerationSchemaError('Definición incompatible: ' + nombre)
        if versiones != [(1,)]:
            raise GenerationSchemaError('Versión de generaciones ausente')
        # El SQL validado incluye columnas, CHECK, UNIQUE, claves foráneas y triggers;
        # comprobar además la estructura efectiva detectada por SQLite.
        columnas = con.execute('PRAGMA table_info(generations)').fetchall()
        if [fila[1] for fila in columnas] != ['generation_id', 'conversation_id', 'prompt_message_id', 'response_message_id', 'status', 'started_at', 'finished_at', 'error_type']:
            raise GenerationSchemaError('Columnas de generaciones incompatibles')
        if len(con.execute('PRAGMA foreign_key_list(generations)').fetchall()) != 3:
            raise GenerationSchemaError('Claves foráneas incompatibles')
        if not any(fila[1] == 'generations_conversation_idx' for fila in con.execute('PRAGMA index_list(generations)')):
            raise GenerationSchemaError('Índice de generaciones ausente')
        return True

    def disponible(self):
        with closing(self.db.connect()) as con:
            return self._validar(con)

    def migrar(self):
        # BEGIN explícito: SQLite no inicia implícitamente una transacción para DDL.
        with closing(self.db.connect()) as con, con:
            con.execute('PRAGMA foreign_keys=ON')
            con.execute('BEGIN IMMEDIATE')
            migrada = self._validar(con)
            if con.execute('PRAGMA foreign_key_check').fetchone() is not None:
                raise GenerationSchemaError('La base contiene referencias huérfanas; no se aplicó la migración.')
            if migrada:
                return
            for sql in MIGRATION_SQL:
                con.execute(sql)
            self._validar(con)

    def iniciar(self, generation_id, conversation_id, prompt):
        if not generation_id or not prompt or not prompt.strip():
            raise ValueError('Identificador y prompt son obligatorios')
        with closing(self.db.connect()) as con, con:
            con.execute('PRAGMA foreign_keys=ON')
            con.execute('BEGIN IMMEDIATE')
            cursor = con.execute("INSERT INTO messages(conversation_id, role, content) VALUES (?, 'user', ?)", (conversation_id, prompt))
            con.execute("INSERT INTO generations(generation_id,conversation_id,prompt_message_id,status) VALUES (?,?,?,'generando')", (generation_id, conversation_id, cursor.lastrowid))
            return cursor.lastrowid

    def finalizar(self, generation_id, conversation_id, estado, texto, error_type=None, referencias=None):
        if estado not in ('completa', 'cancelada', 'error'):
            raise ValueError('Estado terminal inválido')
        with closing(self.db.connect()) as con, con:
            con.execute('PRAGMA foreign_keys=ON')
            con.execute('BEGIN IMMEDIATE')
            row = con.execute('SELECT status,response_message_id FROM generations WHERE generation_id=? AND conversation_id=?', (generation_id, conversation_id)).fetchone()
            if row is None:
                raise ValueError('Generación o conversación incorrecta')
            if row[0] != 'generando':
                return row
            response_id = None
            if texto:
                response_id = con.execute("INSERT INTO messages(conversation_id,role,content) VALUES (?, 'assistant', ?)", (conversation_id, texto)).lastrowid
                if referencias:
                    from backend.document_references import guardar_referencias_en_transaccion
                    guardar_referencias_en_transaccion(con, conversation_id, response_id, referencias)
            con.execute("UPDATE generations SET status=?,response_message_id=?,finished_at=CURRENT_TIMESTAMP,error_type=? WHERE generation_id=? AND conversation_id=? AND status='generando'", (estado, response_id, error_type, generation_id, conversation_id))
            return estado, response_id

    def obtener(self, generation_id, conversation_id):
        with closing(self.db.connect()) as con, con:
            return con.execute('SELECT generation_id,conversation_id,prompt_message_id,response_message_id,status,started_at,finished_at,error_type FROM generations WHERE generation_id=? AND conversation_id=?', (generation_id, conversation_id)).fetchone()

    def pendientes(self):
        with closing(self.db.connect()) as con, con:
            return con.execute("SELECT generation_id,conversation_id,started_at FROM generations WHERE status='generando'").fetchall()

    def estados_por_mensaje(self, conversation_id):
        """Estados visibles ligados a la respuesta o, si no existe, al prompt."""
        return {identificador: detalle[0] for identificador, detalle in
                self.detalles_por_mensaje(conversation_id).items()}

    def detalles_por_mensaje(self, conversation_id):
        """Carga una vez estado y categoría, también para registros históricos."""
        if not self.disponible():
            return {}
        with closing(self.db.connect()) as con:
            rows = con.execute("""SELECT COALESCE(response_message_id,prompt_message_id),status,error_type
                FROM generations WHERE conversation_id=?
                AND status IN ('cancelada','interrumpida','error')""", (conversation_id,)).fetchall()
        return {identificador: (estado, categoria) for identificador, estado, categoria in rows}

    def _recuperar_abandonadas(self):
        """Solo al adquirir por primera vez el bloqueo exclusivo de la base."""
        with closing(self.db.connect()) as con, con:
            con.execute('BEGIN IMMEDIATE')
            self._validar(con)
            if con.execute('PRAGMA foreign_key_check').fetchone() is not None:
                raise GenerationSchemaError('La base contiene referencias huérfanas; no se recuperaron generaciones.')
            con.execute("""UPDATE generations SET status='interrumpida',
                           finished_at=CURRENT_TIMESTAMP
                           WHERE status='generando'""")
