from datetime import datetime, timezone
from threading import Event, Thread
import time

import pytest

from app.db import Run, Session, now
from app.schemas import Parameters
from app.solver.inc import Dataset
from app.solver.prepare import add_domain
from app import worker


def large_market():
    d=Dataset()
    add_domain(d,'seti','i',75,['i','l'])
    add_domain(d,'setj','j',75,['j','m'])
    add_domain(d,'setk','k',1,['k'])
    for dim,names in [('i',['pp','pqmin','pqmax']),('j',['sp','sqmin','sqmax'])]:
        for name in names:
            values={}
            for idx,label in enumerate(d.domain(dim)):
                values[label]=0 if name.endswith('min') else 1 if name.endswith('max') else (.9-idx*.001 if dim=='i' else .1+idx*.001)
            d.put(name,[dim],values)
    for name,dim in [('gamma','i'),('delta','j')]:
        d.put(name,[dim,'k'],{f'{label}.k1':1 for label in d.domain(dim)})
    return d


def add_run(aggregation,user,seconds):
    with Session() as db:
        params=Parameters(time_limit=seconds).model_dump(mode='json')
        row=Run(aggregation_id=aggregation,owner=user.sub,model='wdp',model_version='test',state='running',
                started_at=now(),heartbeat_at=now(),snapshot={'dataset':large_market().to_dict(),'params':params})
        db.add(row);db.commit()
        return row.id


def test_worker_timeout_in_disposable_solver(client,aggregation):
    identifier=add_run(aggregation,client.user,1)
    worker.process(identifier)
    with Session() as db:
        row=db.get(Run,identifier)
        assert row.state=='timeout',row.error
        assert row.finished_at is not None


def test_worker_cancellation_and_graceful_interruption(client,aggregation,monkeypatch):
    stop=Event()
    monkeypatch.setattr(worker,'STOP',stop)
    for state in ['cancelled','interrupted']:
        identifier=add_run(aggregation,client.user,120)
        def interrupt():
            time.sleep(.2)
            if state=='interrupted':stop.set()
            else:
                with Session() as db:
                    db.get(Run,identifier).state='cancel_requested';db.commit()
        thread=Thread(target=interrupt)
        thread.start()
        worker.process(identifier)
        thread.join()
        with Session() as db:
            assert db.get(Run,identifier).state==state
        stop.clear()
