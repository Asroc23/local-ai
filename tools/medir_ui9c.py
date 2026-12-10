import asyncio, os, sys, tempfile, time
from pathlib import Path
from threading import RLock
from types import SimpleNamespace
from unittest.mock import patch
raiz_proyecto = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(raiz_proyecto), str(raiz_proyecto / 'tests')]
from test_rag_controlador import pdf
from backend.database import Database
from backend.conversation import ConversationService
from backend.document_service import DocumentService
from backend.document_references import validar_citas
from gui.controller import GUIController
import backend.document_service as modulo

async def main():
 with tempfile.TemporaryDirectory() as raiz:
  db=Database(os.path.join(raiz,'temp.db')); cid=db.create_conversation('medicion')
  s=DocumentService(); c=GUIController.__new__(GUIController); c._bloqueo_generacion=RLock(); c._generacion_activa=None; c.conversation_id=cid; c.conversation=ConversationService(db); c.document_service=s; c.system_message={'role':'system','content':'Sistema'}; c.messages=[c.system_message.copy()]; c.memory_service=SimpleNamespace(limitar_memoria=lambda m,**kw:m,obtener_contexto_memoria=lambda *a,**kw:'')
  async def chat(m): yield 'respuesta simulada'
  c.llm_service=SimpleNamespace(chat_stream=chat); c.iniciar_generacion('g',cid)
  inicio=time.perf_counter()
  with patch.object(s,'recuperar_contexto',side_effect=AssertionError('procesamiento documental')), patch('backend.document_service.embeddings',side_effect=AssertionError('embeddings')), patch('gui.controller.validar_citas',side_effect=AssertionError('referencias')):
   async for _ in c._generar_principal('hola','g',cid,{}): pass
  sin_doc=(time.perf_counter()-inicio)*1000; c.finalizar_generacion('g',cid)
  ruta=os.path.join(raiz,'uno.pdf'); pdf(ruta,'texto base '*1500+' CLAVEZORRO dato final'); s.guardar('uno.pdf','',ruta)
  async def simulado(url,modelo,textos,tipo='documento'): return [[1.]+[0.]*767 for _ in textos]
  registros={k:[] for k in ('guardar_indice','recuperar_hibrido','formatear_fuentes')}
  originales={k:getattr(modulo,k) for k in registros}
  def medir(nombre):
   def envuelta(*args,**kwargs):
    t=time.perf_counter()
    try: return originales[nombre](*args,**kwargs)
    finally: registros[nombre].append((time.perf_counter()-t)*1000)
   return envuelta
  with patch.multiple(modulo,**{k:medir(k) for k in registros}):
   t=time.perf_counter(); await s.recuperar_contexto_semantico(db,cid,'CLAVEZORRO','http://simulado',cliente_embeddings=simulado); primera=(time.perf_counter()-t)*1000
   t=time.perf_counter(); await s.recuperar_contexto_semantico(db,cid,'CLAVEZORRO','http://simulado',cliente_embeddings=simulado); segunda=(time.perf_counter()-t)*1000
  t=time.perf_counter(); validar_citas('dato [F1]',s.ultimas_fuentes); refs=(time.perf_counter()-t)*1000
  print(f'controlador_sin_documentos_ms={sin_doc:.3f} primera_total_ms={primera:.3f} reutilizacion_total_ms={segunda:.3f} indexacion_ms={registros["guardar_indice"]} recuperacion_hibrida_ms={registros["recuperar_hibrido"]} preparacion_contexto_ms={registros["formatear_fuentes"]} validacion_referencias_ms={refs:.3f}')
  db.close()
asyncio.run(main())
