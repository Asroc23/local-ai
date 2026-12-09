"""Mediciones opcionales por generación; nunca registra texto de usuario."""
import logging
import os
import threading
import time
from contextlib import contextmanager

_LOG = logging.getLogger("local_ai.performance")
_LOCK = threading.RLock()
_SESIONES = {}


def iniciar(generacion_id):
    try:
        if os.environ.get("LOCAL_AI_PERF", "").strip().lower() not in ("1", "true", "yes", "on"):
            return
        with _LOCK:
            _SESIONES[generacion_id] = {"envio": time.perf_counter(), "marcas": {}, "medidas": {}}
    except Exception:
        pass


def marca(generacion_id, nombre):
    try:
        with _LOCK:
            sesion = _SESIONES.get(generacion_id)
            if sesion is not None:
                sesion["marcas"][nombre] = time.perf_counter()
    except Exception:
        pass


def fragmento(generacion_id, caracteres):
    try:
        with _LOCK:
            sesion = _SESIONES.get(generacion_id)
            if sesion is None:
                return
            ahora = time.perf_counter()
            sesion["marcas"].setdefault("primer_fragmento", ahora)
            sesion["marcas"]["ultimo_fragmento"] = ahora
            medidas = sesion["medidas"]
            medidas["caracteres"] = medidas.get("caracteres", 0) + caracteres
    except Exception:
        pass


def valor(generacion_id, nombre, cantidad):
    try:
        with _LOCK:
            sesion = _SESIONES.get(generacion_id)
            if sesion is not None:
                sesion["medidas"][nombre] = cantidad
    except Exception:
        pass


@contextmanager
def medir(generacion_id, nombre):
    inicio = None
    try:
        with _LOCK:
            if generacion_id in _SESIONES:
                inicio = time.perf_counter()
    except Exception:
        pass
    try:
        yield
    finally:
        if inicio is not None:
            try:
                duracion = (time.perf_counter() - inicio) * 1000
                with _LOCK:
                    sesion = _SESIONES.get(generacion_id)
                    if sesion is not None:
                        medidas = sesion["medidas"]
                        medidas[nombre] = medidas.get(nombre, 0.0) + duracion
            except Exception:
                pass


def emitir(generacion_id, estado):
    """Emite una sola vez; los valores son únicamente contadores y tiempos."""
    try:
        with _LOCK:
            sesion = _SESIONES.pop(generacion_id, None)
        if sesion is None:
            return
        marcas = sesion["marcas"]
        envio = sesion["envio"]
        medidas = sesion["medidas"].copy()
        for nombre in ("inicio_worker", "inicio_recepcion", "primer_fragmento", "ultimo_fragmento", "fin_recepcion", "persistencia", "finalizacion_visual", "puntos_ocultos", "escritura_habilitada", "envio_disponible", "inicio_memoria", "fin_memoria", "inicio_resumen", "fin_resumen", "fin_worker", "fin_worker_memoria", "fin_worker_resumen", "primer_ajuste"):
            if nombre in marcas:
                medidas[nombre + "_desde_envio_ms"] = (marcas[nombre] - envio) * 1000
        for nombre, inicio, fin in (
            ("recepcion_ms", "inicio_recepcion", "fin_recepcion"),
            ("entre_fragmentos_ms", "primer_fragmento", "ultimo_fragmento"),
            ("worker_ms", "inicio_worker", "fin_worker"),
            ("persistencia_a_escritura_ms", "persistencia", "escritura_habilitada"),
            ("persistencia_a_finalizacion_visual_ms", "persistencia", "finalizacion_visual"),
            ("persistencia_a_envio_disponible_ms", "persistencia", "envio_disponible"),
        ):
            if inicio in marcas and fin in marcas:
                medidas[nombre] = (marcas[fin] - marcas[inicio]) * 1000
        if "inicio_worker" in marcas:
            medidas["espera_solicitud_ms"] = (marcas["inicio_worker"] - envio) * 1000
        campos = " ".join(f"{clave}={valor:.3f}" if isinstance(valor, float) else f"{clave}={valor}"
                          for clave, valor in sorted(medidas.items()))
        _LOG.warning("LOCAL_AI_PERF generacion=%s estado=%s %s", generacion_id, estado, campos)
    except Exception:
        pass
