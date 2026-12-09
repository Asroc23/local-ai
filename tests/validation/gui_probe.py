"""Ejercita MainWindow y SQLite aislado sin volcar mensajes a los registros."""
import json
import os
from pathlib import Path
import sys
import time
import shiboken6

case = Path(os.environ['VALIDATION_CASE'])
assert Path.cwd().resolve() == case.resolve() and not case.is_symlink()
assert (case / 'data').resolve().parent == case.resolve()
assert not (case / 'data').is_symlink() and not (case / 'data/files').is_symlink()
assert not (case / 'data/conversations.db').is_symlink()
assert os.environ['PYTHON_DOTENV_DISABLED'] == '1'

from backend.database import Database
from backend.generation_store import GenerationStore
from backend.lmstudio_errors import MENSAJES_TIMEOUT
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QListWidgetItem
from gui.main_window import MainWindow
from gui.chat_bubble import ChatBubble

scenario, expected_state, expected_category, expected_partial = sys.argv[1:5]
existing_cid = int(sys.argv[5]) if len(sys.argv) > 5 else None
expected_category = None if expected_category == 'none' else expected_category
if existing_cid is None:
    assert not (case / 'data/conversations.db').exists()
    db = Database()
    assert Path(db.db_path) == case / 'data/conversations.db'
    GenerationStore(db).migrar()
    with db.connect() as con:
        assert con.execute('SELECT count(*) FROM conversations').fetchone() == (0,)
        assert con.execute('SELECT count(*) FROM memory').fetchone() == (0,)
        assert con.execute('SELECT count(*) FROM conversation_files').fetchone() == (0,)
    db.close()
