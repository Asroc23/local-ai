"""Cliente optativo de embeddings, sin interacción con el cliente de chat."""
import httpx
from backend.document_vectors import validar_vectores

NOMIC = 'text-embedding-nomic-embed-text-v1.5'


async def embeddings(base_url, modelo, textos, tipo='documento', timeout=30.0, transport=None):
    if tipo not in ('documento', 'consulta') or not textos or not all(isinstance(t, str) and t.strip() for t in textos):
        raise ValueError('Se requieren textos no vacíos y un tipo de embedding válido.')
    if len(textos) > 32:
        raise ValueError('El lote excede 32 textos.')
    prefijo = ('search_query: ' if tipo == 'consulta' else 'search_document: ') if modelo == NOMIC else ''
    async with httpx.AsyncClient(timeout=timeout, transport=transport) as cliente:
        respuesta = await cliente.post(base_url.rstrip('/') + '/embeddings',
                                      json={'model': modelo, 'input': [prefijo + t for t in textos]})
        respuesta.raise_for_status()
        datos = respuesta.json()
        if not isinstance(datos, dict) or datos.get('model') != modelo:
            raise ValueError('El servidor devolvió un modelo de embeddings distinto del solicitado.')
        return validar_vectores(datos, len(textos))
