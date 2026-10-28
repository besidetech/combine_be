"""Build model inputs from application data, independently of Excel and GAMS files."""
import numpy as np

from .inc import Dataset, InputError
from .prepare import add_domain, generate_energy_scenarios, price_scenarios
from .validation import validate_model_input


def offer_data(offers: list[dict]) -> tuple[Dataset,dict]:
    if len({o["id"] for o in offers}) != len(offers):
        raise InputError("Identificativi offerta duplicati")
    prosumers = list(dict.fromkeys(o["prosumer"] for o in offers))
    buys = sorted((o for o in offers if o["direction"]=="buy"),key=lambda o:-o["price"])
    sales = sorted((o for o in offers if o["direction"]=="sell"),key=lambda o:o["price"])
    d = Dataset()
    for name,prefix,count,aliases in [("setk","k",len(prosumers),["k"]),("seti","i",len(buys),["i","l"]),("setj","j",len(sales),["j","m"])]:
        add_domain(d,name,prefix,count,aliases)
    d.scalars = {"numk":len(prosumers),"numi":len(buys),"numj":len(sales)}
    mapping = {}
    for dim,rows,price,minimum,maximum,association in [("i",buys,"pp","pqmin","pqmax","gamma"),("j",sales,"sp","sqmin","sqmax","delta")]:
        for parameter,field in [(price,"price"),(minimum,"minimum"),(maximum,"maximum")]:
            d.put(parameter,[dim],{label:o[field] for label,o in zip(d.domain(dim),rows)})
        d.put(association,[dim,"k"],{f"{label}.{k}":float(o["prosumer"]==prosumer) for label,o in zip(d.domain(dim),rows) for k,prosumer in zip(d.domain("k"),prosumers)})
        mapping.update({label:{"offer_id":o["id"],"prosumer":o["prosumer"]} for label,o in zip(d.domain(dim),rows)})
    validate_model_input(d,"wdp")
    return d,mapping


def energy_data(energy: dict, *, deterministic=False, scenarios=None, seed=0) -> Dataset:
    arrays = {}
    for name,field in [("d","demand"),("r","renewable"),("pacq","purchase_tariffs"),("pvend","sale_tariffs")]:
        try:
            array = np.asarray(energy[field],dtype=float)
        except (ValueError,TypeError) as exc:
            raise InputError(f"Profilo non rettangolare: {field}") from exc
        if array.ndim==1:
            array = array[None,:]
        if array.ndim!=2 or not array.size or not np.all(np.isfinite(array)):
            raise InputError(f"Profilo mancante o non valido: {field}")
        arrays[name] = array
    G,T = arrays["d"].shape
    if T>1000 or G>1000 or any(a.shape!=(G,T) for a in arrays.values()):
        raise InputError("Tutti i profili devono avere gli stessi giorni tipo e periodi (massimo 1000 per asse)")
    d = Dataset()
    add_domain(d,"periodi","t",T,["t","h"])
    add_domain(d,"giornatetipo","g",G,["g"])
    groups = [("sn","k","non_interruptible",["k","i"]),("si","j","interruptible",["j"]),("sistemi","m","storages",["m"])]
    for name,prefix,field,aliases in groups:
        labels = [o["id"] for o in energy[field]]
        if len(set(labels))!=len(labels):
            raise InputError(f"Identificativi duplicati: {field}")
        d.sets[name]=labels
        d.aliases.update({a:name for a in aliases})
    for dim,field,mapping in [
        ("k","non_interruptible",{"dd":"hourly_energy","n":"duration","lo":"earliest","up":"latest"}),
        ("j","interruptible",{"enmax":"max_hourly_energy","enmin":"min_hourly_energy","domandaesi":"energy","low":"earliest","upp":"latest"}),
        ("m","storages",{"storagecapacity":"capacity","stoiniz":"initial","eta":"retention","etain":"input_efficiency","etaout":"output_efficiency","filb":"minimum_fraction","fiub":"maximum_fraction","csiin":"charge_fraction","csiout":"discharge_fraction"}),
    ]:
        for parameter,key in mapping.items():
            d.put(parameter,[dim],{o["id"]:o[key] for o in energy[field]})
    for name,array in arrays.items():
        dims = ["t","g"] if name in {"d","r"} else ["g","t"]
        d.put(name,dims,{(".".join((t,g)) if dims[0]=="t" else ".".join((g,t))):array[gi,ti]
             for gi,g in enumerate(d.domain("g")) for ti,t in enumerate(d.domain("t"))})
    d.validate()
    validate_model_input(d,"bgp1")
    return d if deterministic else generate_energy_scenarios(d,seed=seed,**(scenarios or {}))


def prepare_native(request) -> tuple[Dataset,dict]:
    if request.model=="wdp":
        data,mapping=offer_data([o.model_dump() for o in request.offers])
        return data,{"offer_mapping":mapping}
    if request.model=="bgp1":
        return energy_data(request.energy.model_dump(),deterministic=request.deterministic,
                           scenarios=request.scenarios.model_dump(),seed=request.seed),{}
    prices=request.prices.model_dump()
    probabilities=prices.pop("probabilities")
    if probabilities is None:
        probabilities=request.scenarios.probabilities
    return price_scenarios(**prices,scenarios=request.scenarios.count,seed=request.seed,
                           probabilities=probabilities),{"direction":request.prices.direction}
