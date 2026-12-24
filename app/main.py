from datetime import datetime
from copy import deepcopy
import hashlib
import io
import json
from pathlib import Path
from typing import Annotated, Literal

from fastapi import Depends, FastAPI, File, HTTPException, Query, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import Response
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session as DbSession

from .auth import User, current_user, local_login
from .config import settings
from .db import Aggregation, Artifact, InputFile, Membership, Offer, Proposal, Resource, Run, get_db, now
from .schemas import AggregationCreate, AuthConfig, Confirmation, LocalLogin, LocalToken, MemberCreate, OfferCreate, PrepareInput, PricingContinuation, ResourceCreate, RunCreate, RunView, Strict
from .services import artifact, catalog_dataset, confirm_proposals, member, owned
from .solver.inc import Dataset, InputError, export_inc, parse_inc
from .solver.models import MODEL_VERSION, validate_wdp
from .solver.prepare import REFERENCES, EXCEL_REFERENCES, generate_energy_scenarios, import_excel
from .solver.native import prepare_native
from .solver.validation import validate_model_input

app = FastAPI(title="COMBINE API",version=MODEL_VERSION,description="Pipeline Python WDP/BGP. Le elaborazioni sono asincrone; le offerte BGP entrano nel catalogo solo tramite conferma esplicita.")
app.add_middleware(CORSMiddleware,allow_origins=settings.cors_origins,allow_methods=["GET","POST","PUT","DELETE"],allow_headers=["Authorization","Content-Type"])
Db = Annotated[DbSession,Depends(get_db)]
Identity = Annotated[User,Depends(current_user)]
PREFIX = "/api/v1"


@app.exception_handler(InputError)
async def input_error(_,exc):
    from fastapi.responses import JSONResponse
    return JSONResponse(status_code=422,content={"detail":str(exc)})


@app.get("/health",tags=["health"])
def health(db: Db) -> dict:
    try:
        db.execute(text("SELECT 1 FROM combine_db.alembic_version"))
    except Exception as exc:
        raise HTTPException(503,"Database o migrazioni non disponibili") from exc
    return {"status":"ok","model_version":MODEL_VERSION}


@app.get(f"{PREFIX}/auth/config", response_model=AuthConfig, response_model_exclude_none=True, tags=["identity"])
def auth_config():
    if settings.auth_mode == "local":
        return {"mode":"local"}
    return {"mode":"keycloak","token_endpoint":f"/auth/realms/{settings.keycloak_realm}/protocol/openid-connect/token",
            "client_id":settings.keycloak_frontend_client_id}


@app.post(f"{PREFIX}/auth/login", response_model=LocalToken, tags=["identity"])
def login_local(body: LocalLogin):
    return local_login(body.username, body.password)


@app.get(f"{PREFIX}/me",tags=["identity"])
def me(user: Identity) -> dict:
    return {"sub":user.sub,"username":user.username,"roles":sorted(user.roles)}


@app.get(f"{PREFIX}/aggregations",tags=["data"])
def aggregations(db: Db,user: Identity) -> list[dict]:
    rows = db.execute(select(Aggregation,Membership.role).join(Membership).where(Membership.subject==user.sub).order_by(Aggregation.created_at))
    return [{"id":a.id,"name":a.name,"role":role} for a,role in rows]


@app.post(f"{PREFIX}/aggregations",status_code=201,tags=["data"])
def create_aggregation(body: AggregationCreate,db: Db,user: Identity) -> dict:
    row = Aggregation(name=body.name)
    db.add(row)
    db.flush()
    db.add(Membership(aggregation_id=row.id,subject=user.sub,role="aggregator"))
    db.commit()
    return {"id":row.id,"name":row.name,"role":"aggregator"}


@app.get(f"{PREFIX}/aggregations/{{aggregation_id}}/members",tags=["data"])
def members(aggregation_id: str,db: Db,user: Identity) -> list[dict]:
    member(db,aggregation_id,user,True)
    return [{"subject":m.subject,"role":m.role} for m in db.scalars(select(Membership).where(Membership.aggregation_id==aggregation_id))]


