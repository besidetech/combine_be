from datetime import timedelta
import hashlib
import json

from fastapi import HTTPException
from sqlalchemy import select

from .auth import User
from .db import Aggregation, Artifact, Membership, Offer, Proposal, Run, now
from .solver.inc import Dataset
from .solver.prepare import add_domain


def member(db,aggregation_id: str,user: User,aggregator=False):
    membership = db.get(Membership,(aggregation_id,user.sub))
    if membership is None:
        raise HTTPException(404,"Aggregazione non trovata")
    if aggregator and membership.role != "aggregator":
        raise HTTPException(403,"Operazione riservata all'aggregatore")
    return membership


def owned(db,cls,identifier,user):
    row = db.get(cls,identifier)
    if row is None or row.owner != user.sub:
        raise HTTPException(404,"Risorsa non trovata")
    member(db,row.aggregation_id,user)
    return row


def artifact(db,run_id,name,content,media_type="application/json"):
    if not isinstance(content,bytes):
        content = json.dumps(content,ensure_ascii=False,allow_nan=False).encode()
    row = Artifact(run_id=run_id,name=name,content=content,media_type=media_type,sha256=hashlib.sha256(content).hexdigest())
    db.add(row)
    return row


def catalog_dataset(db,aggregation_id,slot,offer_ids=None):
    offers = list(db.scalars(select(Offer).where(Offer.aggregation_id==aggregation_id,Offer.slot==slot).order_by(Offer.created_at,Offer.id)))
    if offer_ids is not None:
        if set(offer_ids)-{o.id for o in offers}:
            raise HTTPException(422,"Offerte non appartenenti all'ora e aggregazione selezionate")
        offers = [o for o in offers if o.id in offer_ids]
    buys = sorted((o for o in offers if o.direction=="buy"),key=lambda o:-o.price)
    sales = sorted((o for o in offers if o.direction=="sell"),key=lambda o:o.price)
    d = Dataset()
    prosumers = sorted({o.prosumer for o in offers})
    add_domain(d,"setk","k",len(prosumers),["k"])
    add_domain(d,"seti","i",len(buys),["i","l"])
    add_domain(d,"setj","j",len(sales),["j","m"])
    d.scalars = {"numk":len(prosumers),"numi":len(buys),"numj":len(sales)}
    mapping = {}
    for dim,rows,price,minimum,maximum,association in [("i",buys,"pp","pqmin","pqmax","gamma"),("j",sales,"sp","sqmin","sqmax","delta")]:
        for param,attr in [(price,"price"),(minimum,"minimum"),(maximum,"maximum")]:
            d.put(param,[dim],{label:getattr(o,attr) for label,o in zip(d.domain(dim),rows)})
        d.put(association,[dim,"k"],{f"{label}.{k}":float(o.prosumer==prosumer) for label,o in zip(d.domain(dim),rows) for k,prosumer in zip(d.domain("k"),prosumers)})
        mapping.update({label:{"offer_id":o.id,"prosumer":o.prosumer} for label,o in zip(d.domain(dim),rows)})
    return d,mapping


def confirm_proposals(db,run_id,ids,user):
    run = owned(db,Run,run_id,user)
    if run.state != "succeeded":
        raise HTTPException(409,"Elaborazione non completata")
    rows = list(db.scalars(select(Proposal).where(Proposal.run_id==run_id,Proposal.id.in_(set(ids))).order_by(Proposal.id).with_for_update()))
    if len(rows) != len(set(ids)):
        raise HTTPException(404,"Proposta non trovata")
    result = []
    for row in rows:
        existing = db.scalar(select(Offer).where(Offer.proposal_id==row.id))
        if existing is None:
            existing = Offer(aggregation_id=run.aggregation_id,owner=user.sub,prosumer=user.sub,proposal_id=row.id,
                             slot=row.slot,direction=row.direction,minimum=0,maximum=row.quantity,price=row.price)
            db.add(existing)
            row.confirmed_at = now()
            db.flush()
        result.append(existing)
    db.commit()
    return result


def make_proposals(db,run,result):
    if run.model != "bgp":
        return
    from datetime import datetime
    start = datetime.fromisoformat(run.snapshot["params"]["start_at"])
    for item in result["proposals"]:
        db.add(Proposal(run_id=run.id,slot=start+timedelta(hours=item["hour"]),direction=item["direction"],
                        quantity=item["quantity"],price=item["price"]))
