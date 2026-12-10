"""Preferencias de GUI: aisladas por QSettings y sin modificar el entorno."""
import ipaddress
import os
import re
from dataclasses import dataclass
from urllib.parse import urlsplit


@dataclass(frozen=True)
class Conexion:
    host: str
    puerto: int
    modelo: str

    @property
    def url(self):
        host = f'[{self.host}]' if ':' in self.host and not self.host.startswith('[') else self.host
        return f'http://{host}:{self.puerto}/v1'


def validar(host, puerto, modelo):
    host, modelo = host.strip(), modelo.strip()
    if not host or len(host) > 253 or any(c in host for c in '/?#@\\ '):
        raise ValueError('Introduce un host válido sin protocolo ni ruta.')
    if host.startswith('[') and host.endswith(']'):
        host = host[1:-1]
    try:
        ipaddress.ip_address(host)
    except ValueError:
        if not re.fullmatch(r'(?=.{1,253}$)(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*', host):
            raise ValueError('Introduce una dirección IP o un nombre de servidor válido.')
        if re.fullmatch(r'[0-9.]+', host):
            raise ValueError('La dirección IP no es válida.')
    try:
        puerto = int(str(puerto).strip())
    except ValueError:
        raise ValueError('El puerto debe ser un número entre 1 y 65535.') from None
    if not 1 <= puerto <= 65535:
        raise ValueError('El puerto debe estar entre 1 y 65535.')
    if not modelo or any(ord(c) < 32 for c in modelo):
        raise ValueError('Selecciona o escribe un identificador de modelo válido.')
    return Conexion(host, puerto, modelo)


class ConfigService:
    def __init__(self, settings, client):
        self.settings = settings
        self.client = client
        self.override = os.getenv('LOCAL_AI_CONFIG_OVERRIDE') == '1'
        self._config_sesion = None
        url = urlsplit(getattr(client, 'base_url', 'http://127.0.0.1:1234/v1'))
        self.defaults = validar(url.hostname or '127.0.0.1', url.port or 1234,
                               getattr(client, 'model', 'google/gemma-3-4b'))

    def cargar(self):
        if self.override:
            return self._config_sesion or self.defaults
        try:
            return validar(self.settings.value('conexion/host', self.defaults.host),
                           self.settings.value('conexion/puerto', self.defaults.puerto),
                           self.settings.value('conexion/modelo', self.defaults.modelo))
        except ValueError:
            return self.defaults

    def guardar(self, config):
        self.settings.setValue('conexion/host', config.host)
        self.settings.setValue('conexion/puerto', config.puerto)
        self.settings.setValue('conexion/modelo', config.modelo)
        self.settings.sync()
        if self.settings.status() != self.settings.Status.NoError:
            raise RuntimeError('No se pudo guardar la configuración.')
        if self.override:
            self._config_sesion = config

    def aplicar(self, config):
        self.client.base_url = config.url
        self.client.model = config.modelo
