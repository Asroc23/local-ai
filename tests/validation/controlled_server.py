"""Servidor HTTP/SSE para validación local; no registra cuerpos ni contenido."""
import json
import select
import socket
import struct
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


class ControlledServer:
    def __init__(self, plans, markers):
        self.plans = [dict(plan) for plan in plans]
        self.markers = Path(markers)
        self.events = []
        self.lock = threading.Lock()
        self.stop_event = threading.Event()
        self.requests = []
        owner = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = 'HTTP/1.1'

            def setup(self):
                super().setup()
                self.connection.settimeout(10)

            def log_message(self, *args):
                pass

            def event(self, event):
                with owner.lock:
                    owner.events.append({'event': event, 'time': time.monotonic(),
                                         'role': getattr(self, 'role', 'sin_asignar')})
                if event in ('headers', 'partial'):
                    (owner.markers / event).touch()

            def take(self, kind):
                with owner.lock:
                    if not owner.plans:
                        raise RuntimeError('solicitud inesperada')
                    plan = owner.plans.pop(0)
                    self.role = plan.get('role', 'principal')
                    owner.requests.append({'kind': kind, 'role': self.role})
                if plan['kind'] != kind:
                    raise RuntimeError('tipo de solicitud inesperado')
                return plan

            def delay(self, seconds):
                return owner.stop_event.wait(seconds)

            def await_disconnect(self, seconds):
                end = time.monotonic() + seconds
                while time.monotonic() < end and not owner.stop_event.is_set():
                    ready, _, _ = select.select([self.connection], [], [], .2)
                    if ready:
                        try:
                            if not self.connection.recv(1, socket.MSG_PEEK):
                                self.event('peer_disconnected')
                                return
                        except (ConnectionResetError, OSError):
                            self.event('peer_disconnected')
                            return

            def send_headers(self, status=200, streaming=True):
                self.send_response(status)
                self.send_header('Content-Type', 'text/event-stream' if streaming else 'application/json')
                self.send_header('Transfer-Encoding', 'chunked')
                self.send_header('Connection', 'close')
                self.end_headers()
                self.wfile.flush()
                self.event('headers')

            def chunk(self, content):
                data = content if isinstance(content, bytes) else content.encode('utf-8')
                self.wfile.write(f'{len(data):x}\r\n'.encode() + data + b'\r\n')
                self.wfile.flush()

            def end(self):
                self.wfile.write(b'0\r\n\r\n')
                self.wfile.flush()
                self.close_connection = True
                self.event('server_complete')

            def sse(self, data):
                self.chunk('data: ' + (data if isinstance(data, str) else json.dumps(data, ensure_ascii=False)) + '\n\n')

            def content(self, value):
                self.sse({'choices': [{'delta': {'content': value}}]})
                self.event('partial')

            def run_plan(self, plan):
                mode = plan['mode']
                if mode == 'header_delay':
                    if self.delay(plan['delay']): return
                if mode == 'http_error':
                    self.send_headers(503, False)
                    self.chunk('{}')
                    self.end()
                    return
                self.send_headers(streaming=plan['kind'] == 'stream')
                if mode == 'normal_delay':
                    if self.delay(plan['delay']): return
                if plan['kind'] in ('normal', 'models'):
                    self.chunk(json.dumps(plan.get('body', {'data': []}), ensure_ascii=False))
                    self.end()
                    return
                if mode == 'hold_before':
                    self.await_disconnect(plan['delay']); return
                if mode == 'first_delay':
                    if self.delay(plan['delay']): return
                if mode in ('heartbeats', 'empty_metadata'):
                    end = time.monotonic() + plan['delay']
                    while time.monotonic() < end and not owner.stop_event.is_set():
                        self.chunk(': heartbeat\n\n' if mode == 'heartbeats' else 'data:\n\ndata: {"choices":[]}\n\n')
                        if self.delay(.2): return
                if mode in ('idle', 'idle_heartbeats', 'finish', 'hold_after', 'protocol_partial', 'disconnect', 'premature_partial'):
                    self.content('  línea á\n')
                if mode == 'protocol_partial':
                    self.sse('{invalido}')
                    self.end(); return
                if mode == 'disconnect':
                    deadline = time.monotonic() + 3
                    while not (owner.markers / 'client_received').exists():
                        if time.monotonic() >= deadline or self.delay(.01):
                            raise RuntimeError('barrera de recepción no alcanzada')
                    self.event('disconnect_requested')
                    self.connection.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack('ii', 1, 0))
                    self.close_connection = True
                    return
                if mode == 'idle_heartbeats':
                    end = time.monotonic() + plan['delay']
                    while time.monotonic() < end and not owner.stop_event.is_set():
                        self.chunk(': heartbeat\n\n')
                        if self.delay(.2): return
                elif mode == 'hold_after':
                    self.await_disconnect(plan['delay']); return
                elif mode == 'idle':
                    if self.delay(plan['delay']): return
                if mode in ('finish', 'finish_eof'):
                    self.sse({'choices': [{'delta': {}, 'finish_reason': 'stop'}]})
                    self.event('finish_reason')
                    if mode == 'finish' and self.delay(plan['delay']): return
                    self.end(); return
                if mode in ('premature', 'premature_partial'):
                    self.end(); return
                if mode == 'invalid_json':
                    self.sse('{invalido}'); self.end(); return
                if mode == 'invalid_structure':
                    self.sse('[]'); self.end(); return
                if mode == 'server_error':
                    self.sse({'error': {'message': 'error sintetico'}}); self.end(); return
                if mode == 'long':
                    for index in range(8):
                        self.content(str(index))
                        if index < 7 and self.delay(plan['interval']): return
                elif mode == 'valid':
                    for value in plan.get('chunks', ['  línea ', 'á\n']): self.content(value)
                self.sse('[DONE]')
                self.end()

            def do_POST(self):
                if self.path != '/v1/chat/completions':
                    self.send_error(404); return
                try:
                    length = int(self.headers.get('Content-Length', '0'))
                    if length > 1_000_000:
                        self.send_error(413); return
                    body = json.loads(self.rfile.read(length))
                    kind = 'stream' if body.get('stream') is True else 'normal'
                    plan = self.take(kind)
                    self.event('request')
                    if plan.get('verify_continuation'):
                        expected = [{'role':'user','content':'pregunta sintética'},
                                    {'role':'assistant','content':'  línea á\n'},
                                    {'role':'user','content':'continuar sintético'}]
                        if body.get('messages', [])[-3:] != expected:
                            raise RuntimeError('contexto de continuación incorrecto')
                        self.event('continuation_context_verified')
                    if plan.get('verify_no_previous'):
                        messages = body.get('messages', [])
                        if (not messages or messages[-1] != {'role':'user','content':'continuar sintético'} or
                            any(m.get('role') == 'user' and m.get('content') == 'pregunta sintética' for m in messages)):
                            raise RuntimeError('contexto de continuación incorrecto')
                        self.event('unanswered_prompt_excluded')
                    self.run_plan(plan)
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                    self.event('peer_disconnected')
                except Exception as exc:
                    self.event('handler_error_' + type(exc).__name__)
                    self.close_connection = True

            def do_GET(self):
                if self.path != '/v1/models':
                    self.send_error(404); return
                try:
                    plan = self.take('models')
                    self.event('request')
                    self.run_plan(plan)
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                    self.event('peer_disconnected')
                except Exception as exc:
                    self.event('handler_error_' + type(exc).__name__)
                    self.close_connection = True

        self.httpd = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.httpd.daemon_threads = False
        self.httpd.block_on_close = True
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, name='validation-http', daemon=False)

    def start(self):
        self.thread.start()
        return self

    def close(self):
        self.stop_event.set()
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=5)
        if self.thread.is_alive() or self.httpd.fileno() != -1:
            raise RuntimeError('servidor no terminó')
