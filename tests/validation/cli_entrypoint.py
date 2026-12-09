"""Verifica aislamiento antes de ejecutar el punto de entrada CLI real."""
import os
from pathlib import Path
import runpy

case = Path(os.environ['VALIDATION_CASE'])
assert case.is_absolute() and case.resolve() == case and not case.is_symlink()
assert Path.cwd().resolve() == case
assert os.environ.get('PYTHON_DOTENV_DISABLED') == '1'
for relative in ('data', 'data/files', 'tmp', 'config', 'cache'):
    path = case / relative
    assert not path.is_symlink() and case in path.resolve().parents
for path in (case / 'data').rglob('*'):
    assert not path.is_symlink()
db = case / 'data/conversations.db'
assert not db.is_symlink() and db.resolve().parent == (case / 'data').resolve()
runpy.run_path(str(Path(__file__).resolve().parents[2] / 'main.py'), run_name='__main__')
