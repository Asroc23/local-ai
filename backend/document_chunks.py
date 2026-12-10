"""Extracción y fragmentación documental, sin efectos sobre la base principal."""
from dataclasses import dataclass
import hashlib
from pathlib import Path
import re

from pypdf import PdfReader
from pypdf.errors import PdfReadError


@dataclass(frozen=True)
class Pagina:
    numero: int
    texto: str


@dataclass(frozen=True)
class Fragmento:
    pagina: int
    posicion: int
    inicio: int
    fin: int
    texto: str


@dataclass(frozen=True)
class DocumentoExtraido:
    nombre: str
    sha256: str
    tamano: int
    paginas: tuple


def extraer_pdf(ruta, max_bytes=50 * 1024 * 1024, cancelar=None):
    ruta = Path(ruta)
    if ruta.suffix.lower() != '.pdf' or not ruta.is_file():
        raise ValueError('Selecciona un archivo PDF válido.')
    tamano = ruta.stat().st_size
    if tamano <= 0 or tamano > max_bytes:
        raise ValueError('El PDF está vacío o excede el tamaño permitido.')
    sha = hashlib.sha256()
    try:
        with ruta.open('rb') as archivo:
            while True:
                if cancelar and cancelar():
                    raise InterruptedError('Operación cancelada.')
                bloque = archivo.read(1024 * 1024)
                if not bloque:
                    break
                sha.update(bloque)
            archivo.seek(0)
            lector = PdfReader(archivo)
            if lector.is_encrypted:
                raise ValueError('El PDF está protegido y no puede procesarse.')
            paginas = []
            for numero, pagina in enumerate(lector.pages, 1):
                if cancelar and cancelar():
                    raise InterruptedError('Operación cancelada.')
                paginas.append(Pagina(numero, pagina.extract_text() or ''))
    except InterruptedError:
        raise
    except (PdfReadError, OSError, EOFError) as exc:
        raise ValueError('No se pudo leer el PDF; puede estar dañado.') from exc
    if not any(p.texto.strip() for p in paginas):
        raise ValueError('El PDF no contiene texto extraíble; puede requerir OCR.')
    return DocumentoExtraido(ruta.name, sha.hexdigest(), tamano, tuple(paginas))


def fragmentar(paginas, objetivo=800, solapamiento=120, cancelar=None):
    """Aproxima tokens con tres bytes UTF-8; offsets son de la página original."""
    if not 32 <= objetivo <= 4096 or not 0 <= solapamiento < objetivo:
        raise ValueError('Tamaño o solapamiento de fragmento inválido.')
    limite = objetivo * 3
    solape = solapamiento * 3
    resultado = []
    for pagina in paginas:
        texto = pagina.texto
        inicio = 0
        while inicio < len(texto):
            if cancelar and cancelar():
                raise InterruptedError('Operación cancelada.')
            # Una cuenta por bytes permite no subestimar caracteres multibyte.
            fin = inicio
            usados = 0
            while fin < len(texto):
                n = len(texto[fin].encode('utf-8'))
                if usados + n > limite:
                    break
                usados += n
                fin += 1
            if fin < len(texto):
                corte = texto.rfind('\n\n', inicio + max(1, (fin-inicio)//2), fin)
                if corte > inicio:
                    fin = corte + 2
            if fin <= inicio:
                fin = inicio + 1
            contenido = texto[inicio:fin]
            if contenido.strip():
                resultado.append(Fragmento(pagina.numero, len(resultado), inicio, fin, contenido))
            if fin == len(texto):
                break
            siguiente = fin
            bytes_solape = 0
            while siguiente > inicio + 1:
                n = len(texto[siguiente-1].encode('utf-8'))
                if bytes_solape + n > solape:
                    break
                bytes_solape += n
                siguiente -= 1
            inicio = siguiente
    return resultado
