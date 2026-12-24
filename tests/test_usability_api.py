from datetime import datetime, timezone

from app.auth import User, current_user
from app.db import Membership, Run, Session
from app.main import app
from app.solver.prepare import EXCEL_REFERENCES, import_excel


def test_excel_templates_are_downloadable_and_compatible(client):
    for model in EXCEL_REFERENCES:
        response=client.get(f'/api/v1/inputs/templates/{model}')
        assert response.status_code==200
        assert '.xlsx' in response.headers['content-disposition']
        data=import_excel(response.content,model,scenario_count=3)
        data.validate()


def test_names_filters_dates_and_totals_are_not_page_limited(client,aggregation):
    source=client.post(f'/api/v1/inputs/reference/wdp?aggregation_id={aggregation}').json()
    created=client.post('/api/v1/runs',json={'aggregation_id':aggregation,'model':'wdp','input_id':source['id'],'name':'Prova 100% completa'})
    assert created.status_code==202,created.text
    identifier=created.json()['id']
    assert created.json()['snapshot']['name']=='Prova 100% completa'
    with Session() as db:
        original=db.get(Run,identifier)
        original.state='succeeded';original.result={'objective':270.27}
        db.add_all([Run(aggregation_id=aggregation,owner=client.user.sub,model='wdp',model_version='test',
                        state='succeeded',snapshot={'name':f'Piano {i}'},result={'objective':0}) for i in range(104)])
        db.commit()
    assert len(client.get(f'/api/v1/runs?aggregation_id={aggregation}').json())==50
    totals=client.get(f'/api/v1/dashboard?aggregation_id={aggregation}').json()
    assert totals['runs']==totals['completed']==105
    assert totals['active']==totals['offers']==totals['pending_proposals']==0
    matches=client.get(f'/api/v1/runs?aggregation_id={aggregation}&q=100%25').json()
    assert [r['id'] for r in matches]==[identifier]
    assert client.get(f'/api/v1/runs?aggregation_id={aggregation}&model=bgp1').json()==[]
    assert client.get(f'/api/v1/runs?aggregation_id={aggregation}&state=failed').json()==[]
    assert client.get(f'/api/v1/runs?aggregation_id={aggregation}&created_from=2099-01-01T00:00:00Z').json()==[]
    assert client.get(f'/api/v1/runs?aggregation_id={aggregation}&created_from=2026-01-01').status_code==422
    repeated=client.post(f'/api/v1/runs/{identifier}/retry').json()
    assert repeated['snapshot']['name']=='Prova 100% completa'
    client.post(f"/api/v1/runs/{repeated['id']}/cancel")
    stranger=User('another-member','Another')
    with Session() as db:
        db.add(Membership(aggregation_id=aggregation,subject=stranger.sub,role='prosumer'));db.commit()
    app.dependency_overrides[current_user]=lambda:stranger
    assert client.get(f'/api/v1/dashboard?aggregation_id={aggregation}').json()['runs']==0
    assert client.get(f'/api/v1/runs?aggregation_id={aggregation}').json()==[]
    assert client.get(f'/api/v1/offers?aggregation_id={aggregation}&run_id={identifier}').status_code==404
    assert client.get('/api/v1/dashboard?aggregation_id=missing').status_code==404
    app.dependency_overrides[current_user]=lambda:client.user
