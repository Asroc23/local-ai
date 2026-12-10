"""Preferencias de GUI: aisladas por QSettings y sin modificar el entorno."""
import ipaddress
import os
import re
from dataclasses import dataclass
from urllib.parse import urlsplit

LIMITES_DOCUMENTOS = {'max_documentos': 10, 'max_mb': 50, 'fragmento': 800,
                      'solapamiento': 120, 'candidatos': 8, 'presupuesto': 4000,
                      'contexto': 8192, 'reserva': 1024}


def validar_limites(valores):
    limites = {'max_documentos': (1, 100), 'max_mb': (1, 512), 'fragmento': (32, 4096),
               'solapamiento': (0, 4095), 'candidatos': (1, 64), 'presupuesto': (1, 1000000),
               'contexto': (256, 1000000), 'reserva': (1, 999999)}
    try:
        resultado = {k: int(valores[k]) for k in limites}
    except (KeyError, TypeError, ValueError):
        raise ValueError('Los límites documentales deben ser números enteros.') from None
    if any(not minimo <= resultado[k] <= maximo for k, (minimo, maximo) in limites.items()):
        raise ValueError('Un límite documental está fuera del rango permitido.')
    if resultado['solapamiento'] >= resultado['fragmento'] or resultado['reserva'] >= resultado['contexto']:
        raise ValueError('El solapamiento debe ser menor que el fragmento y la reserva menor que el contexto.')
    return resultado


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

    def cargar_documentos(self):
        from backend.document_embeddings import NOMIC
        return (self.settings.value('documentos/rag_activo', True, type=bool),
                self.settings.value('documentos/modelo', NOMIC, type=str))

    def cargar_limites_documentos(self):
        try:
            return validar_limites({k: self.settings.value('documentos/' + k, v) for k, v in LIMITES_DOCUMENTOS.items()})
        except ValueError:
            return LIMITES_DOCUMENTOS.copy()

    def guardar_limites_documentos(self, valores):
        for clave, valor in validar_limites(valores).items():
            self.settings.setValue('documentos/' + clave, valor)
        self.settings.sync()
        if self.settings.status() != self.settings.Status.NoError:
            raise RuntimeError('No se pudo guardar la configuración documental.')

    def guardar_documentos(self, activo, modelo):
        modelo = modelo.strip()
        if not modelo or any(ord(c) < 32 for c in modelo):
            raise ValueError('Introduce un modelo de embeddings válido.')
        self.settings.setValue('documentos/rag_activo', bool(activo))
        self.settings.setValue('documentos/modelo', modelo)
        self.settings.sync()
        if self.settings.status() != self.settings.Status.NoError:
            raise RuntimeError('No se pudo guardar la configuración documental.')
