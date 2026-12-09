"""Directorios temporales y entorno explícito para procesos de validación."""
import os
from pathlib import Path
import shutil
import tempfile

REPO = Path(__file__).resolve().parents[2]
PYTHON = REPO / 'venv/bin/python'
BASE_TIMEOUTS = {
    'CONNECT': '2', 'WRITE': '8', 'POOL': '8', 'READ': '8',
    'FIRST_CONTENT': '6', 'IDLE': '4', 'FINISH': '1',
    'MEMORY_TOTAL': '2', 'SUMMARY_TOTAL': '2', 'MODELS_TOTAL': '2',
}


def new_root():
    root = Path(tempfile.mkdtemp(prefix='local-ai-tcp-', dir='/tmp'))
    os.chmod(root, 0o700)
    return root.resolve(strict=True)


def make_case(root, name):
    if not name.replace('_', '').isalnum():
        raise ValueError('nombre inválido')
    case = root / name
    case.mkdir(mode=0o700)
    for part in ('data', 'data/files', 'assets', 'tmp', 'config', 'cache', 'markers'):
        (case / part).mkdir(mode=0o700)
    shutil.copyfile(REPO / 'assets/local_ai.png', case / 'assets/local_ai.png')
    verify_case(case)
    return case


def verify_case(case):
    case = Path(case)
    if case.is_symlink() or case.resolve() != case:
        raise RuntimeError('directorio de validación inseguro')
    for part in ('data', 'data/files', 'assets', 'tmp', 'config', 'cache', 'markers'):
        path = case / part
        if path.is_symlink() or path.resolve().parent != (case / part).parent.resolve():
            raise RuntimeError('ruta de validación insegura')
        if case not in path.resolve().parents:
            raise RuntimeError('ruta fuera de validación')
    db = case / 'data/conversations.db'
    if db.is_symlink() or db.resolve().parent != (case / 'data').resolve():
        raise RuntimeError('ruta SQLite insegura')
    for child in (case / 'data').rglob('*'):
        if child.is_symlink():
            raise RuntimeError('enlace en datos temporales')


def child_env(case, port, overrides=None):
    timeouts = dict(BASE_TIMEOUTS)
    timeouts.update(overrides or {})
    result = {
        'HOME': str(case), 'TMPDIR': str(case / 'tmp'),
        'XDG_CONFIG_HOME': str(case / 'config'), 'XDG_CACHE_HOME': str(case / 'cache'),
        'PATH': '/usr/bin:/bin', 'LANG': 'C.UTF-8', 'PYTHONPATH': str(REPO),
        'PYTHON_DOTENV_DISABLED': '1', 'QT_QPA_PLATFORM': 'offscreen',
        'LM_STUDIO_HOST': '127.0.0.1', 'LM_STUDIO_PORT': str(port),
        'LM_STUDIO_MODEL': 'modelo-sintetico', 'LOCAL_AI_PERF': '1',
        'VALIDATION_CASE': str(case), 'VALIDATION_MARKERS': str(case / 'markers'),
    }
    result.update({f'LM_STUDIO_{key}_TIMEOUT': value for key, value in timeouts.items()})
    return result
