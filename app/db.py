from datetime import datetime, timezone
from uuid import uuid4

from sqlalchemy import DateTime, ForeignKey, Index, LargeBinary, MetaData, String, UniqueConstraint, create_engine
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, sessionmaker

from .config import settings

SCHEMA = "combine_db"


def now():
    return datetime.now(timezone.utc)


def new_id():
    return str(uuid4())


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention={"ix":"ix_%(table_name)s_%(column_0_name)s"})


class Aggregation(Base):
    __tablename__ = "aggregations"
    __table_args__ = {"schema":SCHEMA}
    id: Mapped[str] = mapped_column(String(36),primary_key=True,default=new_id)
    name: Mapped[str] = mapped_column(String(160))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True),default=now)


class Membership(Base):
    __tablename__ = "memberships"
    __table_args__ = {"schema":SCHEMA}
    aggregation_id: Mapped[str] = mapped_column(ForeignKey(f"{SCHEMA}.aggregations.id"),primary_key=True)
    subject: Mapped[str] = mapped_column(String(255),primary_key=True)
    role: Mapped[str] = mapped_column(String(20))


class Resource(Base):
    __tablename__ = "resources"
    __table_args__ = {"schema":SCHEMA}
    id: Mapped[str] = mapped_column(String(36),primary_key=True,default=new_id)
    aggregation_id: Mapped[str] = mapped_column(ForeignKey(f"{SCHEMA}.aggregations.id"),index=True)
    owner: Mapped[str] = mapped_column(String(255))
    kind: Mapped[str] = mapped_column(String(24))
    name: Mapped[str] = mapped_column(String(160))
    payload: Mapped[dict] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True),default=now)


class InputFile(Base):
    __tablename__ = "inputs"
    __table_args__ = {"schema":SCHEMA}
    id: Mapped[str] = mapped_column(String(36),primary_key=True,default=new_id)
    aggregation_id: Mapped[str] = mapped_column(ForeignKey(f"{SCHEMA}.aggregations.id"),index=True)
    owner: Mapped[str] = mapped_column(String(255))
    model: Mapped[str] = mapped_column(String(16))
    name: Mapped[str] = mapped_column(String(200))
    sha256: Mapped[str] = mapped_column(String(64))
    original: Mapped[bytes] = mapped_column(LargeBinary)
    dataset: Mapped[dict] = mapped_column(JSONB)
    metadata_json: Mapped[dict] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True),default=now)


class Run(Base):
    __tablename__ = "runs"
    __table_args__ = (Index("ix_runs_queue","state","created_at"), {"schema":SCHEMA})
    id: Mapped[str] = mapped_column(String(36),primary_key=True,default=new_id)
    aggregation_id: Mapped[str] = mapped_column(ForeignKey(f"{SCHEMA}.aggregations.id"),index=True)
    owner: Mapped[str] = mapped_column(String(255))
    input_id: Mapped[str | None] = mapped_column(ForeignKey(f"{SCHEMA}.inputs.id"),nullable=True)
    parent_id: Mapped[str | None] = mapped_column(ForeignKey(f"{SCHEMA}.runs.id"),nullable=True)
    model: Mapped[str] = mapped_column(String(16))
    state: Mapped[str] = mapped_column(String(24),default="queued")
    model_version: Mapped[str] = mapped_column(String(40))
    snapshot: Mapped[dict] = mapped_column(JSONB)
    result: Mapped[dict | None] = mapped_column(JSONB,nullable=True)
    error: Mapped[str | None] = mapped_column(String,nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True),default=now)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True),nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True),nullable=True)
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True),nullable=True)
    worker_id: Mapped[str | None] = mapped_column(String(100),nullable=True)


class Artifact(Base):
    __tablename__ = "artifacts"
    __table_args__ = (UniqueConstraint("run_id","name"),{"schema":SCHEMA})
    id: Mapped[str] = mapped_column(String(36),primary_key=True,default=new_id)
    run_id: Mapped[str] = mapped_column(ForeignKey(f"{SCHEMA}.runs.id"),index=True)
    name: Mapped[str] = mapped_column(String(200))
    media_type: Mapped[str] = mapped_column(String(100))
    sha256: Mapped[str] = mapped_column(String(64))
    content: Mapped[bytes] = mapped_column(LargeBinary)


class Proposal(Base):
    __tablename__ = "proposals"
    __table_args__ = (UniqueConstraint("run_id","slot","direction"),{"schema":SCHEMA})
    id: Mapped[str] = mapped_column(String(36),primary_key=True,default=new_id)
    run_id: Mapped[str] = mapped_column(ForeignKey(f"{SCHEMA}.runs.id"),index=True)
    slot: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    direction: Mapped[str] = mapped_column(String(4))
    quantity: Mapped[float]
    price: Mapped[float]
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True),nullable=True)


class Offer(Base):
    __tablename__ = "offers"
    __table_args__ = {"schema":SCHEMA}
    id: Mapped[str] = mapped_column(String(36),primary_key=True,default=new_id)
    aggregation_id: Mapped[str] = mapped_column(ForeignKey(f"{SCHEMA}.aggregations.id"),index=True)
    owner: Mapped[str] = mapped_column(String(255))
    prosumer: Mapped[str] = mapped_column(String(255))
    proposal_id: Mapped[str | None] = mapped_column(ForeignKey(f"{SCHEMA}.proposals.id"),unique=True,nullable=True)
    slot: Mapped[datetime] = mapped_column(DateTime(timezone=True),index=True)
    direction: Mapped[str] = mapped_column(String(4))
    minimum: Mapped[float]
    maximum: Mapped[float]
    price: Mapped[float]
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True),default=now)


engine = create_engine(settings.database_url,pool_pre_ping=True,hide_parameters=True)
Session = sessionmaker(engine,expire_on_commit=False)


def get_db():
    with Session() as db:
        yield db
