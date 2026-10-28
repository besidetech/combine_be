"""Initial isolated COMBINE schema. No Electro table is referenced or changed."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "0001_combine"
down_revision = None
branch_labels = None
depends_on = None
S = "combine_db"


def table(name,*columns):
    op.create_table(name,*columns,schema=S)


def id_col():
    return sa.Column("id",sa.String(36),primary_key=True)


def fk(name,target,**kwargs):
    return sa.Column(name,sa.String(36),sa.ForeignKey(f"{S}.{target}.id"),**kwargs)


def created():
    return sa.Column("created_at",sa.DateTime(timezone=True),nullable=False)


def upgrade():
    table("aggregations",id_col(),sa.Column("name",sa.String(160),nullable=False),created())
    table("memberships",fk("aggregation_id","aggregations",primary_key=True),sa.Column("subject",sa.String(255),primary_key=True),sa.Column("role",sa.String(20),nullable=False))
    table("resources",id_col(),fk("aggregation_id","aggregations",nullable=False),sa.Column("owner",sa.String(255),nullable=False),sa.Column("kind",sa.String(24),nullable=False),sa.Column("name",sa.String(160),nullable=False),sa.Column("payload",JSONB,nullable=False),created())
    table("inputs",id_col(),fk("aggregation_id","aggregations",nullable=False),sa.Column("owner",sa.String(255),nullable=False),sa.Column("model",sa.String(16),nullable=False),sa.Column("name",sa.String(200),nullable=False),sa.Column("sha256",sa.String(64),nullable=False),sa.Column("original",sa.LargeBinary,nullable=False),sa.Column("dataset",JSONB,nullable=False),sa.Column("metadata_json",JSONB,nullable=False),created())
    table("runs",id_col(),fk("aggregation_id","aggregations",nullable=False),sa.Column("owner",sa.String(255),nullable=False),fk("input_id","inputs",nullable=True),fk("parent_id","runs",nullable=True),sa.Column("model",sa.String(16),nullable=False),sa.Column("state",sa.String(24),nullable=False),sa.Column("model_version",sa.String(40),nullable=False),sa.Column("snapshot",JSONB,nullable=False),sa.Column("result",JSONB,nullable=True),sa.Column("error",sa.String,nullable=True),created(),*[sa.Column(n,sa.DateTime(timezone=True),nullable=True) for n in ["started_at","finished_at","heartbeat_at"]],sa.Column("worker_id",sa.String(100),nullable=True))
    table("artifacts",id_col(),fk("run_id","runs",nullable=False),sa.Column("name",sa.String(200),nullable=False),sa.Column("media_type",sa.String(100),nullable=False),sa.Column("sha256",sa.String(64),nullable=False),sa.Column("content",sa.LargeBinary,nullable=False),sa.UniqueConstraint("run_id","name"))
    table("proposals",id_col(),fk("run_id","runs",nullable=False),sa.Column("slot",sa.DateTime(timezone=True),nullable=False),sa.Column("direction",sa.String(4),nullable=False),sa.Column("quantity",sa.Float,nullable=False),sa.Column("price",sa.Float,nullable=False),sa.Column("confirmed_at",sa.DateTime(timezone=True),nullable=True),sa.UniqueConstraint("run_id","slot","direction"))
    table("offers",id_col(),fk("aggregation_id","aggregations",nullable=False),sa.Column("owner",sa.String(255),nullable=False),sa.Column("prosumer",sa.String(255),nullable=False),fk("proposal_id","proposals",nullable=True,unique=True),sa.Column("slot",sa.DateTime(timezone=True),nullable=False),sa.Column("direction",sa.String(4),nullable=False),*[sa.Column(n,sa.Float,nullable=False) for n in ["minimum","maximum","price"]],created())
    for t in ["resources","inputs","runs","offers"]:
        op.create_index(f"ix_{t}_aggregation_id",t,["aggregation_id"],schema=S)
    for t in ["artifacts","proposals"]:
        op.create_index(f"ix_{t}_run_id",t,["run_id"],schema=S)
    op.create_index("ix_offers_slot","offers",["slot"],schema=S)
    op.create_index("ix_runs_queue","runs",["state","created_at"],schema=S)


def downgrade():
    for name in ["offers","proposals","artifacts","runs","inputs","resources","memberships","aggregations"]:
        op.drop_table(name,schema=S)
