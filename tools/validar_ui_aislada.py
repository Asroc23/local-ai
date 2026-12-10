"""Demostración con datos efímeros. --lm-studio habilita el cliente real."""
import argparse
import asyncio
import os
from pathlib import Path
import sys
import tempfile

parser = argparse.ArgumentParser()
parser.add_argument('--lm-studio', action='store_true', help='Usar LM Studio real con la base temporal')
parser.add_argument('--host', default=os.environ.get('LM_STUDIO_HOST', '172.16.0.40'), help='Host de LM Studio')
parser.add_argument('--port', default=os.environ.get('LM_STUDIO_PORT', '1234'), help='Puerto de LM Studio')
args = parser.parse_args()
repo = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(repo))
root = Path(tempfile.mkdtemp(prefix='local-ai-visual-'))
for name in ('data', 'config', 'cache', 'tmp'):
    (root / name).mkdir()
os.environ.update(HOME=str(root), XDG_CONFIG_HOME=str(root / 'config'),
                  XDG_CACHE_HOME=str(root / 'cache'), TMPDIR=str(root / 'tmp'),
                  PYTHON_DOTENV_DISABLED='1',
                  LM_STUDIO_MODEL='nvidia-nemotron-3.5-bolt-e4b' if args.lm_studio else 'Demostración local')
if args.lm_studio:
    os.environ.update(LM_STUDIO_HOST=args.host, LM_STUDIO_PORT=args.port)
os.chdir(root)
from backend.database import Database
from backend.generation_store import MIGRATION_SQL
import backend.app


class ClienteDemostracion:
    model = 'Demostración local'
    last_usage = None
    respuesta = ('# Respuesta de demostración\n\nEsta respuesta muestra **negritas**, '
                 '*cursivas* y Unicode: café, 中文 y 🌟.\n\n'
                 '- Primer elemento\n- Segundo elemento\n\n'
                 '```python\ndef saludo(nombre):\n    return f"Hola, {nombre}"\n```\n\n'
                 '| Función | Estado |\n| --- | --- |\n| Streaming | Activo |\n'
                 '| Copia | Disponible |\n\nPuedes detener otra respuesta con Stop.')

    async def chat_stream(self, messages, temperature=0.7):
        if len(messages) == 1 and 'Analiza el siguiente mensaje' in messages[0].get('content', ''):
            await asyncio.sleep(4)
            yield '{"guardar": false}'
            return
        for i in range(0, len(self.respuesta), 5):
            await asyncio.sleep(.09)
            yield self.respuesta[i:i + 5]

    async def chat(self, messages, temperature=0.7):
        await asyncio.sleep(3)
        return 'Resumen de demostración.'


if not args.lm_studio:
    backend.app.LMStudioClient = ClienteDemostracion
from PySide6.QtWidgets import QApplication
from gui.main_window import MainWindow

db = Database()
# Crear el esquema vigente únicamente en la base nueva y vacía.
with db.connect() as connection:
    for statement in MIGRATION_SQL:
        connection.execute(statement)
db.close()
app = QApplication([])
window = MainWindow()
window.show()
print(f'Datos temporales: {root}; modo: {"LM Studio" if args.lm_studio else "simulado"}; servidor: {window.controller.local_ai.client.base_url if args.lm_studio else "simulado"}; modelo: {window.controller.local_ai.client.model}', flush=True)
sys.exit(app.exec())
