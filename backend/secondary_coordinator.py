"""Cola serial en memoria; el propietario inicia y termina cada operación.

La cola no ejecuta hilos ni promete conservar trabajo después del cierre.
"""
from collections import deque
from dataclasses import dataclass, field
from threading import RLock


@dataclass(frozen=True)
class Trabajo:
    tipo: str
    generacion_id: str
    conversation_id: int
    datos: object = field(default=None, repr=False)


class Coordinador:
    """Una operación activa; las principales pendientes tienen prioridad."""

    def __init__(self, max_secundarias=128):
        if max_secundarias < 1:
            raise ValueError('La capacidad debe ser positiva.')
        self._lock = RLock()
        self._principales = deque()
        self._secundarias = deque()
        self._activa = None
        self._cerrando = False
        self._max_secundarias = max_secundarias

    def agregar(self, trabajo):
        if trabajo.tipo not in ('principal', 'memoria', 'resumen'):
            raise ValueError('Tipo de trabajo desconocido.')
        with self._lock:
            if self._cerrando:
                return False
            identidad = (trabajo.tipo, trabajo.generacion_id, trabajo.conversation_id)
            pendientes = list(self._principales) + list(self._secundarias)
            if self._activa is not None:
                pendientes.append(self._activa)
            if any((t.tipo, t.generacion_id, t.conversation_id) == identidad for t in pendientes):
                return False
            if trabajo.tipo == 'principal':
                self._principales.append(trabajo)
            else:
                if len(self._secundarias) >= self._max_secundarias:
                    return False
                self._secundarias.append(trabajo)
            return True

    def ocupado(self):
        """Indica si hay algún trabajo activo o pendiente."""
        with self._lock:
            return bool(self._activa or self._principales or self._secundarias)

    def siguiente(self):
        with self._lock:
            if self._cerrando or self._activa is not None:
                return None
            cola = self._principales if self._principales else self._secundarias
            if not cola:
                return None
            self._activa = cola.popleft()
            return self._activa

    def terminar(self, trabajo):
        with self._lock:
            if self._activa is not trabajo:
                return False
            self._activa = None
            return True

    def cancelar_pendiente(self, generacion_id, conversation_id):
        with self._lock:
            for trabajo in self._principales:
                if (trabajo.generacion_id, trabajo.conversation_id) == (generacion_id, conversation_id):
                    self._principales.remove(trabajo)
                    return trabajo
            return None

    def descartar_conversacion(self, conversation_id):
        """Retorna los pendientes descartados; el activo requiere validación al persistir."""
        with self._lock:
            descartados = tuple(t for t in (*self._principales, *self._secundarias)
                                if t.conversation_id == conversation_id)
            self._principales = deque(t for t in self._principales if t.conversation_id != conversation_id)
            self._secundarias = deque(t for t in self._secundarias if t.conversation_id != conversation_id)
            return descartados

    def cerrar(self):
        """Retorna pendientes descartados y trabajo activo, que debe terminar realmente."""
        with self._lock:
            self._cerrando = True
            descartados = tuple(self._principales) + tuple(self._secundarias)
            self._principales.clear()
            self._secundarias.clear()
            return descartados, self._activa
