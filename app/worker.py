"""Persistent PostgreSQL queue, one active worker, cancellable child per job."""
from datetime import timedelta
import json
import hashlib
from importlib.metadata import version
import logging
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time

from sqlalchemy import select, text

from .config import settings
from .db import InputFile, Run, Session, engine, now
from .services import artifact, make_proposals
from .solver.inc import Dataset, export_inc

log = logging.getLogger("combine.worker")
STOP = threading.Event()
WORKER_ID = f"{socket.gethostname()}:{os.getpid()}"
LOCK_ID = 728443916


def stop(*_):
    STOP.set()


def recover(db):
    # Called only after acquiring the singleton lock. No previous worker can
    # still own a job; interrupted jobs remain inspectable and explicitly retryable.
    for row in db.scalars(select(Run).where(Run.state.in_(["running","cancel_requested"]))):
        row.state = "interrupted"
        row.finished_at = now()
        row.error = "Worker interrotto o riavviato; è possibile rilanciare la richiesta"
    db.commit()


def claim(db):
    row = db.scalar(select(Run).where(Run.state=="queued").order_by(Run.created_at,Run.id).limit(1).with_for_update(skip_locked=True))
    if row is None:
        db.rollback()
        return None
    row.state = "running"
    row.started_at = row.heartbeat_at = now()
    row.worker_id = WORKER_ID
    artifact(db,row.id,"snapshot.json",row.snapshot)
    for item in row.snapshot.get("input_provenance",[]):
        source = db.get(InputFile,item["id"])
        if source is None or source.owner != row.owner:
            raise RuntimeError("Input originale non disponibile")
        suffix = ".json" if source.metadata_json.get("source") in {"edited","native"} else Path(source.name).suffix
        suffix = suffix if suffix in {".json",".xlsx",".inc"} else ".bin"
        artifact(db,row.id,f"original-{source.id}{suffix}",source.original,"application/octet-stream")
    artifact(db,row.id,"runtime.json",{
        "python":sys.version,
        "packages":{name:version(name) for name in ["pyomo","highspy","numpy","openpyxl","sqlalchemy"]},
        "source_hashes":{str(path.relative_to(Path(__file__).parent)):hashlib.sha256(path.read_bytes()).hexdigest()
                         for path in (Path(__file__).parent/"solver").glob("*.py")},
    })
    artifact(db,row.id,"input.inc",export_inc(Dataset.from_dict(row.snapshot["dataset"])).encode(),"text/plain")
    db.commit()
    return row.id


def terminate(child):
    if child.poll() is not None:
        return
    os.killpg(child.pid,signal.SIGTERM)
    try:
        child.wait(timeout=5)
    except subprocess.TimeoutExpired:
        os.killpg(child.pid,signal.SIGKILL)
        child.wait(timeout=5)


def process(run_id, lock_connection=None):
    settings.storage_dir.mkdir(parents=True,exist_ok=True)
    with Session() as db:
        run = db.get(Run,run_id)
        model,snapshot = run.model,run.snapshot
    with tempfile.TemporaryDirectory(prefix="job-",dir=settings.storage_dir) as tmp:
        source,output,logs = [Path(tmp)/name for name in ["input.json","output.json","solver.log"]]
        source.write_text(json.dumps({"model":model,"snapshot":snapshot}))
        with logs.open("wb") as stream:
            child = subprocess.Popen([sys.executable,"-m","app.job_runner",str(source),str(output)],stdout=stream,stderr=subprocess.STDOUT,start_new_session=True)
            deadline = time.monotonic()+min(snapshot["params"]["time_limit"],settings.max_run_seconds)+10
            forced = None
            try:
                while child.poll() is None:
                    if STOP.wait(.5):
                        forced = "interrupted"
                        break
                    if time.monotonic() >= deadline:
                        forced = "timeout"
                        break
                    with Session() as db:
                        run = db.get(Run,run_id)
                        if run.state == "cancel_requested":
                            forced = "cancelled"
                            break
                        run.heartbeat_at = now()
                        db.commit()
                    # Verify the advisory lock connection is alive throughout.
                    if lock_connection is not None:
                        lock_connection.execute(text("SELECT 1"))
            finally:
                terminate(child)
        payload = {"state":forced,"error":"Elaborazione interrotta"} if forced else (
            json.loads(output.read_text()) if output.exists() else {"state":"failed","error":f"Processo terminato con codice {child.returncode}"})
        with Session() as db:
            run = db.get(Run,run_id)
            if run.state == "cancel_requested":
                payload = {"state":"cancelled","error":"Elaborazione annullata dall'utente"}
            run.state = payload["state"]
            run.finished_at = run.heartbeat_at = now()
            run.error = payload.get("error")
            if run.state == "succeeded":
                run.result = payload["result"]
                artifact(db,run.id,"result.json",run.result)
                for name,content in payload["artifacts"].items():
                    artifact(db,run.id,name,content.encode(),"text/plain")
                make_proposals(db,run,run.result)
            artifact(db,run.id,"solver.log",logs.read_bytes(),"text/plain")
            db.commit()


def main():
    logging.basicConfig(level=logging.INFO)
    signal.signal(signal.SIGTERM,stop)
    signal.signal(signal.SIGINT,stop)
    while not STOP.is_set():
        try:
            with engine.connect() as lock:
                if not lock.scalar(text("SELECT pg_try_advisory_lock(:id)"),{"id":LOCK_ID}):
                    STOP.wait(5)
                    continue
                try:
                    with Session() as db:
                        recover(db)
                    while not STOP.is_set():
                        lock.execute(text("SELECT 1"))
                        with Session() as db:
                            run_id = claim(db)
                        if run_id:
                            log.info("Elaborazione %s",run_id)
                            process(run_id,lock)
                        else:
                            STOP.wait(settings.worker_poll_seconds)
                finally:
                    if not lock.invalidated:
                        lock.execute(text("SELECT pg_advisory_unlock(:id)"),{"id":LOCK_ID})
        except Exception:
            log.exception("Errore worker; riconnessione")
            STOP.wait(5)


if __name__ == "__main__":
    main()
