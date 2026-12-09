import asyncio
import json
import os
from contextlib import AsyncExitStack, aclosing

import httpx
from dotenv import load_dotenv

from backend.generation_control import CONTROL_ACTUAL
from backend.lmstudio_errors import LMStudioError, LMStudioProtocolError, LMStudioTimeout
from backend.timeout_config import TimeoutConfig


load_dotenv()


class LMStudioClient:
    def __init__(self, timeout_config=None):
        host = os.getenv('LM_STUDIO_HOST', '127.0.0.1')
        port = os.getenv('LM_STUDIO_PORT', '1234')
        self.model = os.getenv('LM_STUDIO_MODEL', 'google/gemma-3-4b')
        self.base_url = f'http://{host}:{port}/v1'
        self.last_usage = None
        self._timeout_config = timeout_config if timeout_config is not None else TimeoutConfig.desde_entorno()

    @property
    def timeouts(self):
        # Compatibilidad con clientes simulados construidos mediante __new__.
        return getattr(self, '_timeout_config', TimeoutConfig())

    def _transporte(self, streaming):
        cfg = self.timeouts
        return httpx.Timeout(connect=cfg.connect, write=cfg.write, pool=cfg.pool,
                             read=None if streaming else cfg.read)

    @staticmethod
    def _reservar_timeout(error):
        control = CONTROL_ACTUAL.get()
        if control is not None and not control.confirmar_error():
            # Si Stop ya fue aplicado, su decisión conserva precedencia.
            if not control.confirmada:
                raise asyncio.CancelledError() from error
        raise error

    def _timeout_httpx(self, exc, etapa, inicio):
        cfg = self.timeouts
        tipos = ((httpx.ConnectTimeout, 'timeout_connect', cfg.connect),
                 (httpx.WriteTimeout, 'timeout_write', cfg.write),
                 (httpx.PoolTimeout, 'timeout_pool', cfg.pool),
                 (httpx.ReadTimeout, 'timeout_read', cfg.read))
        for tipo, categoria, limite in tipos:
            if isinstance(exc, tipo):
                error = LMStudioTimeout(categoria, etapa, limite, asyncio.get_running_loop().time()-inicio)
                try:
                    self._reservar_timeout(error)
                except LMStudioTimeout as confirmado:
                    raise confirmado from exc
        raise exc

    async def _esperar(self, awaitable, vencimiento, categoria, etapa, limite, inicio):
        loop = asyncio.get_running_loop()
        if loop.time() >= vencimiento:
            cerrar = getattr(awaitable, 'close', None)
            if cerrar is not None:
                cerrar()
            self._reservar_timeout(LMStudioTimeout(categoria, etapa, limite, loop.time()-(vencimiento-limite)))
        alcance = asyncio.timeout_at(vencimiento)
        try:
            async with alcance:
                try:
                    resultado = await awaitable
                except httpx.TimeoutException as exc:
                    self._timeout_httpx(exc, etapa, inicio)
        except TimeoutError as exc:
            if not alcance.expired() or not isinstance(exc.__cause__, asyncio.CancelledError):
                raise
            error = LMStudioTimeout(categoria, etapa, limite, loop.time()-(vencimiento-limite))
            try:
                self._reservar_timeout(error)
            except LMStudioTimeout as confirmado:
                raise confirmado from exc
        # Un transporte simulado puede completar lecturas sin ceder al bucle.
        if loop.time() >= vencimiento:
            self._reservar_timeout(LMStudioTimeout(categoria, etapa, limite, loop.time()-(vencimiento-limite)))
        return resultado

    @staticmethod
    async def _cerrar(stack, principal):
        try:
            await stack.aclose()
        except BaseException as exc:
            control = CONTROL_ACTUAL.get()
            if isinstance(principal, (LMStudioTimeout, LMStudioProtocolError)) and isinstance(exc, (KeyboardInterrupt, asyncio.CancelledError)):
                incidencia = type(exc).__name__
                if control is not None:
                    control.registrar_incidencia_limpieza(incidencia)
                if isinstance(principal, LMStudioTimeout):
                    principal.fallo_limpieza = incidencia
                else:
                    principal._local_ai_incidencia_limpieza = incidencia
                principal.add_note('También falló el cierre de recursos: ' + incidencia)
                return
            if isinstance(exc, (KeyboardInterrupt, asyncio.CancelledError)) and control is not None and control.confirmada and principal is None:
                control.registrar_incidencia_limpieza(type(exc).__name__)
                return
            if not isinstance(exc, Exception):
                raise
            incidencia = type(exc).__name__
            if control is not None:
                control.registrar_incidencia_limpieza(incidencia)
            if isinstance(principal, LMStudioTimeout):
                principal.fallo_limpieza = incidencia
                principal.add_note('También falló el cierre de recursos: ' + incidencia)
            elif control is not None and control.confirmada and principal is None:
                # La recepción ya terminó; permitir que el controlador persista.
                return
            elif control is not None and control.cancelada and isinstance(principal, asyncio.CancelledError):
                # Reanudar la propagación de CancelledError desde el finally.
                return
            elif isinstance(principal, KeyboardInterrupt):
                principal._local_ai_incidencia_limpieza = incidencia
                return
            elif isinstance(principal, Exception):
                principal.add_note('También falló el cierre de recursos: ' + incidencia)
                try:
                    principal._local_ai_incidencia_limpieza = incidencia
                except Exception:
                    pass
            else:
                if isinstance(principal, asyncio.CancelledError):
                    try:
                        exc._local_ai_cancelacion_durante_cierre = True
                    except Exception:
                        pass
                raise

    async def _solicitud_normal(self, metodo, ruta, total, etapa, data=None):
        inicio = asyncio.get_running_loop().time()
        stack = AsyncExitStack()
        principal = None
        try:
            client = await self._esperar(stack.enter_async_context(httpx.AsyncClient()),
                                         inicio+total, 'timeout_total', etapa, total, inicio)
            kwargs = {'timeout': self._transporte(False)}
            if data is not None:
                kwargs['json'] = data
            llamada = client.get(ruta, **kwargs) if metodo == 'GET' else client.post(ruta, **kwargs)
            response = await self._esperar(llamada, inicio+total, 'timeout_total', etapa, total, inicio)
            response.raise_for_status()
            return response.json()
        except BaseException as exc:
            principal = exc
            raise
        finally:
            await self._cerrar(stack, principal)

    @staticmethod
    def _error_http(exc):
        if isinstance(exc, httpx.ConnectError):
            return LMStudioError('No se pudo conectar con LM Studio. Verifica que el servidor esté ejecutándose.')
        if isinstance(exc, httpx.HTTPStatusError):
            return LMStudioError(f'LM Studio respondió con un error HTTP ({exc.response.status_code}).')
        return LMStudioError('Error de comunicación con LM Studio.')

    async def get_models(self):
        token = CONTROL_ACTUAL.set(None)
        try:
            return await self._solicitud_normal('GET', f'{self.base_url}/models',
                                                self.timeouts.models_total, 'modelos')
        except (httpx.ConnectError, httpx.HTTPStatusError, httpx.RequestError) as exc:
            raise self._error_http(exc) from exc
        finally:
            CONTROL_ACTUAL.reset(token)

    async def chat(self, messages, temperature=0.7):
        data = {'model': self.model, 'messages': messages, 'temperature': temperature}
        # El cliente no puede confirmar o cancelar la recepción principal desde el resumen.
        token = CONTROL_ACTUAL.set(None)
        try:
            result = await self._solicitud_normal('POST', f'{self.base_url}/chat/completions',
                                                  self.timeouts.summary_total, 'resumen', data)
            self.last_usage = result.get('usage')
            choices = result.get('choices', [])
            return choices[0].get('message', {}).get('content', '') if choices else ''
        except (httpx.ConnectError, httpx.HTTPStatusError, httpx.RequestError) as exc:
            raise self._error_http(exc) from exc
        finally:
            CONTROL_ACTUAL.reset(token)

    async def chat_stream(self, messages, temperature=0.7):
        data = {'model': self.model, 'messages': messages, 'temperature': temperature,
                'stream': True, 'stream_options': {'include_usage': True}}
        self.last_usage = None
        cfg = self.timeouts
        loop = asyncio.get_running_loop()
        inicio = loop.time()
        primer_limite = inicio + cfg.first_content
        idle_limite = None
        fin_limite = None
        stack = AsyncExitStack()
        principal = None
        try:
            client = await self._esperar(stack.enter_async_context(httpx.AsyncClient()), primer_limite,
                                         'timeout_first_content', 'apertura_cliente', cfg.first_content, inicio)
            apertura = stack.enter_async_context(client.stream('POST', f'{self.base_url}/chat/completions',
                                                              json=data, timeout=self._transporte(True)))
            response = await self._esperar(apertura, primer_limite, 'timeout_first_content',
                                           'encabezados', cfg.first_content, inicio)
            response.raise_for_status()
            lineas = response.aiter_lines().__aiter__()
            await stack.enter_async_context(aclosing(lineas))
            motivo_final = False
            while True:
                # Cede también cuando el transporte produce eventos sin espera real.
                await asyncio.sleep(0)
                plazos = []
                if fin_limite is not None:
                    plazos.append((fin_limite, 0, 'timeout_finish', 'finalizacion', cfg.finish))
                if idle_limite is not None:
                    plazos.append((idle_limite, 1, 'timeout_idle', 'contenido', cfg.idle))
                else:
                    plazos.append((primer_limite, 1, 'timeout_first_content', 'primer_contenido', cfg.first_content))
                vencimiento, _, categoria, etapa, limite = min(plazos)
                try:
                    line = await self._esperar(anext(lineas), vencimiento, categoria, etapa, limite, inicio)
                except StopAsyncIteration:
                    if not motivo_final:
                        raise LMStudioProtocolError('El flujo SSE terminó antes de confirmar la respuesta.')
                    control = CONTROL_ACTUAL.get()
                    if control is not None:
                        control.confirmar_recepcion()
                    break
                if not line or not line.startswith('data:'):
                    continue
                data_line = line[5:]
                if data_line.startswith(' '):
                    data_line = data_line[1:]
                if not data_line:
                    continue
                if data_line == '[DONE]':
                    control = CONTROL_ACTUAL.get()
                    if control is not None:
                        control.confirmar_recepcion()
                    break
                try:
                    chunk = json.loads(data_line)
                except json.JSONDecodeError as exc:
                    raise LMStudioProtocolError('Evento SSE con JSON inválido.') from exc
                if not isinstance(chunk, dict):
                    raise LMStudioProtocolError('Evento SSE con estructura inválida.')
                if chunk.get('error') is not None:
                    raise LMStudioError('El servidor devolvió un error en el flujo SSE.')
                usage = chunk.get('usage')
                if usage:
                    self.last_usage = usage
                choices = chunk.get('choices', [])
                if not isinstance(choices, list):
                    raise LMStudioProtocolError('Evento SSE con opciones inválidas.')
                if not choices:
                    continue
                if not isinstance(choices[0], dict):
                    raise LMStudioProtocolError('Evento SSE con opción inválida.')
                motivo = choices[0].get('finish_reason')
                if motivo is not None:
                    if not isinstance(motivo, str) or not motivo:
                        raise LMStudioProtocolError('Evento SSE con finalización inválida.')
                    motivo_final = True
                    if fin_limite is None:
                        fin_limite = loop.time() + cfg.finish
                delta = choices[0].get('delta', {})
                if not isinstance(delta, dict):
                    raise LMStudioProtocolError('Evento SSE con fragmento inválido.')
                content = delta.get('content')
                if content:
                    if not isinstance(content, str):
                        raise LMStudioProtocolError('Evento SSE con contenido inválido.')
                    yield content
                    # El tiempo pasado fuera del generador pertenece al consumidor.
                    idle_limite = loop.time() + cfg.idle
        except (httpx.ConnectError, httpx.HTTPStatusError, httpx.RequestError) as exc:
            principal = self._error_http(exc)
            control = CONTROL_ACTUAL.get()
            if control is not None:
                control.confirmar_error()
            raise principal from exc
        except BaseException as exc:
            principal = exc
            if isinstance(exc, Exception):
                control = CONTROL_ACTUAL.get()
                if control is not None:
                    control.confirmar_error()
            raise
        finally:
            await self._cerrar(stack, principal)
