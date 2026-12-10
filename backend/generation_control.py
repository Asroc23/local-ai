"""Estado interno de recepción y resultado de una generación."""
import threading
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Optional


CONTROL_ACTUAL = ContextVar("control_recepcion", default=None)


@dataclass(frozen=True)
class ResultadoGeneracion:
    generacion_id: str
    conversation_id: object
    estado: str  # completa, cancelada o error
    texto: str
    error: Optional[str] = None
    incidencia_limpieza: Optional[str] = None
    error_persistencia: Optional[str] = None
    error_procesamiento: Optional[str] = None
    categoria_error: Optional[str] = None
    etapa_procesamiento: Optional[str] = None
    persistida: Optional[bool] = None


class ControlRecepcion:
    """Sincroniza la solicitud externa con el bucle propietario del worker."""

    def __init__(self, generacion_id, conversation_id, al_confirmar=None, al_persistir=None):
        self.generacion_id = generacion_id
        self.conversation_id = conversation_id
        self._lock = threading.Lock()
        self._loop = None
        self._tarea = None
        self._solicitada = False
        self._cancelada = False
        self._confirmada = False
        self._error_confirmado = False
        self._persistida = False
        self._cerrada = False
        self._al_confirmar = al_confirmar
        self._al_persistir = al_persistir
        self._incidencia_limpieza = None

    def solicitar(self, generacion_id, conversation_id):
        with self._lock:
            if (generacion_id, conversation_id) != (self.generacion_id, self.conversation_id):
                return False
            if self._cerrada or self._confirmada or self._error_confirmado or self._solicitada:
                return False
            loop = self._loop
            if loop is not None and (loop.is_closed() or self._tarea.done()):
                return False
            self._solicitada = True
            if loop is not None:
                try:
                    loop.call_soon_threadsafe(self._aplicar)
                except RuntimeError:
                    # Un bucle que ya se está cerrando no debe recibir trabajo.
                    return False
            return True

    def publicar(self, loop, tarea):
        """Solo el hilo del bucle publica la tarea y aplica solicitudes previas."""
        with self._lock:
            if self._cerrada:
                return
            self._loop = loop
            self._tarea = tarea
            pendiente = self._solicitada
        if pendiente:
            self._aplicar()

    def _aplicar(self):
        """La decisión se ejecuta exclusivamente en el hilo propietario."""
        with self._lock:
            if self._cerrada or self._confirmada or self._error_confirmado or self._cancelada:
                return
            tarea = self._tarea
            if tarea is None or tarea.done():
                return
            self._cancelada = True
            tarea.cancel()

    def confirmar_recepcion(self):
        """Confirma el final válido en el hilo que consume el flujo."""
        callback = None
        with self._lock:
            if not self._cerrada and not self._cancelada and not self._error_confirmado and not self._confirmada:
                self._confirmada = True
                callback = self._al_confirmar
                # A partir de aquí la referencia cancelable ya no cubre
                # persistencia ni procesamiento posterior.
                self._loop = None
                self._tarea = None
        if callback is not None:
            callback(self.generacion_id, self.conversation_id)

    def confirmar_error(self):
        """Reserva un timeout en el bucle propietario antes de cerrar recursos."""
        with self._lock:
            if self._cerrada or self._confirmada or self._cancelada:
                return False
            self._error_confirmado = True
            self._loop = None
            self._tarea = None
            return True

    @property
    def cancelada(self):
        with self._lock:
            return self._cancelada

    @property
    def solicitada(self):
        with self._lock:
            return self._solicitada

    def registrar_incidencia_limpieza(self, tipo):
        with self._lock:
            self._incidencia_limpieza = tipo

    @property
    def incidencia_limpieza(self):
        with self._lock:
            return self._incidencia_limpieza

    @property
    def confirmada(self):
        with self._lock:
            return self._confirmada

    def marcar_persistida(self):
        callback = None
        with self._lock:
            if not self._persistida:
                self._persistida = True
                callback = self._al_persistir
        if callback is not None:
            callback(self.generacion_id, self.conversation_id)

    @property
    def persistida(self):
        with self._lock:
            return self._persistida

    def cerrar(self):
        with self._lock:
            self._cerrada = True
            self._loop = None
            self._tarea = None
            self._al_confirmar = None
