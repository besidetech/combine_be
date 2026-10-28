"""Local Docker acceptance checks. Uses and removes only its own test records."""
from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess
import time
from urllib.error import HTTPError, URLError
from urllib.request import urlopen
from uuid import uuid4

from sqlalchemy import delete, select, text

from app.config import settings
from app.db import Aggregation, Artifact, Membership, Run, Session, now
from app.schemas import Parameters
from app.solver.inc import parse_inc

ROOT=Path(__file__).resolve().parents[1]
CONTAINERS={'api':'combine-be','worker':'combine-worker','frontend':'combine-fe'}


def docker(*args):
    return subprocess.run(['docker',*args],check=True,capture_output=True,text=True).stdout


def request(path):
    try:
        with urlopen(path,timeout=3) as response:
            return response.status,response.read().decode()
    except HTTPError as exc:
        return exc.code,exc.read().decode()


def until(predicate,seconds=40):
    end=time.monotonic()+seconds
    while time.monotonic()<end:
        try:
            value=predicate()
            if value:return value
        except (URLError,OSError):
            pass
        time.sleep(.5)
    raise AssertionError('Verifica runtime scaduta')


def main():
    report={'checked_at':datetime.now(timezone.utc).isoformat()}
    identifier=aggregation_id=None
    try:
        until(lambda:request('http://localhost:8001/health')[0]==200)
        assert request('http://localhost:8081/')[0]==200
        assert request('http://localhost:8001/api/v1/me')[0]==401
        assert request('http://localhost:8081/api/v1/aggregations')[0]==401
        report.update(frontend_http=200,api_health=200,unauthenticated_api=401,auth_mode=settings.auth_mode)
        if settings.auth_mode == 'keycloak':
            status,metadata=request('http://localhost:8081/auth/realms/electro-test/.well-known/openid-configuration')
            assert status==200 and json.loads(metadata)['issuer']==settings.issuer
            report['keycloak_discovery_proxy']=200
        else:
            status,configuration=request('http://localhost:8081/api/v1/auth/config')
            assert status==200 and json.loads(configuration)['mode']=='local'
        with Session() as db:
            a=Aggregation(name='COMBINE runtime verification')
            db.add(a);db.flush();aggregation_id=a.id
            owner=f'combine-runtime-test-{uuid4()}'
            db.add(Membership(aggregation_id=a.id,subject=owner,role='aggregator'))
            data=parse_inc((settings.reference_dir/'wdp.inc').read_text())
            row=Run(aggregation_id=a.id,owner=owner,model='wdp',model_version='combine-1.0.0',
                    snapshot={'dataset':data.to_dict(),'params':Parameters().model_dump(mode='json')})
            db.add(row);db.commit();identifier=row.id
        def completed():
            with Session() as db:
                row=db.get(Run,identifier)
                if row.state in {'failed','infeasible','timeout'}:raise AssertionError(row.error)
                return row if row.state=='succeeded' else None
        result=until(completed)
        assert abs(result.result['objective']-270.27)<1e-7
        report['docker_worker_objective']=result.result['objective']
        docker('compose','-f','compose.yaml','-f','compose.dev.yaml','restart','api','worker')
        until(lambda:request('http://localhost:8001/health')[0]==200)
        assert completed().result==result.result
        report['persistence_after_restart']=True
        before={name:docker('inspect',container,'--format','{{.Image}} {{.State.StartedAt}}').strip() for name,container in CONTAINERS.items()}
        source=ROOT/'app'/'__init__.py'
        css=ROOT.parent/'combine_fe'/'src'/'style.css'
        old_source,old_css=source.read_text(),css.read_text()
        try:
            source.write_text(old_source+'\n# combine runtime reload probe\n')
            css.write_text(old_css+'\n/* combine runtime HMR probe */\n')
            until(lambda:'combine runtime HMR probe' in request('http://localhost:8081/src/style.css')[1])
            def reloaded():
                logs=docker('compose','-f','compose.yaml','-f','compose.dev.yaml','logs','--since','20s','api','worker')
                return 'Reloading' in logs and ('change detected' in logs or 'changes detected' in logs)
            until(reloaded)
            until(lambda:request('http://localhost:8001/health')[0]==200)
            after={name:docker('inspect',CONTAINERS[name],'--format','{{.Image}} {{.State.StartedAt}}').strip() for name in before}
            assert before==after
            report['api_worker_reload_and_frontend_hmr_without_rebuild']=True
        finally:
            source.write_text(old_source);css.write_text(old_css)
        for name in ['api','worker','frontend']:
            uid=docker('exec',CONTAINERS[name],'id','-u').strip()
            assert uid!='0'
        frontend_networks=json.loads(docker('inspect',CONTAINERS['frontend'],'--format','{{json .NetworkSettings.Networks}}'))
        assert 'combine-database' not in frontend_networks
        report['non_root_and_frontend_network_isolation']=True
        with Session() as db:
            assert db.scalar(text("SELECT current_user"))=='combine_app'
            assert not db.scalar(text("SELECT rolsuper OR rolcreatedb OR rolcreaterole FROM pg_roles WHERE rolname=current_user"))
            assert db.scalar(text("SELECT count(*) FROM information_schema.table_privileges WHERE table_schema='public' AND grantee IN ('combine_app','PUBLIC') AND privilege_type IN ('INSERT','UPDATE','DELETE')"))==0
        report['database_role_isolation']=True
        (ROOT/'docs'/'runtime-verification.json').write_text(json.dumps(report,indent=2)+'\n')
        print(json.dumps(report,indent=2))
    finally:
        if aggregation_id:
            with Session() as db:
                if identifier:
                    db.execute(delete(Artifact).where(Artifact.run_id==identifier))
                    db.execute(delete(Run).where(Run.id==identifier))
                db.execute(delete(Membership).where(Membership.aggregation_id==aggregation_id))
                db.execute(delete(Aggregation).where(Aggregation.id==aggregation_id))
                db.commit()


if __name__=='__main__':main()
