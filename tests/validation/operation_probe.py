"""Consulta real de modelos o resumen, sin registros de la carga útil."""
import asyncio
import json
import os
from pathlib import Path
import sys
import time

case = Path(os.environ['VALIDATION_CASE'])
assert Path.cwd().resolve() == case.resolve() and not case.is_symlink()
assert os.environ['PYTHON_DOTENV_DISABLED'] == '1'
from backend.lmstudio import LMStudioClient
from backend.lmstudio_errors import LMStudioError, LMStudioTimeout

operation, expected = sys.argv[1:3]
async def run():
    start = time.monotonic()
    client = LMStudioClient()
    observed = 'completa'
    stage = None
    try:
        if operation == 'models':
            response = await client.get_models()
            assert response.get('data') == [{'id':'modelo-sintetico'}]
        else:
            response = await client.chat([{'role':'user','content':'solicitud sintética'}])
            assert response == 'resumen sintético'
    except LMStudioTimeout as exc:
        observed, stage = exc.categoria, exc.etapa
    except LMStudioError:
        observed = 'recepcion'
    assert observed == expected, f'categoría inesperada {observed}'
    if observed != 'completa':
        assert stage == ('modelos' if operation == 'models' else 'resumen')
    current = asyncio.current_task()
    pending = [t for t in asyncio.all_tasks() if t is not current and not t.done()]
    assert not pending
    print(json.dumps({'operation': operation, 'category': observed, 'stage': stage,
                      'seconds':round(time.monotonic()-start,3), 'pending_tasks':len(pending),
                      'client_start_monotonic':start,'client_terminal_monotonic':time.monotonic()}))
asyncio.run(run())
