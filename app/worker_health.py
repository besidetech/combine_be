import sys
from sqlalchemy import text
from .db import engine
from .worker import LOCK_ID

with engine.connect() as connection:
    # Singleton lock must belong to a worker; a probe releases its temporary lock.
    available = connection.scalar(text("SELECT pg_try_advisory_lock(:id)"),{"id":LOCK_ID})
    if available:
        connection.execute(text("SELECT pg_advisory_unlock(:id)"),{"id":LOCK_ID})
    sys.exit(1 if available else 0)