app = QApplication([])
w = MainWindow()
w.show()
app.processEvents()
worker = None
start = time.monotonic()
try:
    cid = w.controller.conversation_id
    prompt = 'pregunta sintética'
    if existing_cid is not None:
        item = QListWidgetItem('sintética')
        item.setData(Qt.ItemDataRole.UserRole, existing_cid)
        w.seleccionar_conversacion(item)
        cid = existing_cid
        assert w.controller.conversation_id == cid
        assert w.controller.local_ai.db.get_context_messages(cid)[-2:] == [('user','pregunta sintética'), ('assistant','  línea á\n')]
        bubbles = [w.layout_mensajes.itemAt(i).widget() for i in range(w.layout_mensajes.count())]
        assert any(isinstance(b, ChatBubble) and b.content == '  línea á\n' and b.indicador_estado.text() for b in bubbles)
        prompt = 'continuar sintético'
    if scenario.startswith('summary_'):
        for i in range(24):
            w.controller.local_ai.db.save_message(cid, 'user' if i % 2 == 0 else 'assistant', f'historial sintético {i}')
        w.controller.messages = w.controller.local_ai.memory.cargar_memoria(cid)
    w.entrada.setText(prompt)
    w.enviar_mensaje()
    worker = w.worker
    gid = worker.generacion_id
    if 'stop_' in scenario:
        marker = Path(os.environ['VALIDATION_MARKERS']) / ('headers' if scenario.endswith('before') else 'partial')
        limit = time.monotonic() + 10
        while not marker.exists() or (scenario.endswith('after') and not worker._fragmentos_recibidos):
            if time.monotonic() > limit or not worker.isRunning():
                raise AssertionError('barrera Stop no alcanzada')
            QTest.qWait(10)
        assert w.boton_enviar.isEnabled()
        w.boton_enviar.click()
    limit = time.monotonic() + 20
    while w._generacion_activa is not None:
        if time.monotonic() > limit:
            raise AssertionError('worker no terminó')
        QTest.qWait(10)
    terminal_observed = time.monotonic()
    result = worker.resultado
    assert not shiboken6.isValid(worker) or not worker.isRunning()
    if (result.estado, result.categoria_error) != (expected_state, expected_category):
        raise AssertionError(f'estado inesperado: {result.estado}/{result.categoria_error}')
    text = {'none':'', 'partial':'  línea á\n', 'valid':'  línea á\n'}[expected_partial]
    assert result.texto == text
    assert (result.generacion_id, result.conversation_id) == (gid, cid)
    assert w.boton_enviar.isEnabled() and w.entrada.isEnabled() and w.worker is None
    if expected_state == 'cancelada': assert worker._control_recepcion.cancelada
    db = w.controller.local_ai.db
    with db.connect() as con:
        row = con.execute('SELECT status,error_type,response_message_id,finished_at,prompt_message_id FROM generations WHERE generation_id=? AND conversation_id=?', (gid,cid)).fetchone()
        assert row and row[0:2] == (expected_state, expected_category) and row[3] is not None
        assert bool(row[2]) == bool(text)
        assert con.execute('SELECT content FROM messages WHERE id=?', (row[4],)).fetchone() == (prompt,)
        if text: assert con.execute('SELECT content FROM messages WHERE id=?', (row[2],)).fetchone() == (text,)
        assert con.execute("SELECT count(*) FROM messages WHERE role='assistant' AND content=''").fetchone() == (0,)
        assert con.execute('PRAGMA integrity_check').fetchone() == ('ok',)
        assert con.execute('PRAGMA foreign_key_check').fetchall() == []
        assert con.execute('SELECT version FROM generation_schema').fetchone() == (1,)
        assert con.execute("SELECT count(*) FROM generations WHERE status='generando'").fetchone() == (0,)
        memories = con.execute('SELECT count(*) FROM memory').fetchone()[0]
        summary = con.execute('SELECT summary FROM conversations WHERE id=?', (cid,)).fetchone()[0]
        if text and existing_cid is None:
            assert con.execute('SELECT count(*) FROM messages WHERE conversation_id=? AND role=? AND content=?', (cid, 'assistant', text)).fetchone() == (1,)
    assert GenerationStore(db).disponible()
    if scenario == 'memory_valid': assert memories == 1
    if scenario == 'gui_valid': assert memories == 0 and not summary
    if scenario in ('summary_timeout', 'summary_valid'): assert memories == 1
    if scenario == 'summary_valid': assert bool(summary)
    if scenario in ('memory_timeout', 'summary_timeout'):
        assert result.etapa_procesamiento == ('memoria' if scenario == 'memory_timeout' else 'resumen')
        assert result.error_procesamiento
        assert result.etapa_procesamiento in w.burbuja_ia.aviso_generacion.text()
    elif expected_state == 'completa':
        assert result.error_procesamiento is None
    if expected_state in ('error', 'cancelada'):
        assert memories == 0 and not summary
        target = w.burbuja_ia if text else w.burbuja_usuario_actual
        label = target.indicador_estado.text()
        expected_label = ('Generación detenida' if expected_state == 'cancelada' else
                          'Error en el protocolo de transmisión.' if expected_category == 'protocolo_sse' else
                          MENSAJES_TIMEOUT[expected_category])
        assert label == expected_label
        before = db.get_context_messages(cid)
        if text: assert before[-2:] == [('user','pregunta sintética'), ('assistant', text)]
        else: assert ('user','pregunta sintética') not in before
        item = QListWidgetItem('sintética')
        item.setData(Qt.ItemDataRole.UserRole, cid)
        w.seleccionar_conversacion(item)
        bubbles = [w.layout_mensajes.itemAt(i).widget() for i in range(w.layout_mensajes.count())]
        assert any(isinstance(b,ChatBubble) and b.indicador_estado.text() == label and b.content == (text or 'pregunta sintética') for b in bubbles)
    QTest.qWait(150)
    print(json.dumps({'scenario':scenario,'state':result.estado,'category':result.categoria_error,
      'partial_exact':result.texto == text,'persisted':bool(result.persistida),'secondary':result.etapa_procesamiento,
      'memories':memories,'summary_present':bool(summary),'seconds':round(terminal_observed-start,3),
      'client_start_monotonic':start,'worker_observed_done_monotonic':terminal_observed,
      'stop_applied':worker._control_recepcion.cancelada,'worker_terminated':True,'integrity':'ok','foreign_keys':0,'pending':0}))
finally:
    if w._generacion_activa is not None:
        w.worker.solicitar_cancelacion(*w._generacion_activa)
        deadline = time.monotonic() + 4
        while w._generacion_activa is not None and time.monotonic() < deadline: QTest.qWait(10)
    w.close()
    w.deleteLater()
    app.processEvents()
