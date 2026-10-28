from copy import deepcopy

import pytest

from app.auth import User, current_user
from app.db import Run, Session, now
from app.jobs import execute
from app.main import app
from app.schemas import Parameters, PrepareInput
from app.solver.native import prepare_native
from app.worker import process


def run_job(identifier):
    with Session() as db:
        row=db.get(Run,identifier)
        row.state='running';row.started_at=row.heartbeat_at=now();db.commit()
    process(identifier)


def test_pricing_continuation_preserves_quantities_and_requires_confirmation(client,aggregation):
    source=client.post('/api/v1/inputs/prepare',json={
        'aggregation_id':aggregation,'model':'bgp1','deterministic':True,
        'energy':{'demand':[1,2,1],'renewable':[0,0,0],
                  'purchase_tariffs':[.3,.2,.3],'sale_tariffs':[.1,.1,.1]},
    }).json()
    created=client.post('/api/v1/runs',json={'aggregation_id':aggregation,'model':'bgp1','input_id':source['id'],
                                          'params':{'pv_size':0,'storage':0}})
    assert created.status_code==202,created.text
    identifier=created.json()['id']
    settings={'start_at':'2026-11-01T00:00:00+01:00','pricing':{'mean':.22,'sigma':0,'scenarios':3}}
    assert client.post(f'/api/v1/runs/{identifier}/price',json=settings).status_code==409
    run_job(identifier)
    original=client.get(f'/api/v1/runs/{identifier}').json()
    assert original['state']=='succeeded',original['error']
    assert client.post(f'/api/v1/runs/{identifier}/price',json={}).status_code==422
    assert client.post(f'/api/v1/runs/{identifier}/price',json={**settings,'start_at':'2026-11-01T00:30:00Z'}).status_code==422
    response=client.post(f'/api/v1/runs/{identifier}/price',json=settings)
    assert response.status_code==202,response.text
    continuation=response.json()
    assert continuation['parent_id']==identifier
    assert continuation['snapshot']['source_run_id']==identifier
    assert continuation['snapshot']['source_quantities']==original['result']
    assert continuation['snapshot']['dataset']==original['snapshot']['dataset']
    run_job(continuation['id'])
    finished=client.get(f"/api/v1/runs/{continuation['id']}").json()
    assert finished['state']=='succeeded',finished['error']
    assert finished['result']['quantities']==original['result']
    assert [p['quantity'] for p in finished['result']['proposals']]==[1,2,1]
    assert [p['price'] for p in finished['result']['proposals']]==pytest.approx([.22,.2,.22])
    assert client.get(f'/api/v1/offers?aggregation_id={aggregation}').json()==[]
    proposals=client.get(f"/api/v1/runs/{continuation['id']}/proposals").json()
    selected=proposals[0]['id']
    for _ in range(2):
        assert client.post(f"/api/v1/runs/{continuation['id']}/confirm",json={'proposal_ids':[selected]}).status_code==200
    assert len(client.get(f'/api/v1/offers?aggregation_id={aggregation}').json())==1
    assert client.get(f'/api/v1/runs/{identifier}').json()==original
    assert client.post(f"/api/v1/runs/{continuation['id']}/price",json=settings).status_code==409
    retry=client.post(f"/api/v1/runs/{continuation['id']}/retry").json()
    assert retry['snapshot']['source_quantities']==original['result']
    client.post(f"/api/v1/runs/{retry['id']}/cancel")
    app_user=client.user
    app.dependency_overrides[current_user]=lambda:User('other-owner','Other')
    assert client.post(f'/api/v1/runs/{identifier}/price',json=settings).status_code==404
    app.dependency_overrides[current_user]=lambda:app_user


def test_continuation_never_reexecutes_bgp_q(monkeypatch):
    data,_=prepare_native(PrepareInput(aggregation_id='test',model='bgp1',deterministic=True,
        energy={'demand':[1],'renewable':[0],'purchase_tariffs':[.3],'sale_tariffs':[.1]}))
    quantities={'hourly':[{'hour':0,'purchase':1,'sale':0,'purchase_tariff':.3,'sale_tariff':.1}],
                'objective':.3,'status':'optimal'}
    frozen=deepcopy(quantities)
    def unexpected(*args,**kwargs):
        raise AssertionError('BGP-Q must not run again')
    monkeypatch.setattr('app.jobs.solve_bgp1',unexpected)
    params=Parameters(pricing={'mean':.22,'sigma':0,'scenarios':3}).model_dump(mode='json')
    result,artifacts=execute('bgp',{'dataset':data.to_dict(),'params':params,'source_quantities':quantities})
    assert result['quantities']==frozen==quantities
    assert result['proposals'][0]['price']==pytest.approx(.22)
    assert 'prices-00-buy.inc' in artifacts
