"""Demostración con datos efímeros. --lm-studio habilita el cliente real."""
import argparse
import asyncio
import os
from pathlib import Path
import sys
import tempfile
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

parser = argparse.ArgumentParser()
parser.add_argument('--lm-studio', action='store_true', help='Usar LM Studio real con la base temporal')
parser.add_argument('--host', default=os.environ.get('LM_STUDIO_HOST', '172.16.0.40'), help='Host de LM Studio')
parser.add_argument('--port', default=os.environ.get('LM_STUDIO_PORT', '1234'), help='Puerto de LM Studio')
parser.add_argument('--verificar-adjuntos', action='store_true', help='Comprobar dos PDF en la interfaz aislada y cerrar')
parser.add_argument('--capturas-dir', help='Directorio nuevo para capturas de ambos temas')
args = parser.parse_args()
repo = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(repo))
root = Path(tempfile.mkdtemp(prefix='local-ai-visual-'))
for name in ('data', 'config', 'cache', 'tmp'):
    (root / name).mkdir()
os.environ.update(HOME=str(root), XDG_CONFIG_HOME=str(root / 'config'),
                  XDG_CACHE_HOME=str(root / 'cache'), TMPDIR=str(root / 'tmp'),
                  PYTHON_DOTENV_DISABLED='1', LOCAL_AI_CONFIG_OVERRIDE='1',
                  LM_STUDIO_MODEL='nvidia-nemotron-3.5-bolt-e4b' if args.lm_studio else 'Demostración local')
if args.lm_studio:
    os.environ.update(LM_STUDIO_HOST=args.host, LM_STUDIO_PORT=args.port)
os.chdir(root)
if not args.lm_studio:
    from pypdf import PdfWriter
    from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject
    for numero, contenido in ((1, 'Texto de prueba ' * 900 + ' CLAVEZORRO al final'),
                              (2, 'Documento de prueba CLAVELUNA')):
        escritor = PdfWriter()
        pagina = escritor.add_blank_page(width=612, height=792)
        fuente = DictionaryObject({NameObject('/Type'): NameObject('/Font'),
                                   NameObject('/Subtype'): NameObject('/Type1'),
                                   NameObject('/BaseFont'): NameObject('/Helvetica')})
        pagina[NameObject('/Resources')] = DictionaryObject({NameObject('/Font'): DictionaryObject({NameObject('/F1'): fuente})})
        flujo = DecodedStreamObject()
        operaciones = ' '.join('(' + contenido[i:i+100] + ') Tj' for i in range(0, len(contenido), 100))
        flujo.set_data(('BT /F1 10 Tf 10 700 Td ' + operaciones + ' ET').encode('ascii'))
        pagina[NameObject('/Contents')] = escritor._add_object(flujo)
        with (root / f'prueba-{numero}.pdf').open('wb') as archivo:
            escritor.write(archivo)
from backend.database import Database
from backend.generation_store import MIGRATION_SQL
import backend.app


class ClienteDemostracion:
    model = 'Demostración local'
    last_usage = None
    solicitudes = []
    respuesta = ('# Respuesta de demostración\n\nEsta respuesta muestra **negritas**, '
                 '*cursivas* y Unicode: café, 中文 y 🌟.\n\n'
                 '- Primer elemento\n- Segundo elemento\n\n'
                 '```python\ndef saludo(nombre):\n    return f"Hola, {nombre}"\n```\n\n'
                 '| Función | Estado |\n| --- | --- |\n| Streaming | Activo |\n'
                 '| Copia | Disponible |\n\nPuedes detener otra respuesta con Stop.')

    async def chat_stream(self, messages, temperature=0.7):
        self.solicitudes.append([dict(mensaje) for mensaje in messages])
        if len(messages) == 1 and 'Analiza el siguiente mensaje' in messages[0].get('content', ''):
            await asyncio.sleep(4)
            yield '{"guardar": false}'
            return
        respuesta = self.respuesta + (' [F1]' if any('[F1] [Fuente:' in m.get('content', '') for m in messages) else '')
        for i in range(0, len(respuesta), 5):
            await asyncio.sleep(.09)
            yield respuesta[i:i + 5]

    async def chat(self, messages, temperature=0.7):
        await asyncio.sleep(3)
        return 'Resumen de demostración.'


servidor_simulado = None
if not args.lm_studio:
    class ModelosSimulados(BaseHTTPRequestHandler):
        def do_POST(self):
            if self.path != '/v1/embeddings':
                self.send_error(404)
                return
            solicitud = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            textos = solicitud.get('input', [])
            cuerpo = json.dumps({'model': solicitud.get('model'), 'data': [
                {'index': i, 'embedding': [1.0] + [0.0] * 767}
                for i, _ in enumerate(textos)]}).encode()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(cuerpo)))
            self.end_headers()
            self.wfile.write(cuerpo)

        def do_GET(self):
            if self.path != '/v1/models':
                self.send_error(404)
                return
            cuerpo = json.dumps({'data': [{'id': 'Demostración local'},
                                          {'id': 'modelo-ejemplo'},
                                          {'id': 'vector-ejemplo', 'type': 'embedding'}]}).encode()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(cuerpo)))
            self.end_headers()
            self.wfile.write(cuerpo)

        def log_message(self, *args):
            pass

    servidor_simulado = ThreadingHTTPServer(('127.0.0.1', 0), ModelosSimulados)
    threading.Thread(target=servidor_simulado.serve_forever, daemon=True).start()
    ClienteDemostracion.base_url = f'http://127.0.0.1:{servidor_simulado.server_port}/v1'
    backend.app.LMStudioClient = ClienteDemostracion
