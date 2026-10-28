from pathlib import Path
import sys
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, select

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from app.auth import User, current_user
from app.db import Aggregation, Artifact, InputFile, Membership, Offer, Proposal, Resource, Run, Session
from app.main import app
from app.solver.inc import parse_inc
from app.solver.prepare import REFERENCES


@pytest.fixture(scope="session")
def original():
    root = Path(__file__).resolve().parents[1]/"data"/"reference"
    return {key:parse_inc((root/path).read_text()) for key,path in REFERENCES.items()}


@pytest.fixture
def client():
    user = User(f"combine-test-{uuid4()}","Test COMBINE")
    app.dependency_overrides[current_user] = lambda:user
    with TestClient(app) as c:
        c.user = user
        yield c
    app.dependency_overrides.clear()
    # Only records created by this exact test identity; no shared reset or truncate.
    with Session() as db:
        aggregation_ids = list(db.scalars(select(Membership.aggregation_id).where(Membership.subject==user.sub)))
        run_ids = list(db.scalars(select(Run.id).where(Run.aggregation_id.in_(aggregation_ids))))
        for cls,condition in [(Offer,Offer.aggregation_id.in_(aggregation_ids)),(Proposal,Proposal.run_id.in_(run_ids)),
                              (Artifact,Artifact.run_id.in_(run_ids))]:
            db.execute(delete(cls).where(condition))
        # Retries reference their parents, so remove newest first.
        for run in db.scalars(select(Run).where(Run.id.in_(run_ids)).order_by(Run.created_at.desc())):
            db.delete(run)
            db.flush()
        for cls in [InputFile,Resource,Membership]:
            db.execute(delete(cls).where(cls.aggregation_id.in_(aggregation_ids)))
        db.execute(delete(Aggregation).where(Aggregation.id.in_(aggregation_ids)))
        db.commit()


@pytest.fixture
def aggregation(client):
    r=client.post('/api/v1/aggregations',json={"name":"COMBINE integration test"})
    assert r.status_code==201,r.text
    return r.json()["id"]
