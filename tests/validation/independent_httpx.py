"""Pruebas HTTPX independientes; no representan la arquitectura de Local AI."""
import asyncio
import json
import os
from pathlib import Path
import socket
import sys
import threading
import time
import httpx

case = Path(os.environ['VALIDATION_CASE'])
assert Path.cwd().resolve() == case.resolve() and not case.is_symlink()
mode = sys.argv[1]

async def pool():
    url = 'http://127.0.0.1:' + os.environ['LM_STUDIO_PORT'] + '/v1'
    start = time.monotonic()
    timeout = httpx.Timeout(connect=2,write=2,read=2,pool=.4)
    limits = httpx.Limits(max_connections=1,max_keepalive_connections=1)
    async with httpx.AsyncClient(timeout=timeout,limits=limits,trust_env=False) as client:
        async with client.stream('POST',url+'/chat/completions',json={'stream':True}) as response:
            assert response.status_code == 200
            try:
                await client.get(url+'/models')
            except httpx.PoolTimeout:
                category = 'PoolTimeout'
            else:
                raise AssertionError('no venció el pool independiente')
    await asyncio.sleep(.1)
    assert not [t for t in asyncio.all_tasks() if t is not asyncio.current_task() and not t.done()]
    print(json.dumps({'mode':mode,'observed':category,'seconds':round(time.monotonic()-start,3),
                      'pending_tasks':0,'payload_bytes':0}))

async def write_attempt():
    listener=socket.socket(socket.AF_INET,socket.SOCK_STREAM)
    listener.bind(('127.0.0.1',0)); listener.listen(1); listener.settimeout(4)
    port=listener.getsockname()[1]
    release=threading.Event(); accepted=threading.Event(); errors=[]
    def serve():
        try:
            conn,_=listener.accept()
            with conn:
                accepted.set()
                release.wait(3)
        except OSError as exc:
            errors.append(type(exc).__name__)
    thread=threading.Thread(target=serve,name='bounded-write-server')
    thread.start(); start=time.monotonic(); observed='completa'
    try:
        async with httpx.AsyncClient(trust_env=False,timeout=httpx.Timeout(connect=2,write=.3,read=.6,pool=1)) as client:
            try:
                await client.post(f'http://127.0.0.1:{port}/v1/chat/completions',content=b'x'*(1024*1024))
            except httpx.TimeoutException as exc:
                observed=type(exc).__name__
            except httpx.RequestError as exc:
                observed=type(exc).__name__
    finally:
        release.set(); thread.join(timeout=4); listener.close()
    assert accepted.is_set() and not thread.is_alive() and not errors
    await asyncio.sleep(.1)
    assert not [t for t in asyncio.all_tasks() if t is not asyncio.current_task() and not t.done()]
    print(json.dumps({'mode':mode,'observed':observed,'seconds':round(time.monotonic()-start,3),
                      'pending_tasks':0,'payload_bytes':1024*1024,'listener_stopped':True}))

asyncio.run(pool() if mode=='pool' else write_attempt())
