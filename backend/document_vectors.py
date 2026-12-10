"""Validación de vectores y recuperación local sin dependencias externas."""
import math
import re
from collections import Counter


def validar_vectores(datos, cantidad, dimension=None):
    if not isinstance(datos, dict) or not isinstance(datos.get('data'), list):
        raise ValueError('Respuesta de embeddings inválida.')
    elementos = datos['data']
    if len(elementos) != cantidad or cantidad <= 0:
        raise ValueError('Cantidad de embeddings incompatible.')
    por_indice = {}
    for elemento in elementos:
        if not isinstance(elemento, dict) or not isinstance(elemento.get('index'), int) or isinstance(elemento['index'], bool):
            raise ValueError('Índice de embedding inválido.')
        i, vector = elemento['index'], elemento.get('embedding')
        if i in por_indice or i < 0 or i >= cantidad or not isinstance(vector, list) or not vector:
            raise ValueError('Embedding incompleto o duplicado.')
        try:
            valido = all(isinstance(v, (int, float)) and not isinstance(v, bool)
                         and math.isfinite(v) for v in vector)
        except OverflowError:
            valido = False
        if not valido:
            raise ValueError('El embedding contiene valores inválidos.')
        dimension = dimension or len(vector)
        if len(vector) != dimension:
            raise ValueError('Dimensión incompatible.')
        por_indice[i] = vector
    return [por_indice[i] for i in range(cantidad)]


def similitud_coseno(a, b):
    if len(a) != len(b) or not a:
        raise ValueError('Dimensiones incompatibles.')
    escala_a = max(abs(x) for x in a)
    escala_b = max(abs(x) for x in b)
    if not escala_a or not escala_b:
        return 0.0
    normal_a = [x / escala_a for x in a]
    normal_b = [x / escala_b for x in b]
    norma_a = math.sqrt(math.fsum(x*x for x in normal_a))
    norma_b = math.sqrt(math.fsum(x*x for x in normal_b))
    return math.fsum(x*y for x, y in zip(normal_a, normal_b)) / (norma_a * norma_b)


def terminos(texto):
    return re.findall(r'[^\W_]+', texto.casefold(), flags=re.UNICODE)


def recuperar_lexico(pregunta, fragmentos, limite=8, presupuesto=4000):
    """Recupera por coincidencia léxica, sin afirmar relevancia semántica."""
    consulta = Counter(terminos(pregunta))
    puntuados = []
    for f in fragmentos:
        cuenta = Counter(terminos(f.texto))
        puntos = sum(min(cuenta[t], n) for t, n in consulta.items())
        if puntos:
            puntuados.append((puntos, f))
    puntuados.sort(key=lambda par: (-par[0], par[1].posicion))
    seleccion, usados = [], 0
    for _, frag in puntuados:
        coste = (len(frag.texto.encode('utf-8')) + 2) // 3
        if usados + coste > presupuesto:
            continue
        if any(otro.pagina == frag.pagina and otro.inicio == frag.inicio for otro in seleccion):
            continue
        seleccion.append(frag)
        usados += coste
        if len(seleccion) >= limite:
            break
    return seleccion


def recuperar_hibrido(pregunta, candidatos, vector_consulta=None, limite=8, presupuesto=4000, cobertura=False, identidad=None):
    """Combina posiciones léxica y semántica con fusión recíproca de rangos.

    Cada candidato contiene documento_id, fragmento y vector opcional. Nunca
    compara vectores de dimensión distinta y devuelve la cobertura alcanzada.
    """
    if not 1 <= limite <= 64 or presupuesto < 1:
        raise ValueError('Límites de recuperación inválidos.')
    if vector_consulta is not None and identidad is None:
        raise ValueError('Se requiere la identidad del modelo y configuración de embeddings.')
    palabras = Counter(terminos(pregunta))
    lexico = []
    semantico = []
    for i, candidato in enumerate(candidatos):
        f = candidato['fragmento']
        cuenta = Counter(terminos(f.texto))
        puntaje = sum(min(cuenta[t], n) for t, n in palabras.items())
        if puntaje:
            lexico.append((puntaje, i))
        vector = candidato.get('vector')
        if vector_consulta is not None and vector is not None:
            if candidato.get('identidad') != identidad:
                raise ValueError('Identidad de embeddings incompatible.')
            score = similitud_coseno(vector_consulta, vector)
            if score > 0:
                semantico.append((score, i))
    puntuaciones = Counter()
    for lista in (lexico, semantico):
        for rango, (_, i) in enumerate(sorted(lista, key=lambda x: (-x[0], x[1])), 1):
            puntuaciones[i] += 1 / (60 + rango)
    # Las solicitudes de cobertura incluyen documentos sin coincidencia exacta.
    if cobertura:
        for i in range(len(candidatos)):
            puntuaciones[i] += 0.000001
    orden = sorted(puntuaciones, key=lambda i: (-puntuaciones[i], i))
    if cobertura:
        # Primero representar documentos distintos, y después el resto.
        primeros, restantes, vistos = [], [], set()
        for i in orden:
            doc = candidatos[i]['documento_id']
            if doc not in vistos:
                vistos.add(doc)
                primeros.append(i)
            else:
                restantes.append(i)
        orden = primeros + restantes
    seleccion, usados = [], 0
    for i in orden:
        cand = candidatos[i]
        f = cand['fragmento']
        coste = (len(f.texto.encode('utf-8')) + 2) // 3
        if usados + coste > presupuesto:
            continue
        if any(otro['documento_id'] == cand['documento_id']
               and otro['fragmento'].pagina == f.pagina
               and max(0, min(otro['fragmento'].fin, f.fin) - max(otro['fragmento'].inicio, f.inicio))
                   >= .8 * min(otro['fragmento'].fin - otro['fragmento'].inicio, f.fin - f.inicio)
               for otro in seleccion):
            continue
        seleccion.append(cand)
        usados += coste
        if len(seleccion) == limite:
            break
    docs = {c['documento_id'] for c in candidatos}
    return seleccion, {'tokens_estimados': usados, 'documentos_total': len(docs),
                       'documentos_cubiertos': len({c['documento_id'] for c in seleccion}),
                       'fragmentos_total': len(candidatos), 'fragmentos_incluidos': len(seleccion)}
