"""Sonda de LMStudioClient; solo emite resultados sanitizados."""
import asyncio
import json
import os
from pathlib import Path
import sys
import time
from contextlib import aclosing

case = Path(os.environ['VALIDATION_CASE'])
assert Path.cwd().resolve() == case.resolve() and not case.is_symlink()
assert os.environ['PYTHON_DOTENV_DISABLED'] == '1'
from backend.generation_control import CONTROL_ACTUAL, ControlRecepcion
from backend.lmstudio import LMStudioClient
from backend.lmstudio_errors import LMStudioError, LMStudioProtocolError, LMStudioTimeout

scenario = sys.argv[1]
expected = sys.argv[2]
partial_expected = sys.argv[3]
markers = Path(os.environ['VALIDATION_MARKERS'])

async def main():
    start = time.monotonic()
    client = LMStudioClient()
    pieces = []
    observed_content_times = []
    control = ControlRecepcion('generacion-sintetica', 1)
    token = CONTROL_ACTUAL.set(control)
    state = 'completa'
    category = None
    cancel_applied = False
    try:
        async def receive():
            async with aclosing(client.chat_stream([{'role': 'user', 'content': 'pregunta sintética'}])) as flow:
                async for part in flow:
                    pieces.append(part)
                    observed_content_times.append(time.monotonic())
                    if scenario == 'disconnect':
                        (markers / 'client_received').touch()
        task = asyncio.create_task(receive())
        control.publicar(asyncio.get_running_loop(), task)
        if scenario.startswith('stop_'):
            marker = markers / ('headers' if scenario == 'stop_before' else 'partial')
            deadline = time.monotonic() + 10
            while not marker.exists():
                if task.done() or time.monotonic() > deadline:
                    raise AssertionError('no se alcanzó la barrera de cancelación')
                await asyncio.sleep(.01)
            if scenario == 'stop_after':
                while not pieces:
                    if task.done() or time.monotonic() > deadline:
                        raise AssertionError('no se recibió el parcial')
                    await asyncio.sleep(.01)
            if not control.solicitar('generacion-sintetica', 1):
                raise AssertionError('Stop no aceptado')
        try:
            await task
        except asyncio.CancelledError:
            state = 'cancelada'
            cancel_applied = control.cancelada
        except LMStudioTimeout as exc:
            state, category = 'error', exc.categoria
        except LMStudioProtocolError:
            state, category = 'error', 'protocolo_sse'
        except LMStudioError:
            state, category = 'error', 'recepcion'
        if not task.done():
            raise AssertionError('tarea de recepción pendiente')
        terminal = time.monotonic()
    finally:
        control.cerrar()
        CONTROL_ACTUAL.reset(token)
    partial = ''.join(pieces)
    expected_text = {'none': '', 'partial': '  línea á\n', 'long': '01234567'}[partial_expected]
    valid_category = ((state == 'error' and category in ('recepcion','protocolo_sse'))
                      if expected == 'red_o_eof' else (category or state) == expected)
    if not valid_category or partial != expected_text:
        raise AssertionError(f'resultado inesperado: estado={state} categoria={category} parcial_correcto={partial == expected_text}')
    if state == 'cancelada' and not cancel_applied:
        raise AssertionError('cancelación no aplicada')
    await asyncio.sleep(.1)
    current = asyncio.current_task()
    pending = [t for t in asyncio.all_tasks() if t is not current and not t.done()]
    if pending:
        raise AssertionError('tareas residuales: ' + ','.join(str(t.get_coro()) for t in pending))
    print(json.dumps({'scenario': scenario, 'state': state, 'category': category,
                      'partial_exact': partial == expected_text, 'seconds': round(terminal-start, 3),
                      'client_start_monotonic': start, 'client_terminal_monotonic': terminal,
                      'client_first_content_monotonic': observed_content_times[0] if observed_content_times else None,
                      'client_last_content_monotonic': observed_content_times[-1] if observed_content_times else None,
                      'stop_applied': cancel_applied, 'pending_tasks': len(pending)}))

asyncio.run(main())
