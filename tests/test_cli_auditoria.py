"""Indicadores históricos y Ctrl-C de CLI con datos temporales."""
import asyncio
from contextlib import redirect_stdout
import io
import os
from pathlib import Path
import select
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

import main as cli
from backend.database import Database
from backend.generation_store import GenerationStore
import test_persistencia_integrada_cli as fixture_cli

VALIDACION = Path(__file__).resolve().parent / 'validation'
sys.path.insert(0, str(VALIDACION))
from controlled_server import ControlledServer
from isolated_environment import PYTHON, child_env, make_case
from run_validation import cli_prepare


class HistorialCLI(unittest.TestCase):
    def setUp(self):
        self.f = fixture_cli.PruebasPersistenciaIntegrada('test_finalizacion_cli_idempotente')
        self.f.setUp()

    def tearDown(self):
        try:
            with self.f.db.connect() as c:
                self.assertEqual(c.execute('PRAGMA integrity_check').fetchone(), ('ok',))
                self.assertEqual(c.execute('PRAGMA foreign_key_check').fetchall(), [])
        finally:
            self.f.tearDown()

    def test_reapertura_indicadores_y_contexto_sin_contaminacion(self):
        cid = self.f.db.create_conversation('historial sintético')
        store = GenerationStore(self.f.db)
        store.iniciar('sin', cid, 'pregunta sin respuesta')
        store.finalizar('sin', cid, 'cancelada', '')
        store.iniciar('parcial', cid, 'pregunta con respuesta')
        store.finalizar('parcial', cid, 'cancelada', '  parcial á\n')
        store.iniciar('timeout', cid, 'pregunta timeout')
        store.finalizar('timeout', cid, 'error', 'respuesta parcial', 'timeout_idle')
        store.iniciar('protocolo', cid, 'pregunta protocolo')
        store.finalizar('protocolo', cid, 'error', '', 'protocolo_sse')
        app, modelo = self.f.construir([(['respuesta nueva'], None)])
        salida = self.f.ejecutar_cli(app, [f'/abrir {cid}', 'continuar', '/salir'])
        self.assertIn('Tú > pregunta sin respuesta\n[Generación detenida]', salida)
        self.assertIn('IA >   parcial á\n\n[Generación detenida]', salida)
        self.assertIn('[La recepción dejó de avanzar. Se agotó el tiempo de espera.]', salida)
        self.assertIn('[Error en el protocolo de transmisión.]', salida)
        self.assertEqual(salida.count('[Generación detenida]'), 2)
        contexto = modelo.contextos[0]
        self.assertNotIn('pregunta sin respuesta', [m['content'] for m in contexto])
        self.assertIn({'role': 'assistant', 'content': '  parcial á\n'}, contexto)
        self.assertFalse(any('Generación detenida' in m['content'] or 'Error en el protocolo' in m['content'] for m in contexto))
        self.assertEqual(self.f.db.get_messages(cid)[:4], [('user', 'pregunta sin respuesta'),
                         ('user', 'pregunta con respuesta'), ('assistant', '  parcial á\n'),
                         ('user', 'pregunta timeout')])

    def test_base_historica_muestra_mensajes_sin_migrar(self):
        antigua = Database(os.path.join(self.f.tmp.name, 'antigua.sqlite'))
        try:
            cid = antigua.create_conversation('anterior')
            antigua.save_message(cid, 'user', 'hola')
            antigua.save_message(cid, 'assistant', 'respuesta histórica')
            salida = io.StringIO()
            with redirect_stdout(salida):
                cli._mostrar_historial_cli(type('Conversacion', (), {'db': antigua})(), cid)
            self.assertIn('IA > respuesta histórica', salida.getvalue())
            self.assertNotIn('[Generación', salida.getvalue())
            self.assertFalse(GenerationStore(antigua).disponible())
        finally:
            antigua.close()

    def test_cancelacion_sin_esquema_no_promete_guardado(self):
        salida = io.StringIO()
        with redirect_stdout(salida):
            cli._informar_cancelacion_cli(None, 'g', 1, 'parcial')
        self.assertIn('Generación detenida', salida.getvalue())
        self.assertNotIn('parcial se guardó', salida.getvalue())

    def test_cancelacion_no_confirma_parcial_si_ya_existia_otro_estado(self):
        cid = self.f.db.create_conversation('terminal')
        store = GenerationStore(self.f.db)
        store.iniciar('terminal', cid, 'pregunta')
        store.finalizar('terminal', cid, 'completa', 'respuesta previa')
        salida = io.StringIO()
        with redirect_stdout(salida):
            cli._informar_cancelacion_cli(store, 'terminal', cid, 'otro parcial')
        self.assertIn('No se pudo confirmar el estado de cancelación', salida.getvalue())
        self.assertNotIn('La respuesta parcial se guardó.', salida.getvalue())
        self.assertEqual(store.obtener('terminal', cid)[4], 'completa')
        self.assertEqual(self.f.db.get_messages(cid), [('user', 'pregunta'), ('assistant', 'respuesta previa')])

    def test_cancelacion_no_confirma_un_parcial_distinto_ya_guardado(self):
        cid = self.f.db.create_conversation('terminal')
        store = GenerationStore(self.f.db)
        store.iniciar('cancelada', cid, 'pregunta')
        store.finalizar('cancelada', cid, 'cancelada', 'parcial previo')
        salida = io.StringIO()
        with redirect_stdout(salida):
            cli._informar_cancelacion_cli(store, 'cancelada', cid, 'parcial diferente')
        self.assertIn('No se pudo confirmar el guardado', salida.getvalue())
        self.assertNotIn('La respuesta parcial se guardó.', salida.getvalue())
        self.assertEqual(self.f.db.get_messages(cid), [('user', 'pregunta'), ('assistant', 'parcial previo')])

    def test_errores_inesperados_del_punto_de_entrada_no_se_ocultan(self):
        repo = Path(__file__).resolve().parents[1]
        codigo = ("import asyncio,runpy; from unittest.mock import patch; "
                  "p=patch.object(asyncio,'run',side_effect=RuntimeError('fallo inesperado')); "
                  "p.start(); runpy.run_path('" + str(repo / 'main.py') + "',run_name='__main__')")
        env = {'HOME': self.f.tmp.name, 'PATH': '/usr/bin:/bin', 'PYTHONPATH': str(repo),
               'PYTHON_DOTENV_DISABLED': '1'}
        proceso = subprocess.run([str(repo / 'venv/bin/python'), '-B', '-c', codigo],
                                 cwd=self.f.tmp.name, env=env, capture_output=True, text=True, timeout=10)
        self.assertNotEqual(proceso.returncode, 0)
        self.assertIn('RuntimeError: fallo inesperado', proceso.stderr)


