#!/usr/bin/env python3
"""Start the original database and provision only COMBINE's role/schema/network."""
import argparse
import os
from pathlib import Path
import secrets
import subprocess
import time

ROOT = Path(__file__).resolve().parents[1]
CONTAINER = "electro-local-postgres"


def docker(*args,input=None,check=True):
    return subprocess.run(["docker",*args],input=input,text=True,capture_output=True,check=check)


def bootstrap(network=True):
    env = ROOT/".env"
    if env.exists():
        values = dict(line.split("=",1) for line in env.read_text().splitlines() if line and not line.startswith("#") and "=" in line)
        password = values.get("COMBINE_DB_PASSWORD")
        if not password:
            raise SystemExit("COMBINE_DB_PASSWORD mancante in .env")
    else:
        # Do not silently take ownership of an unrelated pre-existing role.
        password = secrets.token_hex(32)
    if not all(c in "0123456789abcdef" for c in password) or len(password)<32:
        raise SystemExit("COMBINE_DB_PASSWORD deve contenere almeno 32 caratteri esadecimali")
    if docker("inspect",CONTAINER,check=False).returncode:
        raise SystemExit("Container electro-local-postgres assente. Ripristinare lo stack Electro originale; COMBINE non crea un altro database.")
    docker("start",CONTAINER)
    for _ in range(30):
        result = docker("exec",CONTAINER,"sh","-c",'pg_isready -U "$POSTGRES_USER" -d "$POSTGRES_DB"',check=False)
        if result.returncode == 0:
            break
        time.sleep(1)
    else:
        raise SystemExit("PostgreSQL non pronto")
    existing = docker("exec",CONTAINER,"sh","-c",'exec psql -U "$POSTGRES_USER" -d electro -tAc "SELECT rolname FROM pg_roles WHERE rolname=\'combine_app\'"').stdout.strip()
    if existing and not env.exists():
        raise SystemExit("Ruolo combine_app già presente: ripristinare il relativo .env prima di procedere")
    sql = f"""\\set ON_ERROR_STOP on
DO $provision$
BEGIN
 IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='combine_app') THEN
  CREATE ROLE combine_app LOGIN PASSWORD '{password}' NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT;
 END IF;
END $provision$;
CREATE SCHEMA IF NOT EXISTS combine_db AUTHORIZATION combine_app;
GRANT CONNECT ON DATABASE electro TO combine_app;
ALTER ROLE combine_app SET search_path = combine_db,pg_catalog;
"""
    docker("exec","-i",CONTAINER,"sh","-c",'exec psql -U "$POSTGRES_USER" -d electro',input=sql)
    if not env.exists():
        fd = os.open(env,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
        with os.fdopen(fd,"w") as stream:
            stream.write(f"COMBINE_DB_PASSWORD={password}\nDATABASE_URL=postgresql+psycopg://combine_app:{password}@127.0.0.1:5432/electro\nAPI_PORT=8001\nHTTP_PORT=8081\n")
    if network:
        if docker("network","inspect","combine-database",check=False).returncode:
            docker("network","create","--internal","combine-database")
        result = docker("network","connect","combine-database",CONTAINER,check=False)
        if result.returncode and "already exists" not in result.stderr:
            raise RuntimeError(result.stderr)
    print("PostgreSQL Electro pronto; ruolo e schema combine_db predisposti. Credenziali in .env (0600).")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--database-only",action="store_true")
    args = parser.parse_args()
    try:
        bootstrap(network=not args.database_only)
    except subprocess.CalledProcessError:
        # Never print commands, SQL or environment: they can contain credentials.
        raise SystemExit("Provisioning non riuscito. Verificare Docker e il PostgreSQL Electro originale.")
