from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import select, text

from app.auth import User, current_user
from app.db import Artifact, Membership, Offer, Run, Session, engine, now
from app.main import app
from app.worker import claim, process, recover


def run_job(identifier):
    with Session() as db:
        row=db.get(Run,identifier)
        row.state='running';row.started_at=row.heartbeat_at=now()
        db.commit()
    process(identifier)


def test_unauthenticated_and_openapi():
    app.dependency_overrides.clear()
    with TestClient(app) as c:
        assert c.get('/api/v1/me').status_code==401
        assert c.get('/api/v1/aggregations').status_code==401
        spec=c.get('/openapi.json').json()
        assert spec['paths']['/api/v1/runs']['post']['responses']['202']
        assert spec['components']['securitySchemes']['HTTPBearer']


def test_reference_worker_artifacts_restart_and_access(client,aggregation):
    source=client.post(f'/api/v1/inputs/reference/wdp?aggregation_id={aggregation}')
    assert source.status_code==201,source.text
    content=source.json()
    assert client.get(f"/api/v1/inputs/{content['id']}/download").content.startswith(b'set')
    response=client.post('/api/v1/runs',json={'aggregation_id':aggregation,'model':'wdp','input_id':content['id']})
    assert response.status_code==202,response.text
    identifier=response.json()['id']
    with Session() as db:
        assert claim(db)==identifier
    process(identifier)
    row=client.get(f'/api/v1/runs/{identifier}').json()
    assert row['state']=='succeeded',row.get('error')
    assert row['result']['objective']==pytest.approx(270.27)
    assert row['snapshot']['dataset']==content['dataset']
    artifacts=client.get(f'/api/v1/runs/{identifier}/artifacts').json()
    assert {x['name'] for x in artifacts}>={'snapshot.json','input.inc','effective.inc','result.json','solver.log'}
    with TestClient(app) as reopened:
        assert reopened.get(f'/api/v1/runs/{identifier}').json()['result']==row['result']
    app.dependency_overrides[current_user]=lambda:User('foreign-subject','Stranger')
    assert client.get(f'/api/v1/runs/{identifier}').status_code==404
    assert client.get(f'/api/v1/inputs/{content["id"]}').status_code==404
    assert client.get(f'/api/v1/runs/{identifier}/artifacts/{artifacts[0]["id"]}').status_code==404
    app.dependency_overrides[current_user]=lambda:client.user


def test_bgp_confirmation_concurrency_and_wdp_flow(client,aggregation):
    source=client.post(f'/api/v1/inputs/reference/bgp1_det?aggregation_id={aggregation}').json()
    response=client.post('/api/v1/runs',json={'aggregation_id':aggregation,'model':'bgp','input_id':source['id'],
        'params':{'start_at':'2026-11-01T00:00:00+01:00','seed':72,'time_limit':120}})
    assert response.status_code==202,response.text
    identifier=response.json()['id']
    run_job(identifier)
    job=client.get(f'/api/v1/runs/{identifier}').json()
    assert job['state']=='succeeded',job.get('error')
    proposals=client.get(f'/api/v1/runs/{identifier}/proposals').json()
    assert proposals and {'buy','sell'}=={p['direction'] for p in proposals}
    assert client.get(f'/api/v1/offers?aggregation_id={aggregation}').json()==[]
    ids=[p['id'] for p in proposals]
    def confirm():
        result=client.post(f'/api/v1/runs/{identifier}/confirm',json={'proposal_ids':ids})
        assert result.status_code==200,result.text
        return {r['id'] for r in result.json()}
    with ThreadPoolExecutor(max_workers=2) as pool:
        first,second=list(pool.map(lambda _:confirm(),range(2)))
    assert first==second
    offers=client.get(f'/api/v1/offers?aggregation_id={aggregation}').json()
    assert len(offers)==len(ids)
    selected=proposals[0]
    opposite='sell' if selected['direction']=='buy' else 'buy'
    price=selected['price']-.01 if opposite=='sell' else selected['price']+.01
    offer=client.post('/api/v1/offers',json={'aggregation_id':aggregation,'slot':selected['slot'],'direction':opposite,
        'prosumer':'counterparty','minimum':0,'maximum':selected['quantity'],'price':max(0,price)})
    assert offer.status_code==201,offer.text
    wdp=client.post('/api/v1/runs',json={'aggregation_id':aggregation,'model':'wdp','catalog_slot':selected['slot']})
    assert wdp.status_code==202,wdp.text
    run_job(wdp.json()['id'])
    cleared=client.get(f"/api/v1/runs/{wdp.json()['id']}").json()
    assert cleared['state']=='succeeded',cleared.get('error')
    assert cleared['result']['quantity']==pytest.approx(selected['quantity'])
    assert all('offer_id' in r for r in cleared['result']['sales']+cleared['result']['purchases'])


def test_cancel_recovery_retry_and_member_permissions(client,aggregation):
    source=client.post(f'/api/v1/inputs/reference/wdp?aggregation_id={aggregation}').json()
    row=client.post('/api/v1/runs',json={'aggregation_id':aggregation,'model':'wdp','input_id':source['id']}).json()
    assert client.post(f'/api/v1/runs/{row["id"]}/cancel').json()['state']=='cancelled'
    retried=client.post(f'/api/v1/runs/{row["id"]}/retry').json()
    assert retried['parent_id']==row['id']
    with Session() as db:
        claimed=claim(db)
        assert claimed==retried['id']
        recover(db)
    assert client.get(f'/api/v1/runs/{claimed}').json()['state']=='interrupted'
    outsider=f'test-prosumer-{uuid4()}'
    assert client.post(f'/api/v1/aggregations/{aggregation}/members',json={'subject':outsider}).status_code==201
    app.dependency_overrides[current_user]=lambda:User(outsider,'Prosumer')
    assert client.post('/api/v1/runs',json={'aggregation_id':aggregation,'model':'wdp','dataset':source['dataset']}).status_code==403
    assert client.get(f'/api/v1/inputs/{source["id"]}').status_code==404
    assert client.post('/api/v1/offers',json={'aggregation_id':aggregation,'prosumer':'another','slot':'2026-11-01T00:00:00Z','direction':'buy','minimum':0,'maximum':1,'price':.2}).status_code==403
    app.dependency_overrides[current_user]=lambda:client.user


def test_invalid_input_and_resource_overlay(client,aggregation):
    assert client.post('/api/v1/runs',json={'aggregation_id':aggregation,'model':'wdp'}).status_code==422
    invalid=client.post(f'/api/v1/inputs/upload?aggregation_id={aggregation}&model=wdp',files={'file':('invalid.inc',b'$include "other.inc";')})
    assert invalid.status_code==422
    source=client.post(f'/api/v1/inputs/reference/wdp?aggregation_id={aggregation}').json()
    resource=client.post('/api/v1/resources',json={'aggregation_id':aggregation,'kind':'tariff','name':'Price overrides','payload':{'parameters':{'pp':{'i1':.55}}}}).json()
    response=client.post('/api/v1/runs',json={'aggregation_id':aggregation,'model':'wdp','input_id':source['id'],'resource_ids':[resource['id']]})
    assert response.status_code==202,response.text
    assert response.json()['snapshot']['dataset']['parameters']['pp']['i1']==.55
    assert client.get(f'/api/v1/inputs/{source["id"]}').json()['dataset']['parameters']['pp']['i1']==.5
    assert client.post(f'/api/v1/runs/{response.json()["id"]}/cancel').status_code==200
