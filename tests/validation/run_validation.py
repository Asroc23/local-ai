"""Validación funcional local. Conserva el área temporal y no registra contenido."""
import json
import os
from pathlib import Path
import re
import select
import signal
import socket
import sqlite3
import subprocess
import sys
import time
from controlled_server import ControlledServer
from isolated_environment import BASE_TIMEOUTS, PYTHON, REPO, child_env, make_case, new_root, verify_case

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(REPO))
from backend.generation_store import GenerationStore
PARTIAL = '  línea á\n'
MEMORY_NONE = {'kind':'stream','mode':'valid','chunks':['{"guardar":false}']}
MEMORY_YES = {'kind':'stream','mode':'valid','chunks':['{"guardar":true,"category":"preferencias","key":"bebida","value":"té","importance":2}']}
SUMMARY = {'kind':'normal','mode':'valid','body':{'choices':[{'message':{'content':'resumen sintético'}}]}}


def process(case, port, script, args, overrides=None, stdin=None, timeout=24):
    verify_case(case)
    env = child_env(case, port, overrides)
    cmd = [str(PYTHON), '-B', str(script), *map(str,args)]
    started = time.monotonic()
    proc = subprocess.Popen(cmd, cwd=case, env=env, stdin=subprocess.PIPE if stdin is not None else subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        out, err = proc.communicate(input=stdin, timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.terminate()
        try: proc.communicate(timeout=3)
        except subprocess.TimeoutExpired:
            proc.kill(); proc.communicate(timeout=3)
        raise RuntimeError(f'plazo del controlador excedido pid={proc.pid}')
    if proc.returncode != 0:
        # No persistir salida de procesos: puede contener contenido de conversación.
        # La última línea de una excepción Python solo se usa si es de aserción sintética.
        last = err.strip().splitlines()[-1] if err.strip() else ''
        safe = last.split(':',1)[0] if last.startswith(('AssertionError:', 'RuntimeError:')) else 'sin diagnóstico imprimible'
        raise RuntimeError(f'proceso pid={proc.pid} código={proc.returncode}: {safe}')
    safe_keys = {'timeout_categoria','timeout_etapa','estado_principal','incidencia_limpieza',
                 'incidencia_secundaria','persistencia_confirmada','recepcion_ms','worker_ms',
                 'primer_fragmento_desde_envio_ms','ultimo_fragmento_desde_envio_ms',
                 'fin_recepcion_desde_envio_ms','fin_worker_desde_envio_ms',
                 'timeout_limite_s','timeout_transcurrido_s'}
    perf = []
    for line in err.splitlines():
        if 'LOCAL_AI_PERF ' not in line: continue
        fields = {}
        for token in line.split():
            key, sep, value = token.partition('=')
            if sep and key in safe_keys and re.fullmatch(r'[a-zA-Z0-9_.-]+', value):
                fields[key] = value
        if fields: perf.append(fields)
    return out, {'pid':proc.pid,'returncode':proc.returncode,'seconds':round(time.monotonic()-started,3),'perf':perf}


def parse_json_output(output):
    for line in reversed(output.splitlines()):
        if line.startswith('{'):
            return json.loads(line)
    raise RuntimeError('falta resultado sanitizado')


def audit_db(case):
    verify_case(case)
    path = case / 'data/conversations.db'
    if not path.exists(): return None
    con = sqlite3.connect(f'file:{path}?mode=ro', uri=True)
    try:
        integrity = con.execute('PRAGMA integrity_check').fetchone()[0]
        fk = con.execute('PRAGMA foreign_key_check').fetchall()
        version = con.execute('SELECT version FROM generation_schema').fetchone()[0]
        assert GenerationStore._validar(con)
        pending = con.execute("SELECT count(*) FROM generations WHERE status='generando'").fetchone()[0]
        assert (integrity, len(fk), version, pending) == ('ok', 0, 1, 0)
        return {'integrity':integrity,'foreign_keys':len(fk),'schema_version':version,'pending':pending}
    finally: con.close()


def cli_prepare(case, port):
    code = ("from pathlib import Path; import os; "
            "assert Path.cwd().resolve()==Path(os.environ['VALIDATION_CASE']).resolve(); "
            "assert not Path('data/conversations.db').exists(); "
            "from backend.database import Database; from backend.generation_store import GenerationStore; "
            "d=Database(); assert Path(d.db_path)==Path.cwd()/'data/conversations.db'; "
            "GenerationStore(d).migrar(); assert GenerationStore(d).disponible(); "
            "c=d.connect(); assert c.execute('SELECT count(*) FROM conversations').fetchone()==(0,); "
            "assert c.execute('SELECT count(*) FROM memory').fetchone()==(0,); "
            "assert c.execute('SELECT count(*) FROM conversation_files').fetchone()==(0,); c.close(); d.close()")
    verify_case(case)
    env = child_env(case, port)
    p = subprocess.Popen([str(PYTHON),'-B','-c',code], cwd=case, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try: out, err = p.communicate(timeout=10)
    except subprocess.TimeoutExpired:
        p.terminate()
        try: p.communicate(timeout=3)
        except subprocess.TimeoutExpired: p.kill(); p.communicate(timeout=3)
        raise RuntimeError('preparación SQLite vencida')
    if p.returncode: raise RuntimeError('falló preparación SQLite temporal')
    return {'pid':p.pid,'returncode':p.returncode}


def cli_run(case, port, input_text, overrides=None):
    output, proc = process(case, port, HERE / 'cli_entrypoint.py', [], overrides, input_text)
    return output, proc


def generation(case):
    con = sqlite3.connect(f'file:{case}/data/conversations.db?mode=ro', uri=True)
    try:
        rows = con.execute('SELECT generation_id,conversation_id,status,error_type,response_message_id,finished_at FROM generations ORDER BY rowid').fetchall()
        return rows
    finally: con.close()


def cli_assert(case, index, state, category, text):
    con = sqlite3.connect(f'file:{case}/data/conversations.db?mode=ro', uri=True)
    try:
        rows = con.execute('SELECT generation_id,conversation_id,status,error_type,response_message_id,finished_at,prompt_message_id FROM generations ORDER BY rowid').fetchall()
        gid,cid,status,kind,rid,finished,pid = rows[index]
        assert gid and cid and (status,kind)==(state,category) and finished
        assert con.execute('SELECT content FROM messages WHERE id=?',(pid,)).fetchone()[0] in ('pregunta sintética','continuar sintético')
        assert bool(rid)==bool(text)
        if text: assert con.execute('SELECT content FROM messages WHERE id=?',(rid,)).fetchone()==(text,)
        assert con.execute("SELECT count(*) FROM messages WHERE role='assistant' AND content=''").fetchone()==(0,)
        if rid: assert con.execute('SELECT count(*) FROM generations WHERE response_message_id=?',(rid,)).fetchone()==(1,)
        if state in ('error','cancelada'):
            assert con.execute('SELECT count(*) FROM memory').fetchone()==(0,)
            assert not con.execute('SELECT summary FROM conversations WHERE id=?',(cid,)).fetchone()[0]
        return cid
    finally: con.close()


def run_one(root, spec):
    name,kind,mode,expected,partial,override = spec
    case = make_case(root, name)
    plans = [{'kind':'stream','mode':mode,'delay':7,'interval':1,'role':'principal'}]
    if kind in ('gui','cli'):
        plans.append(dict(MEMORY_YES if name in ('memory_valid','summary_valid','summary_timeout') else MEMORY_NONE, role='memoria'))
        if name == 'memory_timeout': plans[1] = {'kind':'stream','mode':'first_delay','delay':4}
        if name == 'summary_valid': plans.append(SUMMARY)
        if name == 'summary_timeout': plans.append({'kind':'normal','mode':'normal_delay','delay':4,'body':SUMMARY['body']})
        plans[1]['role'] = 'memoria'
        if len(plans) > 2: plans[2] = dict(plans[2], role='resumen')
    server = ControlledServer(plans, case/'markers').start()
    record = {'scenario':name,'evidence':'TCP real integrado en Local AI','expected':expected,
              'timeouts':dict(BASE_TIMEOUTS, **override), 'server_pid':os.getpid(), 'server_port':server.port}
    try:
        if kind == 'client':
            out, proc = process(case,server.port,HERE/'client_probe.py',[name, expected, partial],override)
        elif kind == 'gui':
            state = 'cancelada' if expected == 'cancelada' else 'completa' if expected == 'completa' else 'error'
            category = 'none' if state != 'error' else expected
            out, proc = process(case,server.port,HERE/'gui_probe.py',[name,state,category,partial],override)
        else:
            prep = cli_prepare(case, server.port)
            out, proc = cli_run(case, server.port, 'pregunta sintética\n/salir\n', override)
            state = 'completa' if expected == 'completa' else 'error'
            category = None if state == 'completa' else expected
            text = '' if partial == 'none' else PARTIAL
            cid = cli_assert(case,0,state,category,text)
            assert 'Cerrando Local AI' in out
            expected_message = {'timeout_first_content':'El modelo no comenzó a responder',
                                'timeout_finish':'La transmisión no finalizó',
                                'protocolo_sse':'Error en el protocolo de transmisión'}.get(category)
            if expected_message: assert expected_message in out
            if text: assert text in out
            record.update({'state':state,'category':category,'partial_exact':True,'conversation_id_checked':bool(cid),'prepare_process':prep})
        if kind != 'cli': record.update(parse_json_output(out))
        record['process'] = proc
        if 'stop_' in name:
            time.sleep(.3)
        record['result'] = 'aprobado'
        record['sqlite'] = audit_db(case)
        expected_requests = (1 if expected not in ('completa',) else
                             3 if name in ('summary_valid', 'summary_timeout') else
                             2 if kind in ('gui', 'cli') else 1)
        if len(server.requests) != expected_requests:
            raise AssertionError('cantidad inesperada de solicitudes secundarias')
        if kind == 'gui' and name in ('memory_timeout','summary_timeout'):
            expected_stage = 'memoria' if name == 'memory_timeout' else 'resumen'
            assert any(x.get('timeout_categoria') == 'timeout_total' and x.get('timeout_etapa') == expected_stage
                       and x.get('estado_principal') == 'completa' and x.get('incidencia_secundaria') == '1'
                       for x in proc['perf'])
    except Exception:
        print('EVENTOS_SERVIDOR=' + json.dumps(server.events), flush=True)
        raise
    finally:
        server.close()
        record['server_stopped'] = not server.thread.is_alive() and server.httpd.fileno() == -1
        record['server_events'] = server.events
        record['request_types'] = server.requests
    return record


def operations(root):
    records = []
    for name,kind,mode,body,expected,overrides in [
        ('models_valid','models','valid',{'data':[{'id':'modelo-sintetico'}]},'completa',{}),
        ('models_total','models','normal_delay',{'data':[]},'timeout_total',{}),
        ('models_read','models','normal_delay',{'data':[]},'timeout_read',{'READ':'1','MODELS_TOTAL':'5'}),
        ('summary_read','normal','normal_delay',SUMMARY['body'],'timeout_read',{'READ':'1','SUMMARY_TOTAL':'5'}),
    ]:
        case = make_case(root,name)
        server = ControlledServer([{'kind':kind,'mode':mode,'body':body,'delay':4,
                                    'role':'modelos' if kind=='models' else 'resumen'}],case/'markers').start()
        try:
            out, proc = process(case,server.port,HERE/'operation_probe.py', ['models' if kind=='models' else 'summary',expected],overrides)
            r = parse_json_output(out)
            r.update({'scenario':name,'result':'aprobado','expected':expected,'evidence':'TCP real integrado en Local AI',
                      'process':proc,'server_pid':os.getpid(),'server_port':server.port,'timeouts':dict(BASE_TIMEOUTS,**overrides)})
        finally:
            server.close()
        r.update({'server_stopped':not server.thread.is_alive(),'server_events':server.events,'request_types':server.requests})
        records.append(r)
    return records


def refused(root):
    case = make_case(root, 'conexion_rechazada')
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.bind(('127.0.0.1', 0))  # Reservado, deliberadamente sin listen().
        port = sock.getsockname()[1]
        out, proc = process(case, port, HERE/'client_probe.py', ['conexion_rechazada','recepcion','none'])
        result = parse_json_output(out)
        result.update({'result':'aprobado','expected':'recepcion','evidence':'TCP real integrado en Local AI',
                       'process':proc,'server_port':port,'server_stopped':True,'timeouts':BASE_TIMEOUTS})
        return result
    finally:
        sock.close()


def independent_httpx(root):
    records = []
    case = make_case(root,'httpx_pool_independiente')
    server = ControlledServer([{'kind':'stream','mode':'hold_before','delay':4,'role':'cliente_independiente'}],case/'markers').start()
    try:
        out, proc = process(case,server.port,HERE/'independent_httpx.py',['pool'])
        result = parse_json_output(out)
        assert result['observed'] == 'PoolTimeout'
    finally:
        server.close()
    result.update({'scenario':'httpx_pool_independiente','result':'aprobado',
                   'evidence':'TCP real mediante cliente independiente','process':proc,
                   'server_stopped':not server.thread.is_alive(),'server_events':server.events,
                   'server_pid':os.getpid(),'server_port':server.port})
    records.append(result)
    case = make_case(root,'httpx_write_acotado')
    out, proc = process(case,0,HERE/'independent_httpx.py',['write'])
    result = parse_json_output(out)
    result.update({'scenario':'httpx_write_acotado',
                   'result':'aprobado' if result['observed']=='WriteTimeout' else 'no reproducido',
                   'evidence':'TCP real mediante cliente independiente','process':proc})
    records.append(result)
    return records


def continuity(root, direction):
    case = make_case(root,direction)
    plans = [{'kind':'stream','mode':'idle','delay':7,'role':'principal'},
             {'kind':'stream','mode':'valid','role':'continuacion','verify_continuation':True},
             dict(MEMORY_NONE,role='memoria')]
    server = ControlledServer(plans,case/'markers').start()
    pids=[]
    try:
        if direction=='cli_a_gui':
            pids.append(cli_prepare(case,server.port))
            out,proc = cli_run(case,server.port,'pregunta sintética\n/salir\n'); pids.append(proc)
            assert 'La recepción dejó de avanzar' in out and '  línea á\n' in out
            cid=cli_assert(case,0,'error','timeout_idle',PARTIAL)
            out,proc=process(case,server.port,HERE/'gui_probe.py',['continue','completa','none','valid',cid]); pids.append(proc)
            result=parse_json_output(out)
        else:
            out,proc=process(case,server.port,HERE/'gui_probe.py',['gui_idle','error','timeout_idle','partial']); pids.append(proc)
            result=parse_json_output(out)
            cid=generation(case)[0][1]
            out,proc=cli_run(case,server.port,f'/abrir {cid}\ncontinuar sintético\n/salir\n'); pids.append(proc)
            assert 'pregunta sintética' in out and '  línea á\n' in out
            cli_assert(case,1,'completa',None,PARTIAL)
        db = audit_db(case)
        assert [x['role'] for x in server.requests] == ['principal','continuacion','memoria']
        assert any(e['event'] == 'continuation_context_verified' for e in server.events)
    finally:
        server.close()
    return {'scenario':direction,'result':'aprobado','evidence':'TCP real integrado en Local AI','category':'timeout_idle',
            'sqlite':db,'processes':pids,'server_pid':os.getpid(),'server_port':server.port,'server_stopped':not server.thread.is_alive(),
            'server_events':server.events,'request_types':server.requests,'timeouts':BASE_TIMEOUTS,'gui_result':result}


def cli_interrupt(root, after):
    name = 'cli_interrupt_after' if after else 'cli_interrupt_before'
    case = make_case(root,name)
    server = ControlledServer([{'kind':'stream','mode':'hold_after' if after else 'hold_before',
                                'delay':10,'role':'principal'},
                               {'kind':'stream','mode':'valid','role':'continuacion',
                                'verify_continuation':after,'verify_no_previous':not after},
                               dict(MEMORY_NONE,role='memoria')],case/'markers').start()
    proc = None
    try:
        prep = cli_prepare(case,server.port)
        cmd = [str(PYTHON),'-B','-u',str(HERE/'cli_entrypoint.py')]
        proc = subprocess.Popen(cmd,cwd=case,env=child_env(case,server.port),stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE,stderr=subprocess.PIPE)
        proc.stdin.write('pregunta sintética\n'.encode()); proc.stdin.flush()
        received = b''
        marker = case/'markers'/('partial' if after else 'headers')
        deadline = time.monotonic()+15
        while time.monotonic()<deadline:
            if proc.poll() is not None: raise RuntimeError('CLI terminó antes de la interrupción')
            ready,_,_ = select.select([proc.stdout],[],[],.05)
            if ready: received += os.read(proc.stdout.fileno(),4096)
            if marker.exists() and (not after or PARTIAL.encode() in received): break
        else: raise RuntimeError('barrera de interrupción CLI no alcanzada')
        sent = time.monotonic()
        proc.send_signal(signal.SIGINT)
        try: out,err = proc.communicate(timeout=12)
        except subprocess.TimeoutExpired:
            proc.terminate()
            try: proc.communicate(timeout=3)
            except subprocess.TimeoutExpired: proc.kill(); proc.communicate(timeout=3)
            raise RuntimeError('CLI no terminó tras interrupción')
        assert proc.returncode in (-signal.SIGINT,130), f'salida inesperada tras interrupción: {proc.returncode}'
        cid = cli_assert(case,0,'cancelada',None,PARTIAL if after else '')
        time.sleep(.3)
        out, continuation = cli_run(case,server.port,f'/abrir {cid}\ncontinuar sintético\n/salir\n')
        assert 'Cerrando Local AI' in out
        cli_assert(case,1,'completa',None,PARTIAL)
        assert any(e['event'] == ('continuation_context_verified' if after else 'unanswered_prompt_excluded') for e in server.events)
        assert [x['role'] for x in server.requests] == ['principal','continuacion','memoria']
        db = audit_db(case)
    finally:
        try:
            if proc is not None and proc.poll() is None:
                proc.terminate()
                try: proc.communicate(timeout=3)
                except subprocess.TimeoutExpired: proc.kill(); proc.communicate(timeout=3)
        finally:
            server.close()
    return {'scenario':name,'result':'aprobado','evidence':'TCP real integrado en Local AI',
            'state':'cancelada','category':None,'stop_signal':'SIGINT','partial_exact':True,
            'client_interrupt_monotonic':sent,'conversation_id_checked':bool(cid),'sqlite':db,
            'processes':[prep,{'pid':proc.pid,'returncode':proc.returncode},continuation],
            'server_pid':os.getpid(),'server_port':server.port,'server_stopped':not server.thread.is_alive(),
            'server_events':server.events,'request_types':server.requests,'timeouts':BASE_TIMEOUTS}


def main():
    root = new_root()
    print('DIRECTORIO_VALIDACION=' + str(root), flush=True)
    specs = [
        ('valid','client','valid','completa','partial',{}),
        ('header_delay','client','header_delay','timeout_first_content','none',{}),
        ('first_delay','client','first_delay','timeout_first_content','none',{}),
        ('heartbeats','client','heartbeats','timeout_first_content','none',{}),
        ('empty_metadata','client','empty_metadata','timeout_first_content','none',{}),
        ('idle','client','idle','timeout_idle','partial',{}),
        ('idle_heartbeats','client','idle_heartbeats','timeout_idle','partial',{}),
        ('long','client','long','completa','long',{}),
        ('finish','client','finish','timeout_finish','partial',{}),
        ('finish_eof','client','finish_eof','completa','none',{}),
        ('invalid_json','client','invalid_json','protocolo_sse','none',{}),
        ('invalid_structure','client','invalid_structure','protocolo_sse','none',{}),
        ('premature','client','premature','protocolo_sse','none',{}),
        ('premature_partial','client','premature_partial','protocolo_sse','partial',{}),
        ('server_error','client','server_error','recepcion','none',{}),
        ('http_error','client','http_error','recepcion','none',{}),
        ('disconnect','client','disconnect','red_o_eof','partial',{}),
        ('stop_before','client','hold_before','cancelada','none',{}),
        ('stop_after','client','hold_after','cancelada','partial',{}),
        ('gui_valid','gui','valid','completa','valid',{}),
        ('gui_first','gui','first_delay','timeout_first_content','none',{}),
        ('gui_idle','gui','idle','timeout_idle','partial',{}),
        ('gui_finish','gui','finish','timeout_finish','partial',{}),
        ('gui_protocol','gui','protocol_partial','protocolo_sse','partial',{}),
        ('gui_stop_before','gui','hold_before','cancelada','none',{}),
        ('gui_stop_after','gui','hold_after','cancelada','partial',{}),
        ('cli_valid','cli','valid','completa','partial',{}),
        ('cli_first','cli','first_delay','timeout_first_content','none',{}),
        ('cli_finish','cli','finish','timeout_finish','partial',{}),
        ('cli_protocol','cli','protocol_partial','protocolo_sse','partial',{}),
        ('memory_valid','gui','valid','completa','valid',{}),
        ('memory_timeout','gui','valid','completa','valid',{}),
        ('summary_valid','gui','valid','completa','valid',{}),
        ('summary_timeout','gui','valid','completa','valid',{}),
    ]
    records=[]
    current='inicio'
    try:
        for spec in specs:
            current=spec[0]
            r = run_one(root,spec); records.append(r)
            elapsed = r.get('seconds', r.get('process', {}).get('seconds'))
            print(f"{r['scenario']}: {r['result']} {r.get('category')} {elapsed}s",flush=True)
        current='conexion_rechazada'
        r=refused(root); records.append(r); print(f"{r['scenario']}: {r['result']} {r['category']}",flush=True)
        current='operaciones_secundarias'
        for r in operations(root):
            records.append(r); print(f"{r['scenario']}: {r['result']} {r['category']} {r['seconds']}s",flush=True)
        for direction in ('cli_a_gui','gui_a_cli'):
            current=direction
            r=continuity(root,direction); records.append(r); print(f"{r['scenario']}: {r['result']}",flush=True)
        for after in (False, True):
            current='cli_interrupt_after' if after else 'cli_interrupt_before'
            r=cli_interrupt(root,after); records.append(r); print(f"{r['scenario']}: {r['result']}",flush=True)
        current='httpx_independiente'
        for r in independent_httpx(root):
            records.append(r); print(f"{r['scenario']}: {r['result']} {r['observed']}",flush=True)
    except Exception as exc:
        record={'scenario':current, 'result':'fallido',
                'diagnostic':str(exc)[:300], 'evidence':'TCP real integrado en Local AI'}
        records.append(record)
        print('VALIDACION_DETENIDA=' + record['diagnostic'],flush=True)
        returncode=1
    else:
        returncode=0
    (root/'evidencia.json').write_text(json.dumps({'records':records},ensure_ascii=False,indent=2),encoding='utf-8')
    print('EVIDENCIA=' + str(root/'evidencia.json'),flush=True)
    return returncode

if __name__=='__main__':
    sys.exit(main())
