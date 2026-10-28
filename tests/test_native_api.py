import pytest

from app.schemas import PrepareInput
from app.db import Run, Session
from app.worker import process


def complete(identifier):
    with Session() as db:
        db.get(Run,identifier).state='running'
        db.commit()
    process(identifier)


def energy_input(aggregation):
    return {'aggregation_id':aggregation,'model':'bgp1','name':'Dati nuovi',
            'energy':{'demand':[1,2,1], 'renewable':[0,0,0],
                      'purchase_tariffs':[.3,.2,.3],'sale_tariffs':[.1,.1,.1]},'deterministic':True}


def test_native_energy_run_without_original_files(client,aggregation):
    prepared=client.post('/api/v1/inputs/prepare',json=energy_input(aggregation))
    assert prepared.status_code==201,prepared.text
    assert prepared.json()['metadata']['source']=='native'
    response=client.post('/api/v1/runs',json={'aggregation_id':aggregation,'model':'bgp1','input_id':prepared.json()['id'],'params':{'pv_size':0}})
    assert response.status_code==202,response.text
    identifier=response.json()['id']
    complete(identifier)
    result=client.get(f'/api/v1/runs/{identifier}').json()
    assert result['state']=='succeeded',result.get('error')
    assert result['result']['objective']==pytest.approx(1)
    assert result['result']['day']==1 and result['result']['storage']==0
    assert result['snapshot']['input_provenance'][0]['metadata']['source']=='native'


def test_native_market_preserves_ids_and_works_with_empty_side(client,aggregation):
    body={'aggregation_id':aggregation,'model':'wdp','offers':[
        {'id':'external-buy-UUID','prosumer':'customer-UUID','direction':'buy','maximum':3,'price':.4},
        {'id':'external-sell-UUID','prosumer':'generator-UUID','direction':'sell','maximum':5,'price':.2}]}
    prepared=client.post('/api/v1/inputs/prepare',json=body)
    assert prepared.status_code==201,prepared.text
    original_id=prepared.json()['id']
    edited=client.post('/api/v1/inputs/json',json={'aggregation_id':aggregation,'model':'wdp','name':'Edizione','dataset':prepared.json()['dataset'],'source_input_id':original_id})
    response=client.post('/api/v1/runs',json={'aggregation_id':aggregation,'model':'wdp','input_id':edited.json()['id']})
    identifier=response.json()['id'];complete(identifier)
    row=client.get(f'/api/v1/runs/{identifier}').json()
    assert row['state']=='succeeded',row.get('error')
    assert row['result']['quantity']==pytest.approx(3)
    assert row['result']['purchases'][0]['offer_id']=='external-buy-UUID'
    assert row['result']['sales'][0]['prosumer']=='generator-UUID'
    empty=client.post('/api/v1/inputs/prepare',json={'aggregation_id':aggregation,'model':'wdp','offers':[]})
    assert empty.status_code==201,empty.text
    response=client.post('/api/v1/runs',json={'aggregation_id':aggregation,'model':'wdp','input_id':empty.json()['id']})
    identifier=response.json()['id'];complete(identifier)
    assert client.get(f'/api/v1/runs/{identifier}').json()['result']['quantity']==0


def test_regeneration_is_explicit_and_preserves_original_dataset(client,aggregation):
    prepared=client.post('/api/v1/inputs/prepare',json=energy_input(aggregation)).json()
    response=client.post('/api/v1/runs',json={'aggregation_id':aggregation,'model':'bgp1','input_id':prepared['id'],
        'scenario_generation':{'count':3,'probabilities':[.1,.2,.7],'demand_sigma':0,'renewable_sigma':0},'params':{'seed':33}})
    assert response.status_code==202,response.text
    row=response.json()
    assert row['snapshot']['dataset']['parameters']['prob']=={'s1':.1,'s2':.2,'s3':.7}
    assert client.get(f"/api/v1/inputs/{prepared['id']}").json()['dataset']==prepared['dataset']
    complete(row['id'])
    assert client.get(f"/api/v1/runs/{row['id']}").json()['state']=='succeeded'
    invalid=client.post('/api/v1/runs',json={'aggregation_id':aggregation,'model':'bgp1','input_id':prepared['id'],
                       'scenario_generation':{'count':3,'probabilities':[.1,.2,.1]}})
    assert invalid.status_code==422


def test_native_purchase_prices_infer_direction(client,aggregation):
    prepared=client.post('/api/v1/inputs/prepare',json={'aggregation_id':aggregation,'model':'bgp2',
        'prices':{'mean':.1,'sigma':0,'tariff':.3,'betas':[.2,.5,1],'direction':'buy'},'scenarios':{'count':4,'probabilities':[.1,.2,.3,.4]}})
    assert prepared.status_code==201,prepared.text
    response=client.post('/api/v1/runs',json={'aggregation_id':aggregation,'model':'bgp2','input_id':prepared.json()['id']})
    assert response.status_code==202,response.text
    assert response.json()['snapshot']['params']['direction']=='buy'
    complete(response.json()['id'])
    row=client.get(f"/api/v1/runs/{response.json()['id']}").json()
    assert row['state']=='succeeded',row.get('error')
    assert row['result']['direction']=='buy'
    assert row['result']['price']==pytest.approx(.1)


def test_native_validation_rejects_incomplete_profiles_and_data_access(client,aggregation):
    invalid=energy_input(aggregation);invalid['energy']['sale_tariffs']=[.1]
    assert client.post('/api/v1/inputs/prepare',json=invalid).status_code==422
    assert client.post('/api/v1/inputs/prepare',json={'aggregation_id':aggregation,'model':'bgp1'}).status_code==422
    missing=energy_input('missing-aggregation')
    assert client.post('/api/v1/inputs/prepare',json=missing).status_code==404
