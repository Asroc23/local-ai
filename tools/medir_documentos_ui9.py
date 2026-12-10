"""Medición sintética aislada de extracción e índice documental experimental."""
import os, tempfile, time, statistics, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
from PySide6.QtGui import QGuiApplication,QPdfWriter,QPainter,QFont
from backend.document_chunks import extraer_pdf,fragmentar
from backend.document_vectors import recuperar_lexico
from backend.document_index import crear_indice,guardar_indice
from backend.database import Database
app=QGuiApplication([])
with tempfile.TemporaryDirectory(prefix='ui9-medida-') as root:
 pdf=os.path.join(root,'sintetico.pdf')
 writer=QPdfWriter(pdf); writer.setResolution(72)
 painter=QPainter(writer); painter.setFont(QFont('Sans Serif', 8))
 for page in range(1,7):
  if page>1: writer.newPage()
  for i in range(40):
   text=(f'Pagina {page} linea {i} texto sintetico ' + 'alfa beta gamma delta ' * 3)
   if page==6 and i==39: text += ' CLAVEZORRO dato secreto conocido'
   painter.drawText(20, 20+i*13, text)
 painter.end()
 t=time.perf_counter(); doc=extraer_pdf(pdf); extr=(time.perf_counter()-t)*1000
 t=time.perf_counter(); chunks=fragmentar(doc.paginas); frag=(time.perf_counter()-t)*1000
 db=Database(os.path.join(root,'datos.sqlite')); cid=db.create_conversation('Temporal'); crear_indice(db)
 t=time.perf_counter(); guardar_indice(db,cid,doc,chunks,'lexico','800:120'); index=(time.perf_counter()-t)*1000
 tiempos=[]
 for _ in range(30):
  t=time.perf_counter(); res=recuperar_lexico('CLAVEZORRO',chunks); tiempos.append((time.perf_counter()-t)*1000)
 print('paginas',len(doc.paginas),'caracteres',sum(len(p.texto) for p in doc.paginas),'fragmentos',len(chunks))
 print('extraccion_ms',round(extr,2),'fragmentacion_ms',round(frag,2),'indice_lexico_ms',round(index,2),'recuperacion_mediana_ms',round(statistics.median(tiempos),2))
 print('recuperacion_final',bool(res and res[0].pagina==6 and 'CLAVEZORRO' in res[0].texto))
 db.close()