@app.post(f"{PREFIX}/aggregations/{{aggregation_id}}/members",status_code=201,tags=["data"])
def add_member(aggregation_id: str,body: MemberCreate,db: Db,user: Identity) -> dict:
    member(db,aggregation_id,user,True)
    if db.get(Membership,(aggregation_id,body.subject)):
        raise HTTPException(409,"Utente già presente nell'aggregazione")
    db.add(Membership(aggregation_id=aggregation_id,subject=body.subject,role=body.role))
    db.commit()
    return body.model_dump()


@app.get(f"{PREFIX}/resources",tags=["data"])
def resources(aggregation_id: str,db: Db,user: Identity) -> list[dict]:
    role = member(db,aggregation_id,user)
    query = select(Resource).where(Resource.aggregation_id==aggregation_id)
    if role.role != "aggregator":
        query = query.where(Resource.owner==user.sub)
    return [{"id":r.id,"aggregation_id":r.aggregation_id,"kind":r.kind,"name":r.name,"payload":r.payload,"owner":r.owner} for r in db.scalars(query.order_by(Resource.created_at))]


@app.post(f"{PREFIX}/resources",status_code=201,tags=["data"])
def create_resource(body: ResourceCreate,db: Db,user: Identity) -> dict:
    member(db,body.aggregation_id,user)
    if len(json.dumps(body.payload)) > settings.upload_limit_bytes:
        raise HTTPException(413,"Dati troppo grandi")
    row = Resource(**body.model_dump(),owner=user.sub)
    db.add(row)
    db.commit()
    return {"id":row.id}


@app.put(f"{PREFIX}/resources/{{resource_id}}",tags=["data"])
def update_resource(resource_id: str,body: ResourceCreate,db: Db,user: Identity) -> dict:
    row = owned(db,Resource,resource_id,user)
    if row.aggregation_id != body.aggregation_id:
        raise HTTPException(422,"Aggregazione non modificabile")
    row.kind,row.name,row.payload = body.kind,body.name,body.payload
    db.commit()
    return {"id":row.id}


@app.get(f"{PREFIX}/references",tags=["inputs"])
def references(user: Identity) -> list[dict]:
    return [{"id":name,"path":path,"model":"bgp1" if name=="bgp1_det" else name} for name,path in REFERENCES.items()]


