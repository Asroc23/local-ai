"""Configuración temporal explícita, cargada únicamente al construir el cliente."""
import math
import os
from dataclasses import dataclass, fields


@dataclass(frozen=True)
class TimeoutConfig:
    connect: float = 10.0
    write: float = 30.0
    pool: float = 10.0
    first_content: float = 120.0
    idle: float = 90.0
    finish: float = 15.0
    memory_total: float = 180.0
    summary_total: float = 180.0
    models_total: float = 30.0
    read: float = 90.0

    def __post_init__(self):
        for field in fields(self):
            valor = getattr(self, field.name)
            if isinstance(valor, bool) or not isinstance(valor, (int, float)) or not math.isfinite(valor) or not 0 < valor <= 86400:
                raise ValueError(f'LM_STUDIO_{field.name.upper()}_TIMEOUT debe ser un número finito entre 0 y 86400 segundos (sin incluir 0).')

    @classmethod
    def desde_entorno(cls, entorno=None):
        entorno = os.environ if entorno is None else entorno
        valores = {}
        for field in fields(cls):
            nombre = f'LM_STUDIO_{field.name.upper()}_TIMEOUT'
            if nombre in entorno:
                try:
                    valores[field.name] = float(entorno[nombre])
                except (TypeError, ValueError) as exc:
                    raise ValueError(f'{nombre} debe ser un número finito positivo en segundos.') from exc
        return cls(**valores)