from PySide6.QtWidgets import QApplication
from PySide6.QtCore import QTimer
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
if args.verificar_adjuntos:
    if args.lm_studio:
        raise ValueError('La verificación de adjuntos requiere el cliente simulado.')
    intentos = [0]
    def verificar_respuesta():
        intentos[0] += 1
        if window._generacion_activa is not None:
            if intentos[0] > 600:
                print('ERROR: generación simulada agotó el tiempo', flush=True)
                app.exit(1)
            else:
                QTimer.singleShot(50, verificar_respuesta)
            return
        mensajes = window.controller.messages
        if not mensajes or mensajes[-1].get('role') != 'assistant':
            print('ERROR: no se completó la respuesta simulada', flush=True)
            app.exit(1)
            return
        solicitudes = window.controller.local_ai.client.solicitudes
        if not any('[Fuente:' in mensaje.get('content', '') and 'CLAVEZORRO' in mensaje.get('content', '')
                   for solicitud in solicitudes for mensaje in solicitud):
            print('ERROR: la consulta no recibió el fragmento documental', flush=True)
            app.exit(1)
            return
        referencias = getattr(window.controller, 'ultimas_referencias', [])
        if not referencias or not any(f['id'] == 'F1' and f['citada'] for f in referencias):
            print('ERROR: no se identificó la referencia citada', flush=True)
            app.exit(1)
            return
        print('Adjuntos: consulta simulada completada', flush=True)
        print('Referencias: fuente F1 identificada; respaldo semántico no verificado', flush=True)
        if args.capturas_dir:
            destino = Path(args.capturas_dir)
            destino.mkdir(parents=True, exist_ok=False)
            window.agregar_adjuntos([str(root / 'prueba-1.pdf'), str(root / 'prueba-2.pdf')])
            for tema in ('claro', 'oscuro'):
                window.tema = tema
                window.aplicar_tema()
                barra = window.area_mensajes.verticalScrollBar()
                barra.setValue(barra.maximum())
                app.processEvents()
                if not window.grab().save(str(destino / f'adjuntos-referencias-{tema}.png')):
                    raise RuntimeError('No se pudo guardar la captura.')
                window._version_navegacion += 1
                window._seguir_final = False
                barra.setValue(0)
                app.processEvents()
                if not window.grab().save(str(destino / f'documentos-incorporados-{tema}.png')):
                    raise RuntimeError('No se pudo guardar la captura.')
                window.abrir_configuracion()
                dialogo = window.ventana_configuracion
                dialogo.tabs.setCurrentIndex(2)
                app.processEvents()
                if not dialogo.grab().save(str(destino / f'configuracion-{tema}.png')):
                    raise RuntimeError('No se pudo guardar la captura.')
                dialogo.close()
        window.close()
    def verificar():
        intentos[0] += 1
        if window._document_worker is not None:
            if intentos[0] > 300:
                print('ERROR: preparación de adjuntos agotó el tiempo', flush=True)
                app.exit(1)
            else:
                QTimer.singleShot(50, verificar)
            return
        documentos = window.controller.document_service.documentos
        if len(documentos) != 2 or window._documentos_pendientes.get(window.controller.conversation_id):
            print('ERROR: no se incorporaron los dos PDF sintéticos', flush=True)
            app.exit(1)
            return
        print('Adjuntos: dos PDF incorporados en la conversación temporal', flush=True)
        intentos[0] = 0
        window.entrada.setText('¿Qué dice CLAVEZORRO?')
        window.enviar_mensaje()
        QTimer.singleShot(50, verificar_respuesta)
    def iniciar_verificacion():
        window.agregar_adjuntos([str(root / 'prueba-1.pdf'), str(root / 'prueba-2.pdf')])
        window.incorporar_adjuntos()
        QTimer.singleShot(50, verificar)
    QTimer.singleShot(0, iniciar_verificacion)
print(f'Datos temporales: {root}; modo: {"LM Studio" if args.lm_studio else "simulado"}; servidor: {window.controller.local_ai.client.base_url if args.lm_studio else "simulado"}; modelo: {window.controller.local_ai.client.model}', flush=True)
if not args.lm_studio:
    print(f'PDF sintéticos: {root / "prueba-1.pdf"}, {root / "prueba-2.pdf"}', flush=True)
codigo = app.exec()
if servidor_simulado is not None:
    servidor_simulado.shutdown()
    servidor_simulado.server_close()
sys.exit(codigo)
