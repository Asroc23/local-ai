"""Comparación sintética reproducible sin base de datos ni conexión de red."""
import importlib.util
from pathlib import Path
import statistics
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from PySide6.QtWidgets import QApplication
from PySide6.QtCore import QCoreApplication, QEvent
from gui.chat_bubble import ChatBubble
archivo = Path(tempfile.mkdtemp(prefix='local-ai-benchmark-')) / 'chat_anterior.py'
archivo.write_bytes(subprocess.check_output(['git', 'show', '9851ca5:gui/chat_bubble.py'], cwd=ROOT))
spec = importlib.util.spec_from_file_location('ui71_anterior', archivo)
old = importlib.util.module_from_spec(spec); spec.loader.exec_module(old)
app = QApplication([])
texto = ('Párrafo **prueba** con datos á y números.\n\n' * 45) + '```python\nprint("hola")\n```\n'
fragmentos = [texto[i:i+40] for i in range(0,len(texto),40)]
for nombre, clase in [('base',old.ChatBubble),('actual',ChatBubble)]:
 muestras=[]
 for _ in range(16):
  b=clase('', 'assistant')
  inicio=time.perf_counter()
  for f in fragmentos: b.mensaje.agregar_texto_streaming(f)
  b.actualizar_contenido(texto)
  muestras.append((time.perf_counter()-inicio)*1000)
  b.deleteLater(); QCoreApplication.sendPostedEvents(None,QEvent.Type.DeferredDelete)
 print(nombre, 'longitud=',len(texto),'fragmentos=',len(fragmentos),'mediana_ms=',round(statistics.median(muestras[1:]),3),'muestras=',len(muestras)-1)
