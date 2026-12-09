"""Errores de LM Studio sin carga de configuración al importar."""

MENSAJES_TIMEOUT = {
    'timeout_connect': 'Tiempo de conexión agotado.',
    'timeout_write': 'Se agotó el tiempo de envío de la solicitud.',
    'timeout_pool': 'No se obtuvo una conexión disponible a tiempo.',
    'timeout_first_content': 'El modelo no comenzó a responder dentro del tiempo configurado.',
    'timeout_idle': 'La recepción dejó de avanzar. Se agotó el tiempo de espera.',
    'timeout_finish': 'La transmisión no finalizó dentro del tiempo configurado.',
    'timeout_read': 'Se agotó el tiempo de lectura de la conexión.',
    'timeout_total': 'Se agotó el tiempo máximo de la operación.',
}


class LMStudioError(Exception):
    """Error controlado relacionado con LM Studio."""


class LMStudioProtocolError(LMStudioError):
    """Respuesta SSE que incumple el contrato de recepción."""

    categoria = 'protocolo_sse'


class LMStudioTimeout(LMStudioError):
    """Timeout clasificado sin datos de mensajes ni cabeceras."""

    def __init__(self, categoria, etapa, limite, transcurrido):
        self.categoria = categoria
        self.etapa = etapa
        self.limite = limite
        self.transcurrido = transcurrido
        self.fallo_limpieza = None
        super().__init__(f'Tiempo de espera agotado ({categoria}, {etapa}; límite {limite:g} s).')

    def __str__(self):
        texto = super().__str__()
        if self.fallo_limpieza:
            texto += f' Falló además el cierre de recursos ({self.fallo_limpieza}).'
        return texto
