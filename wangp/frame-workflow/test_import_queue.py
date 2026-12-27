import asyncio
import importlib.util
import io
import json
from pathlib import Path
import sys
import tempfile
import threading
import time
from unittest.mock import patch

from fastapi.testclient import TestClient
from PIL import Image

sys.path.insert(0,str(Path(__file__).resolve().parent))
import engine
spec=importlib.util.spec_from_file_location('staged_server',Path(__file__).with_name('server.py'))
server=importlib.util.module_from_spec(spec)
sys.modules[spec.name]=server
spec.loader.exec_module(server)

started=[]
running=0
peak=0
release=threading.Event()

class FakeWorkflow:
    def __init__(self,history,project,*_):
        self.db=history
        self.project=project
    async def run(self):
        global running,peak
        running+=1
        peak=max(peak,running)
        started.append(self.project['name'])
        self.project.update(status='rendering',phase='模拟任务执行中')
        self.db.save(self.project)
        try:
            if self.project['name']=='first':
                while not release.is_set():await asyncio.sleep(.01)
            await asyncio.sleep(.03)
            self.project.update(status='done',phase='完成')
            self.db.save(self.project)
        finally:running-=1

buf=io.BytesIO()
Image.new('RGB',(16,16),'teal').save(buf,'PNG')
image=buf.getvalue()
headers={'X-Frame-Workflow':'1'}
def files(n):return [('files',(f'{i:03}.png',image,'image/png')) for i in range(n)]
def fast_prepare(scratch,original,normalized,canvas):
    normalized.write_bytes(image)
    scratch.replace(original)
    time.sleep(.002)
def wait_for(client,key,state):
    for _ in range(300):
        current=client.get('/api/projects/'+key).json()
        if current['status']==state:return current
        time.sleep(.01)
    raise AssertionError(current['status'])

with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as temporary, \
        patch.object(server,'RUNS',Path(temporary)),patch.object(server,'Workflow',FakeWorkflow), \
        patch.object(engine,'prepare_image',fast_prepare):
    with TestClient(server.app,base_url='http://127.0.0.1:7862') as client:
        assert client.get('/api/capabilities').json()['reserved_imports']
        first=client.post('/api/projects',data={'name':'first'},files=files(2),headers=headers)
        assert first.status_code==201,first.text
        wait_for(client,first.json()['id'],'rendering')
        queued=[]
        for name,count in [('second',75),('third',2)]:
            options={'name':name,'resolution':'832x480','image_count':count}
            response=client.post('/api/projects/reserve',json=options,headers=headers)
            assert response.status_code==201,response.text
            project=response.json();key=project['id']
            assert project['status']=='preparing' and not project['images']
            assert any(row['id']==key and row['status']=='preparing' for row in client.get('/api/projects').json())
            assert client.post('/api/projects/'+key+'/run',json={},headers=headers).status_code==409
            assert client.post('/api/projects/'+key+'/uploading',headers=headers).json()['status']=='uploading'
            assert client.post('/api/projects/'+key+'/uploading',headers=headers).status_code==409
            response=client.post('/api/projects',data={'reserved_id':key,'preserve_order':'true'},files=files(count),headers=headers)
            assert response.status_code==201,response.text
            assert response.json()['id']==key and response.json()['status']=='queued'
            assert len(response.json()['images'])==count and response.json()['import_progress']['processed']==count
            assert not response.json()['import_pending']
            queued.append(key)
            assert started==['first'] and peak==1
        assert [server.history.get(key)['status'] for key in queued]==['queued','queued']
        release.set()
        wait_for(client,queued[-1],'done')
        assert started==['first','second','third'] and peak==1,started
        retry=client.post('/api/projects/reserve',json={'name':'retry','resolution':'832x480','image_count':2},headers=headers).json()
        key=retry['id']
        client.post('/api/projects/'+key+'/uploading',headers=headers)
        with patch.object(server,'MAX_BYTES',1):
            failed=client.post('/api/projects',data={'reserved_id':key},files=files(2),headers=headers)
        assert failed.status_code==400
        assert client.get('/api/projects/'+key).json()['status']=='error'
        assert client.post('/api/projects/'+key+'/uploading',headers=headers).status_code==200
        recovered=client.post('/api/projects',data={'reserved_id':key},files=files(2),headers=headers)
        assert recovered.status_code==201,recovered.text
        wait_for(client,key,'done')
        assert peak==1
        assert client.post('/api/projects',data={'reserved_id':key},files=files(2),headers=headers).status_code==409
        pending=client.post('/api/projects/reserve',json={'resolution':'832x480','image_count':2},headers=headers).json()
    with TestClient(server.app,base_url='http://127.0.0.1:7862') as client:
        resumed=client.get('/api/projects/'+pending['id']).json()
        assert resumed['status']=='error' and resumed['import_pending']
        assert client.post('/api/projects/'+pending['id']+'/run',json={},headers=headers).status_code==409
print('PASS: durable project before upload, 75-image import while another task runs, duplicate upload prevention, FIFO queue, one active task, failed import retry, interrupted import recovery')
