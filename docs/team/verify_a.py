"""A 的可复跑验收：隔离临时库，不写现场数据。python docs/team/verify_a.py"""
import sys
import sqlite3
import tempfile
from pathlib import Path
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from booksync.core.infrastructure.db.connection import init_schema
from booksync.core.infrastructure.storage.repo import SqliteScanRepository, SqliteLocationRepository, LocalFileStorage
from booksync.core.domain.stocktake.service.scan_service import ScanService
from booksync.core.domain.stocktake.service.query_service import QueryService
from booksync.core.domain.stocktake.service.action_service import ActionService
from booksync.core.domain.stocktake.model.entity import Observation
from booksync.core.domain.stocktake.model.valobj import BarcodeHit
from booksync.core.domain.stocktake.model.enums import ActionType
from booksync.core.types.exception import InvalidInputError


def verify():
    conn = sqlite3.connect(':memory:',check_same_thread=False); conn.row_factory = sqlite3.Row
    init_schema(conn)
    conn.executescript("""
      INSERT INTO floors(floor) VALUES(4);
      INSERT INTO stacks(stack_id,stack_no,floor) VALUES(1,25,4);
      INSERT INTO sides(side_id,stack_id,code) VALUES(1,1,'A');
      INSERT INTO cells(cell_id,side_id,col_no,row_no,code) VALUES
        (1,1,2,3,'25A-2-3'),(2,1,2,4,'25A-2-4');
    """)
    scans=SqliteScanRepository(conn); locations=SqliteLocationRepository(conn)
    class Barcode:
        hits=()
        def read(self, image): return self.hits
    barcode=Barcode()
    with tempfile.TemporaryDirectory() as tmp:
        service=ScanService(LocalFileStorage(Path(tmp)),locations,scans,barcode)
        s=service.submit(b'no-code-photo',manual_code='25a-2-3')
        assert s.status.value=='queued' and s.cell_code=='25A-2-3'
        assert service.submit(b'no-code-no-input').is_rejected
        try: service.submit(b'invalid',manual_code='99Z-9-9')
        except InvalidInputError: pass
        else: raise AssertionError('invalid manual accepted')
        barcode.hits=(BarcodeHit('25A-2-4',300,0,0),)
        conflict=service.submit(b'conflict',manual_code='25A-2-3')
        assert conflict.is_rejected and conflict.cell_code=='25A-2-4'
        assert '25A-2-3' in conflict.reject_reasons[0].message
        assert service.rescue_with_code(conflict.scan_id,'25A-2-3').status.value=='queued'
        assert service.submit(b'barcode-only').cell_code=='25A-2-4'
        barcode.hits=(BarcodeHit('25A-2-4',130,0,0),)
        assert service.submit(b'small',manual_code='25A-2-3').is_rejected
        barcode.hits=(BarcodeHit('25A-2-4',300,0,0),BarcodeHit('25A-2-3',400,0,1))
        assert service.submit(b'multi').is_rejected
        scans.finish(s.scan_id,[Observation(None,s.scan_id,20,'I247.57',cutter_raw='Z877',volume_raw='(1)',title_raw='测试书')],1)
        obs=scans.observations_of(s.scan_id)[0]; actions=ActionService(scans)
        actions.record(s.scan_id,obs.obs_id,ActionType.UNREADABLE)
        query=QueryService(scans,locations)
        try:
            from fastapi import FastAPI
            from fastapi.testclient import TestClient
            from booksync.core.trigger.http import scan_controller, query_controller, action_controller
        except ImportError:
            print('SKIP HTTP: install fastapi/httpx/python-multipart or use D:/conda/python.exe')
        else:
            app=FastAPI()
            app.include_router(scan_controller.build_router(query=query,scan_service=service,files=service.files,locations=locations))
            app.include_router(query_controller.build_router(query=query,scans=scans,locations=locations,engine='test',reconcile=None))
            app.include_router(action_controller.build_router(actions=actions,scans=scans,locations=locations))
            if '--serve' in sys.argv:
                from fastapi.staticfiles import StaticFiles
                import uvicorn
                app.mount('/',StaticFiles(directory=ROOT/'booksync/web',html=True))
                uvicorn.run(app,host='127.0.0.1',port=8766)
                return
            client=TestClient(app)
            assert client.get('/api/v1/field-checks').json()['pending']==1
            assert client.get('/api/v1/field-checks?page=0').status_code==422
            assert client.get('/api/v1/field-checks?side=99Z').status_code==404
            barcode.hits=()
            response=client.post('/api/v1/scans', files={'image':('real.jpg',(ROOT/'data/book/25A3-2.jpg').read_bytes(),'image/jpeg')},data={'manual_code':'25A-2-4'})
            assert response.status_code==200, response.text
            assert response.json()['status']=='queued' and response.json()['cell_code']=='25A-2-4'
            assert client.post('/api/v1/scans',files={'image':('x.jpg',b'x','image/jpeg')},data={'manual_code':'99Z-9-9'}).status_code==400
            second_id = response.json()['scan_id']
            scans.finish(second_id, [Observation(None, second_id, 10, 'I247.57', cutter_raw='Z879')], 1)
            second = scans.observations_of(second_id)[0]
            second_mark = actions.record(second_id, second.obs_id, ActionType.UNREADABLE)
            for page, expected_cell in [(1, '25A-2-3'), (2, '25A-2-4')]:
                listing = client.get('/api/v1/field-checks', params={'page': page, 'page_size': 1})
                assert listing.status_code == 200, listing.text
                assert listing.json()['total'] == 2
                assert [item['cell_code'] for item in listing.json()['items']] == [expected_cell]

            confirmation = client.post(
                f'/api/v1/scans/{s.scan_id}/observations/{obs.obs_id}/actions',
                json={'type': 'confirm'},
            )
            assert confirmation.status_code == 200, confirmation.text
            assert client.get('/api/v1/field-checks').json()['pending'] == 1
            action_id = confirmation.json()['action_id']
            undone = client.post(f'/api/v1/scans/{s.scan_id}/actions/{action_id}/revoke', json={})
            assert undone.status_code == 200, undone.text
            assert client.get('/api/v1/field-checks').json()['pending'] == 2
            actions.revoke(second_id, second_mark.action_id)
            print('OK HTTP: photo submit (barcode stub; no OCR), two-page order, confirm/revoke, invalid inputs')

        result=query.field_checks(s.round_id)
        assert result['pending']==1 and result['items'][0]['volume_raw']=='(1)'
        correction=actions.record(s.scan_id,obs.obs_id,ActionType.CORRECT,corrected_call_no='I247.57/Z878')
        assert query.field_checks(s.round_id)['pending']==0
        assert query.field_checks(s.round_id,include_resolved=True)['items'][0]['corrected_call_no']=='I247.57/Z878'
        assert query.scan_detail(s.scan_id).corrections[obs.obs_id]=='I247.57/Z878'
        actions.revoke(s.scan_id,correction.action_id)
        assert query.field_checks(s.round_id)['pending']==1
        assert not query.scan_detail(s.scan_id).corrections
        # Superseded photos must never stay in the current-round checklist.
        scans.finish(conflict.scan_id,[Observation(None,conflict.scan_id,10,'I247.57',cutter_raw='Z879')],1)
        assert query.field_checks(s.round_id)['total']==0
    conn.close()
    print('OK: manual, conflict/rescue, 200px/multi-code gates, correction/revoke, superseded exclusion')

if __name__=='__main__': verify()
