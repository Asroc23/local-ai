
import hashlib
import json
from contextlib import closing

from backend.document_chunks import extraer_pdf, fragmentar
from backend.document_embeddings import embeddings, NOMIC
from backend.document_index import crear_indice, guardar_indice, leer_fragmentos
from backend.document_vectors import recuperar_hibrido


def formatear_fuentes(seleccion):
    fuentes = []
    partes = []
    for indice, candidato in enumerate(seleccion, 1):
        fragmento = candidato['fragmento']
        identificador = f'F{indice}'
        fuentes.append({'id': identificador, 'nombre': candidato['nombre'], 'pagina': fragmento.pagina})
        partes.append(f"[{identificador}] [Fuente: {candidato['nombre']}, página {fragmento.pagina}, "
                      f"caracteres {fragmento.inicio}-{fragmento.fin}]\n{fragmento.texto}")
    return '\n\n'.join(partes), fuentes

# ==========================================
# SERVICIO DE DOCUMENTOS
# ==========================================


class DocumentService:

    async def recuperar_contexto_semantico(self, db, conversation_id, pregunta, base_url,
                                          modelo=NOMIC, cancelar=lambda: False,
                                          cliente_embeddings=None, presupuesto=None):
        """Recuperación híbrida; los índices sin vector siguen siendo utilizables."""
        if cliente_embeddings is None:
            cliente_embeddings = embeddings
        configuracion = self._configuracion()
        presupuesto = self.presupuesto_actual if presupuesto is None else presupuesto
        lexico = self.recuperar_contexto(db, conversation_id, pregunta, cancelar)
        if not self.documentos:
            return lexico, False
        candidatos = []
        try:
            for documento in list(self.documentos):
                if cancelar():
                    raise InterruptedError('Operación cancelada.')
                sha = hashlib.sha256()
                with open(documento['ruta'], 'rb') as archivo:
                    for bloque in iter(lambda: archivo.read(1024 * 1024), b''):
                        if cancelar():
                            raise InterruptedError('Operación cancelada.')
                        sha.update(bloque)
                digest = sha.hexdigest()
                with closing(db.connect()) as con:
                    fila = con.execute('SELECT id, dimension FROM rag_documents WHERE conversation_id=? AND sha256=? AND modelo=? AND configuracion=?',
                                       (conversation_id, digest, modelo, configuracion)).fetchone()
                if fila is None:
                    extraido = extraer_pdf(documento['ruta'], max_bytes=self.limites['max_mb'] * 1024 * 1024, cancelar=cancelar)
                    if extraido.sha256 != digest:
                        raise ValueError('El documento cambió durante su procesamiento.')
                    partes = fragmentar(extraido.paginas, objetivo=self.limites['fragmento'], solapamiento=self.limites['solapamiento'], cancelar=cancelar)
                    vectores = []
                    for inicio in range(0, len(partes), 32):
                        if cancelar():
                            raise InterruptedError('Operación cancelada.')
                        lote = await cliente_embeddings(base_url, modelo, [f.texto for f in partes[inicio:inicio+32]])
                        if any(len(vector) != 768 for vector in lote) or len(lote) != len(partes[inicio:inicio+32]):
                            raise ValueError('Dimensión de embeddings incompatible.')
                        vectores.extend(lote)
                    if cancelar():
                        raise InterruptedError('Operación cancelada.')
                    doc_id, _ = guardar_indice(db, conversation_id, extraido, partes, modelo, configuracion, vectores)
                else:
                    doc_id, dimension = fila
                    if dimension != 768:
                        raise ValueError('Dimensión de índice incompatible.')
                partes = leer_fragmentos(db, conversation_id, doc_id)
                with closing(db.connect()) as con:
                    vectores = con.execute('SELECT vector FROM rag_chunks WHERE document_id=? ORDER BY posicion', (doc_id,)).fetchall()
                if len(vectores) != len(partes):
                    raise ValueError('Índice documental incompleto.')
                for parte, (vector,) in zip(partes, vectores):
                    candidatos.append({'documento_id': doc_id, 'nombre': documento['nombre'], 'fragmento': parte,
                                       'vector': json.loads(vector), 'identidad': (modelo, configuracion)})
            vector = await cliente_embeddings(base_url, modelo, [pregunta], tipo='consulta')
            if len(vector) != 1 or len(vector[0]) != 768:
                raise ValueError('Dimensión de consulta incompatible.')
            if cancelar():
                raise InterruptedError('Operación cancelada.')
            seleccion, _ = recuperar_hibrido(pregunta, candidatos, vector[0], limite=self.limites['candidatos'],
                                             presupuesto=presupuesto, identidad=(modelo, configuracion))
            contexto, self.ultimas_fuentes = formatear_fuentes(seleccion)
            return contexto, False
        except InterruptedError:
            raise
        except Exception:
            return lexico, True

    def recuperar_contexto(self, db, conversation_id, pregunta, cancelar=lambda: False):
        """Indexa por contenido y recupera únicamente documentos del chat activo."""
        documentos = list(self.documentos)
        if not documentos:
            return ''
        crear_indice(db)
        configuracion = self._configuracion()
        candidatos = []
        for documento in documentos:
            if cancelar():
                raise InterruptedError('Operación cancelada.')
            sha = hashlib.sha256()
            with open(documento['ruta'], 'rb') as archivo:
                while True:
                    if cancelar():
                        raise InterruptedError('Operación cancelada.')
                    bloque = archivo.read(1024 * 1024)
                    if not bloque:
                        break
                    sha.update(bloque)
            with closing(db.connect()) as con:
                fila = con.execute(
                    'SELECT id FROM rag_documents WHERE conversation_id=? AND sha256=? AND modelo=? AND configuracion=?',
                    (conversation_id, sha.hexdigest(), 'lexico', configuracion)).fetchone()
            if fila:
                doc_id = fila[0]
            else:
                extraido = extraer_pdf(documento['ruta'], max_bytes=self.limites['max_mb'] * 1024 * 1024, cancelar=cancelar)
                if extraido.sha256 != sha.hexdigest():
                    raise ValueError('El documento cambió durante su procesamiento.')
                partes = fragmentar(extraido.paginas, objetivo=self.limites['fragmento'], solapamiento=self.limites['solapamiento'], cancelar=cancelar)
                if cancelar():
                    raise InterruptedError('Operación cancelada.')
                doc_id, _ = guardar_indice(db, conversation_id, extraido, partes, 'lexico', configuracion)
            for parte in leer_fragmentos(db, conversation_id, doc_id):
                candidatos.append({'documento_id': doc_id, 'nombre': documento['nombre'], 'fragmento': parte})
        if cancelar():
            raise InterruptedError('Operación cancelada.')
        seleccion, _ = recuperar_hibrido(pregunta, candidatos, limite=self.limites['candidatos'], presupuesto=self.presupuesto_actual)
        contexto, self.ultimas_fuentes = formatear_fuentes(seleccion)
        return contexto

    def __init__(self):

        # Documentos disponibles en la conversación actual.
        self.documentos = []
        self.ultimas_fuentes = []
        from gui.config_service import LIMITES_DOCUMENTOS
        self.limites = LIMITES_DOCUMENTOS.copy()
        self.presupuesto_actual = self.limites['presupuesto']

    def _configuracion(self):
        objetivo, solape = self.limites['fragmento'], self.limites['solapamiento']
        return 'fragmentos-v1' if (objetivo, solape) == (800, 120) else f'fragmentos-v1-{objetivo}-{solape}'

    # ==========================================
    # GUARDAR DOCUMENTO
    # ==========================================

    def guardar(
        self,
        nombre,
        texto,
        ruta
    ):

        # Evitar registrar dos veces la misma ruta.
        for documento in self.documentos:

            if documento["ruta"] == ruta:

                documento["nombre"] = nombre
                documento["texto"] = texto

                return

        self.documentos.append({
            "nombre": nombre,
            "texto": texto,
            "ruta": ruta
        })

    # ==========================================
    # COMPROBAR SI HAY DOCUMENTOS
    # ==========================================

    def tiene_documento(self):

        return bool(self.documentos)

    # ==========================================
    # OBTENER DOCUMENTOS
    # ==========================================

    def obtener(self):

        # Mantener compatibilidad con código que espera
        # un solo documento.
        if len(self.documentos) == 1:
            return self.documentos[0].copy()

        # Devolver una lista cuando hay varios.
        return [
            documento.copy()
            for documento in self.documentos
        ]

    # ==========================================
    # OBTENER CONTEXTO
    # ==========================================

    def obtener_contexto(
        self,
        limite=None
    ):

        if not self.documentos:
            return ""

        partes = []
        caracteres_usados = 0

        for documento in self.documentos:

            nombre = documento["nombre"]
            texto = documento["texto"]

            encabezado = (
                f"\n\n=== DOCUMENTO: {nombre} ===\n\n"
            )

            # Respetar el límite combinado de caracteres.
            if limite is not None:

                disponibles = (
                    limite - caracteres_usados
                    - len(encabezado)
                )

                if disponibles <= 0:
                    break

                texto = texto[:disponibles]

            parte = encabezado + texto

            partes.append(parte)
            caracteres_usados += len(parte)

            if (
                limite is not None
                and caracteres_usados >= limite
            ):
                break

        return "".join(partes).strip()

    # ==========================================
    # PREPARAR CONTEXTO DE LOS DOCUMENTOS
    # ==========================================

    def preparar_contexto(self, limite=12000):

        if not self.documentos:
            return ""

        contexto = self.obtener_contexto(limite)

        if not contexto:
            return ""

        return (
            "DOCUMENTOS ADJUNTOS A ESTA CONVERSACIÓN:\n"
            "Cada sección identifica el archivo del que "
            "procede su contenido.\n"
            "Utiliza los documentos pertinentes para "
            "responder y distingue sus fuentes.\n\n"
            + contexto
        )

    # ==========================================
    # LIMPIAR DOCUMENTOS
    # ==========================================

    def limpiar(self):

        self.documentos.clear()