@app.get(f"{PREFIX}/inputs/templates/{{model}}",tags=["inputs"],description="Scarica il modello Excel compatibile, con intervalli denominati già configurati. Contiene dati di esempio modificabili.")
def input_template(model: Literal["wdp","bgp1","bgp2"],user: Identity):
    return Response((settings.reference_dir/EXCEL_REFERENCES[model]).read_bytes(),
                    media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition":f'attachment; filename="combine-{model}.xlsx"'})


@app.get(f"{PREFIX}/dashboard",tags=["runs"])
def dashboard(aggregation_id: str,db: Db,user: Identity) -> dict:
    role = member(db,aggregation_id,user)
    run_scope = [Run.aggregation_id==aggregation_id,Run.owner==user.sub]
    offer_scope = [Offer.aggregation_id==aggregation_id]
    if role.role != "aggregator":
        offer_scope.append(Offer.owner==user.sub)
    def count_runs(*conditions):
        return db.scalar(select(func.count()).select_from(Run).where(*run_scope,*conditions))
    return {"runs":count_runs(),"completed":count_runs(Run.state=="succeeded"),
            "active":count_runs(Run.state.in_(["queued","running","cancel_requested"])),
            "offers":db.scalar(select(func.count()).select_from(Offer).where(*offer_scope)),
            "pending_proposals":db.scalar(select(func.count()).select_from(Proposal).join(Run).where(*run_scope,Run.state=="succeeded",Proposal.confirmed_at.is_(None)))}


def save_input(db,user,aggregation_id,model,name,content,dataset,metadata):
    member(db,aggregation_id,user)
    row = InputFile(aggregation_id=aggregation_id,owner=user.sub,model=model,name=name,original=content,
                    sha256=hashlib.sha256(content).hexdigest(),dataset=dataset.to_dict(),metadata_json=metadata)
    db.add(row)
    db.commit()
    return {"id":row.id,"model":row.model,"name":row.name,"sha256":row.sha256,"dataset":row.dataset,"metadata":row.metadata_json}


@app.post(f"{PREFIX}/inputs/reference/{{reference_id}}",status_code=201,tags=["inputs"])
def load_reference(reference_id: str,aggregation_id: str,db: Db,user: Identity) -> dict:
    if reference_id not in REFERENCES:
        raise HTTPException(404,"Riferimento non trovato")
    content = (settings.reference_dir/REFERENCES[reference_id]).read_bytes()
    model = "bgp1" if reference_id=="bgp1_det" else reference_id
    suggested = {"day":3,"storage":5} if model=="bgp1" else {}
    return save_input(db,user,aggregation_id,model,Path(REFERENCES[reference_id]).name,content,parse_inc(content.decode("utf-8-sig")),{"source":"reference","reference_id":reference_id,"frozen_scenarios":True,"suggested_params":suggested})


@app.post(f"{PREFIX}/inputs/prepare",status_code=201,tags=["inputs"],description="Prepara nuovi dati applicativi WDP/BGP senza Excel, .inc o sorgenti esterni. Profili 1D per un giorno tipo o 2D giorni×periodi; scenari e probabilità configurabili.")
def prepare_input(body: PrepareInput,db: Db,user: Identity) -> dict:
    member(db,body.aggregation_id,user)
    data,metadata=prepare_native(body)
    validate_model_input(data,body.model)
    original=body.model_dump_json().encode()
    return save_input(db,user,body.aggregation_id,body.model,body.name,original,data,
                      {"source":"native","seed":body.seed,"deterministic":body.deterministic,
                       "scenarios":body.scenarios.model_dump(),**metadata})


@app.post(f"{PREFIX}/inputs/upload",status_code=201,tags=["inputs"])
async def upload(aggregation_id: str,model: Literal["wdp","bgp1","bgp2"],db: Db,user: Identity,
                 file: UploadFile = File(...),seed: int=Query(0,ge=0,le=2**32-1),deterministic: bool=False,direction: Literal["buy","sell"]="sell",scenario_count: int | None=Query(None,ge=1,le=1000)) -> dict:
    member(db,aggregation_id,user)
    content = await file.read(settings.upload_limit_bytes+1)
    if len(content) > settings.upload_limit_bytes:
        raise HTTPException(413,"File oltre il limite di caricamento")
    name = Path(file.filename or "input").name
    if name.endswith(".inc"):
        try:
            data = parse_inc(content.decode("utf-8-sig"))
        except UnicodeDecodeError as exc:
            raise HTTPException(422,"Codifica .inc non valida; usare UTF-8") from exc
    elif name.endswith(".xlsx"):
        data = import_excel(content,model,seed,deterministic,direction,scenario_count)
    else:
        raise HTTPException(422,"Formati consentiti: .xlsx, .inc")
    validate_model_input(data,model)
    return save_input(db,user,aggregation_id,model,name,content,data,{"source":"upload","seed":seed,"deterministic":deterministic,"direction":direction,"scenario_count":scenario_count})


class JsonInput(Strict):
    aggregation_id: str
    model: Literal["wdp","bgp1","bgp2"]
    name: str
    dataset: dict
    source_input_id: str | None = None


@app.post(f"{PREFIX}/inputs/json",status_code=201,tags=["inputs"])
def json_input(body: JsonInput,db: Db,user: Identity) -> dict:
    data = Dataset.from_dict(body.dataset)
    content = json.dumps(body.dataset,allow_nan=False).encode()
    if len(content)>settings.upload_limit_bytes:
        raise HTTPException(413,"Dati troppo grandi")
    if body.source_input_id:
        source = owned(db,InputFile,body.source_input_id,user)
        if source.aggregation_id != body.aggregation_id or source.model != body.model:
            raise HTTPException(422,"Input di origine incompatibile")
    return save_input(db,user,body.aggregation_id,body.model,body.name,content,data,{"source":"edited","source_input_id":body.source_input_id})


@app.get(f"{PREFIX}/inputs",tags=["inputs"])
def inputs(aggregation_id: str,db: Db,user: Identity,limit: int=Query(50,ge=1,le=100),offset: int=Query(0,ge=0)) -> list[dict]:
    member(db,aggregation_id,user)
    return [{"id":r.id,"model":r.model,"name":r.name,"sha256":r.sha256,"created_at":r.created_at,"metadata":r.metadata_json} for r in db.scalars(select(InputFile).where(InputFile.aggregation_id==aggregation_id,InputFile.owner==user.sub).order_by(InputFile.created_at.desc()).limit(limit).offset(offset))]


@app.get(f"{PREFIX}/inputs/{{input_id}}",tags=["inputs"])
def get_input(input_id: str,db: Db,user: Identity) -> dict:
    row = owned(db,InputFile,input_id,user)
    return {"id":row.id,"model":row.model,"name":row.name,"dataset":row.dataset,"metadata":row.metadata_json}


@app.get(f"{PREFIX}/inputs/{{input_id}}/download",tags=["inputs"])
def download_input(input_id: str,db: Db,user: Identity,format: Literal["original","inc"]="original"):
    row = owned(db,InputFile,input_id,user)
    content = row.original if format=="original" else export_inc(Dataset.from_dict(row.dataset)).encode()
    return Response(content,media_type="application/octet-stream")


@app.post(f"{PREFIX}/runs",status_code=202,response_model=RunView,tags=["runs"])
def create_run(body: RunCreate,db: Db,user: Identity):
    member(db,body.aggregation_id,user,body.model=="wdp")
    mapping = {}
    provenance = []
    suggested = {}
    input_direction = None
    if body.input_id:
        source = owned(db,InputFile,body.input_id,user)
        if source.aggregation_id != body.aggregation_id or source.model != ("bgp1" if body.model=="bgp" else body.model):
            raise HTTPException(422,"Input incompatibile con modello o aggregazione")
        data = Dataset.from_dict(source.dataset)
        while source:
            if not mapping:
                mapping = source.metadata_json.get("offer_mapping",{})
            if not suggested:
                suggested = source.metadata_json.get("suggested_params",{})
            if input_direction is None:
                input_direction = source.metadata_json.get("direction")
            provenance.append({"id":source.id,"sha256":source.sha256,"name":source.name,"metadata":source.metadata_json})
            source_id = source.metadata_json.get("source_input_id")
            source = owned(db,InputFile,source_id,user) if source_id else None
            if len(provenance)>100:
                raise HTTPException(422,"Catena input troppo lunga")
    elif body.catalog_slot is not None:
        data,mapping = catalog_dataset(db,body.aggregation_id,body.catalog_slot,body.offer_ids)
    else:
        data = Dataset.from_dict(body.dataset)
    resource_snapshots = []
    for resource_id in body.resource_ids:
        resource = owned(db,Resource,resource_id,user)
        if resource.aggregation_id != body.aggregation_id:
            raise HTTPException(422,"Risorsa di un'altra aggregazione")
        patches = resource.payload.get("parameters",{})
        if not isinstance(patches,dict):
            raise HTTPException(422,"I parametri della risorsa devono essere un oggetto")
        for name,values in patches.items():
            if name not in data.parameters or not isinstance(values,dict):
                raise HTTPException(422,f"Parametro risorsa non riconosciuto: {name}")
            data.parameters[name] = data.parameters[name] | values
        resource_snapshots.append({"id":resource.id,"kind":resource.kind,"name":resource.name,"payload":resource.payload})
    data.validate()
    if body.scenario_generation is not None:
        if body.model not in {"bgp1","bgp"}:
            raise HTTPException(422,"La rigenerazione energetica è disponibile per BGP fase 1")
        data=generate_energy_scenarios(data,seed=body.params.seed,**body.scenario_generation.model_dump())
    validate_model_input(data,body.model)
    if body.model=="wdp":
        validate_wdp(data)
    params = body.params.model_dump(mode="json")
    for name in ["day","storage"]:
        if params[name] is None and name in suggested:
            params[name] = suggested[name]
    if input_direction and "direction" not in body.params.model_fields_set:
        params["direction"] = input_direction
    params["time_limit"] = min(params["time_limit"],settings.max_run_seconds)
    row = Run(aggregation_id=body.aggregation_id,owner=user.sub,input_id=body.input_id,model=body.model,model_version=MODEL_VERSION,
              snapshot={"name":body.name or (provenance[0]["name"] if provenance else "Nuova elaborazione"),"dataset":data.to_dict(),"params":params,"offer_mapping":mapping,"resources":resource_snapshots,"input_provenance":provenance,"scenario_generation":body.scenario_generation.model_dump() if body.scenario_generation else None,"catalog_slot":body.catalog_slot.isoformat() if body.catalog_slot else None})
    db.add(row)
    db.commit()
    return row


@app.get(f"{PREFIX}/runs",tags=["runs"])
def runs(aggregation_id: str,db: Db,user: Identity,limit: int=Query(50,ge=1,le=100),offset: int=Query(0,ge=0),
         model: Literal["wdp","bgp1","bgp2","bgp"] | None=None,state: str | None=None,
         q: str=Query("",max_length=200),created_from: datetime | None=None,created_to: datetime | None=None) -> list[dict]:
    member(db,aggregation_id,user)
    query = select(Run).where(Run.aggregation_id==aggregation_id,Run.owner==user.sub)
    if model:
        query=query.where(Run.model==model)
    if state:
        query=query.where(Run.state==state)
    if q:
        pattern="%"+q.replace("\\","\\\\").replace("%","\\%").replace("_","\\_")+"%"
        query=query.where(Run.snapshot["name"].astext.ilike(pattern,escape="\\") | Run.id.ilike(pattern,escape="\\"))
    for stamp,comparison in [(created_from,Run.created_at.__ge__),(created_to,Run.created_at.__le__)]:
        if stamp is not None:
            if stamp.tzinfo is None:
                raise HTTPException(422,"Il filtro data richiede il fuso orario")
            query=query.where(comparison(stamp))
    return [{"id":r.id,"name":r.snapshot.get("name","Elaborazione"),"model":r.model,"source_run_id":r.snapshot.get("source_run_id"),"state":r.state,"created_at":r.created_at,"finished_at":r.finished_at,"objective":r.result.get("objective") if r.result else None,"error":r.error} for r in db.scalars(query.order_by(Run.created_at.desc()).limit(limit).offset(offset))]


@app.get(f"{PREFIX}/runs/{{run_id}}",response_model=RunView,tags=["runs"])
def get_run(run_id: str,db: Db,user: Identity):
    return owned(db,Run,run_id,user)


@app.post(f"{PREFIX}/runs/{{run_id}}/cancel",tags=["runs"])
def cancel(run_id: str,db: Db,user: Identity) -> dict:
    row = owned(db,Run,run_id,user)
    if row.state=="queued":
        row.state,row.finished_at = "cancelled",now()
    elif row.state in {"running","cancel_requested"}:
        row.state = "cancel_requested"
    else:
        raise HTTPException(409,"Elaborazione già conclusa")
    db.commit()
    return {"id":row.id,"state":row.state}


@app.post(f"{PREFIX}/runs/{{run_id}}/retry",status_code=202,response_model=RunView,tags=["runs"])
def retry(run_id: str,db: Db,user: Identity):
    row = owned(db,Run,run_id,user)
    if row.state in {"queued","running","cancel_requested"}:
        raise HTTPException(409,"Elaborazione ancora attiva")
    clone = Run(aggregation_id=row.aggregation_id,owner=user.sub,input_id=row.input_id,parent_id=row.id,model=row.model,model_version=MODEL_VERSION,snapshot=row.snapshot)
    db.add(clone)
    db.commit()
    return clone


@app.post(f"{PREFIX}/runs/{{run_id}}/price",status_code=202,response_model=RunView,tags=["runs"],
          description="Esegue BGP-P sulle quantità congelate di un BGP-Q completato, senza ricalcolarle. Le proposte richiedono conferma esplicita.")
def price_quantities(run_id: str,body: PricingContinuation,db: Db,user: Identity):
    source = owned(db,Run,run_id,user)
    if source.model != "bgp1" or source.state != "succeeded" or not source.result:
        raise HTTPException(409,"Selezionare un'elaborazione BGP-Q completata")
    snapshot = deepcopy(source.snapshot)
    snapshot["params"].update(body.model_dump(mode="json"))
    snapshot["params"]["time_limit"] = min(body.time_limit,settings.max_run_seconds)
    snapshot["source_run_id"] = source.id
    snapshot["name"] = (source.snapshot.get("name","BGP-Q")[:170]+" · prezzi")
    snapshot["source_quantities"] = deepcopy(source.result)
    row = Run(aggregation_id=source.aggregation_id,owner=user.sub,input_id=source.input_id,parent_id=source.id,
              model="bgp",model_version=MODEL_VERSION,snapshot=snapshot)
    db.add(row)
    db.commit()
    return row


@app.get(f"{PREFIX}/runs/{{run_id}}/artifacts",tags=["runs"])
def artifacts(run_id: str,db: Db,user: Identity) -> list[dict]:
    owned(db,Run,run_id,user)
    return [{"id":r.id,"name":r.name,"sha256":r.sha256,"media_type":r.media_type,"size":len(r.content)} for r in db.scalars(select(Artifact).where(Artifact.run_id==run_id).order_by(Artifact.name))]


@app.get(f"{PREFIX}/runs/{{run_id}}/artifacts/{{artifact_id}}",tags=["runs"])
def download_artifact(run_id: str,artifact_id: str,db: Db,user: Identity):
    owned(db,Run,run_id,user)
    row = db.get(Artifact,artifact_id)
    if row is None or row.run_id != run_id:
        raise HTTPException(404,"Artefatto non trovato")
    return Response(row.content,media_type=row.media_type,headers={"Content-Disposition":f'attachment; filename="{row.name}"'})


@app.get(f"{PREFIX}/runs/{{run_id}}/proposals",tags=["offers"])
def proposals(run_id: str,db: Db,user: Identity) -> list[dict]:
    owned(db,Run,run_id,user)
    return [{"id":r.id,"slot":r.slot,"direction":r.direction,"quantity":r.quantity,"price":r.price,"confirmed_at":r.confirmed_at} for r in db.scalars(select(Proposal).where(Proposal.run_id==run_id).order_by(Proposal.slot,Proposal.direction))]


@app.post(f"{PREFIX}/runs/{{run_id}}/confirm",tags=["offers"],description="Conferma esplicitamente le proposte selezionate. Idempotente anche con richieste concorrenti; una sola offerta per proposta.")
def confirm(run_id: str,body: Confirmation,db: Db,user: Identity) -> list[dict]:
    return [{"id":r.id,"proposal_id":r.proposal_id} for r in confirm_proposals(db,run_id,body.proposal_ids,user)]


@app.get(f"{PREFIX}/offers",tags=["offers"])
def offers(aggregation_id: str,db: Db,user: Identity,slot: datetime | None=None,limit: int=Query(100,ge=1,le=1000),offset: int=Query(0,ge=0),run_id: str | None=None) -> list[dict]:
    role = member(db,aggregation_id,user)
    query = select(Offer).where(Offer.aggregation_id==aggregation_id)
    if role.role != "aggregator":
        query = query.where(Offer.owner==user.sub)
    if run_id:
        source=owned(db,Run,run_id,user)
        if source.aggregation_id != aggregation_id:
            raise HTTPException(422,"Elaborazione di un'altra comunità")
        query=query.join(Proposal,Offer.proposal_id==Proposal.id).where(Proposal.run_id==run_id)
    if slot is not None:
        if slot.tzinfo is None:
            raise HTTPException(422,"Il fuso orario è obbligatorio")
        query = query.where(Offer.slot==slot)
    return [{"id":r.id,"prosumer":r.prosumer,"slot":r.slot,"direction":r.direction,"minimum":r.minimum,"maximum":r.maximum,"price":r.price,"proposal_id":r.proposal_id} for r in db.scalars(query.order_by(Offer.slot,Offer.created_at).limit(limit).offset(offset))]


@app.post(f"{PREFIX}/offers",status_code=201,tags=["offers"])
def create_offer(body: OfferCreate,db: Db,user: Identity) -> dict:
    role = member(db,body.aggregation_id,user)
    if role.role != "aggregator" and body.prosumer != user.sub:
        raise HTTPException(403,"È possibile inserire solo offerte proprie")
    row = Offer(**body.model_dump(),owner=user.sub)
    db.add(row)
    db.commit()
    return {"id":row.id}