class CtrlCProcesoCLI(unittest.TestCase):
    def test_ctrl_c_con_y_sin_parcial_y_fallo_persistencia(self):
        for partial, fail in ((False, False), (True, False), (True, True)):
            with self.subTest(parcial=partial, fallo_guardado=fail), tempfile.TemporaryDirectory() as tmp:
                case = make_case(Path(tmp).resolve(), 'caso')
                stream = {'kind': 'stream', 'mode': 'hold_after' if partial else 'hold_before', 'delay': 10}
                server = ControlledServer([stream], case / 'markers').start()
                proc = None
                try:
                    cli_prepare(case, server.port)
                    if fail:
                        with sqlite3.connect(case / 'data/conversations.db') as con:
                            con.execute("CREATE TRIGGER fallo_cli BEFORE UPDATE ON generations BEGIN SELECT RAISE(ABORT, 'fallo sintético'); END")
                    cmd = [str(PYTHON), '-B', '-u', str(VALIDACION / 'cli_entrypoint.py')]
                    proc = subprocess.Popen(cmd, cwd=case, env=child_env(case, server.port), stdin=subprocess.PIPE,
                                            stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                    proc.stdin.write('pregunta sintética\n'.encode()); proc.stdin.flush()
                    data = b''
                    marker = case / 'markers' / ('partial' if partial else 'headers')
                    limit = time.monotonic() + 12
                    while time.monotonic() < limit:
                        if proc.poll() is not None:
                            self.fail('CLI terminó antes de recibir Ctrl-C')
                        ready, _, _ = select.select([proc.stdout], [], [], .05)
                        if ready:
                            data += os.read(proc.stdout.fileno(), 4096)
                        if marker.exists() and (not partial or '  línea á\n'.encode() in data):
                            break
                    else:
                        self.fail('No se alcanzó la barrera de recepción')
                    proc.send_signal(signal.SIGINT)
                    salida, errores = proc.communicate(timeout=12)
                    texto = (data + salida).decode('utf-8')
                    self.assertEqual(proc.returncode, 130)
                    diagnostico = texto + errores.decode('utf-8')
                    self.assertNotIn('Traceback', diagnostico)
                    self.assertNotIn('CancelledError', diagnostico)
                    self.assertNotIn('KeyboardInterrupt', diagnostico)
                    self.assertIn('Generación detenida.', texto)
                    self.assertEqual('La respuesta parcial se guardó.' in texto, partial and not fail)
                    if fail:
                        self.assertIn('No se pudo guardar la respuesta parcial', texto)
                    with sqlite3.connect(case / 'data/conversations.db') as con:
                        self.assertEqual(con.execute('PRAGMA integrity_check').fetchone(), ('ok',))
                        self.assertEqual(con.execute('PRAGMA foreign_key_check').fetchall(), [])
                        status, rid = con.execute('SELECT status,response_message_id FROM generations').fetchone()
                        self.assertEqual(status, 'generando' if fail else 'cancelada')
                        self.assertEqual(bool(rid), partial and not fail)
                        if rid:
                            self.assertEqual(con.execute('SELECT content FROM messages WHERE id=?', (rid,)).fetchone(), ('  línea á\n',))
                        self.assertEqual(con.execute("SELECT count(*) FROM messages WHERE role='assistant' AND content=''").fetchone(), (0,))
                finally:
                    if proc is not None and proc.poll() is None:
                        proc.terminate()
                        try:
                            proc.communicate(timeout=3)
                        except subprocess.TimeoutExpired:
                            proc.kill(); proc.communicate(timeout=3)
                    server.close()


if __name__ == '__main__':
    unittest.main()
