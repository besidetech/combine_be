"""Named-range Excel imports and NumPy equivalents of DatiInputWDP/BGP_1/BGP_2."""
from __future__ import annotations

import copy
import io
import math
from pathlib import Path
import zipfile

import numpy as np
from openpyxl import load_workbook

from .inc import Dataset, InputError

REFERENCES = {
    "wdp": "wdp.inc",
    "bgp1": "bgp1.inc",
    "bgp1_det": "bgp1_det.inc",
    "bgp2": "bgp2.inc",
}
EXCEL_REFERENCES = {"wdp": "wdp.xlsx", "bgp1": "bgp1.xlsx", "bgp2": "bgp2.xlsx"}


class NamedWorkbook:
    def __init__(self, content: bytes):
        # openpyxl intentionally uses cached values; there is no Excel runtime.
        try:
            with zipfile.ZipFile(io.BytesIO(content)) as archive:
                if sum(x.file_size for x in archive.infolist()) > 100_000_000:
                    raise InputError("Workbook espanso oltre 100 MB")
            self.book = load_workbook(io.BytesIO(content), data_only=True, keep_links=False)
        except InputError:
            raise
        except Exception as exc:
            raise InputError("File Excel non valido") from exc

    def values(self, name: str) -> np.ndarray:
        defined = self.book.defined_names.get(name)
        if defined is None:
            raise InputError(f"Intervallo denominato mancante: {name}")
        try:
            targets = list(defined.destinations)
            if len(targets) != 1:
                raise ValueError("intervallo multiplo")
            sheet, region = targets[0]
            cells = self.book[sheet][region]
            if not isinstance(cells, tuple):
                cells = ((cells,),)
            values = np.array([[c.value for c in row] for row in cells], dtype=float)
        except Exception as exc:
            raise InputError(f"Intervallo Excel non leggibile: {name}") from exc
        if not np.all(np.isfinite(values)):
            raise InputError(f"Valori mancanti o formule senza cache: {name}")
        return values

    def scalar(self, name: str) -> float:
        values = self.values(name)
        if values.size != 1:
            raise InputError(f"Atteso scalare: {name}")
        return float(values.item())

    def count(self, name: str, allow_empty=False) -> int:
        value = self.scalar(name)
        if value != int(value) or not int(allow_empty is False) <= value <= 1000:
            raise InputError(f"Conteggio non valido: {name}")
        return int(value)


def add_domain(d: Dataset, name: str, prefix: str, count: int, aliases: list[str]):
    d.sets[name] = [f"{prefix}{n}" for n in range(1, count+1)]
    d.aliases.update({a: name for a in aliases})


def wdp_excel(content: bytes) -> Dataset:
    w = NamedWorkbook(content)
    d = Dataset()
    add_domain(d,"setk","k",w.count("numProsumer"),["k"])
    add_domain(d,"setj","j",w.count("numOV",True),["j","m"])
    add_domain(d,"seti","i",w.count("numOA",True),["i","l"])
    d.scalars = {"numk":len(d.domain("k")),"numj":len(d.domain("j")),"numi":len(d.domain("i"))}
    for name, excel, dim in [("pp","PrezzoMaxAcquisto","i"),("sp","PrezzoMinVendita","j"),
                            ("pqmin","Qmin","i"),("pqmax","Qmax","i"),("sqmin","QminV","j"),("sqmax","QmaxV","j")]:
        values = w.values(excel).ravel()
        if len(values) != len(d.domain(dim)):
            raise InputError(f"Numero offerte e intervallo {excel} discordanti")
        d.put(name,[dim],dict(zip(d.domain(dim),values)))
    for name, dim in [("gamma","i"),("delta","j")]:
        values = w.values(name)
        if values.shape != (len(d.domain(dim)),len(d.domain("k"))):
            raise InputError(f"Dimensioni associazioni {name} discordanti")
        if np.any((values != 0) & (values != 1)):
            raise InputError("Associazioni prosumer non binarie")
        d.put(name,[dim,"k"],{f"{a}.{b}":values[x,y] for x,a in enumerate(d.domain(dim)) for y,b in enumerate(d.domain("k"))})
    # Spreadsheet row order is already the source priority order; preserve it.
    d.validate()
    return d


def bgp1_excel(content: bytes, seed: int = 0, deterministic=False, scenario_count=None) -> Dataset:
    w = NamedWorkbook(content)
    d = Dataset()
    for name,prefix,count,aliases in [("periodi","t","ore",["t","h"]),("sn","k","carichi",["k","i"]),
        ("si","j","carint",["j"]),("sistemi","m","numSto",["m"]),("giornatetipo","g","giornitipo",["g"])]:
        add_domain(d,name,prefix,w.count(count, count in {"carichi","carint","numSto"}),aliases)
    mappings = {
        "k": {"dd":"cons","n":"numh","mm":"orainiz","lo":"hmin","up":"hmax"},
        "j": {"enmax":"assor","enmin":"numhh","low":"hhmin","upp":"hhmax","domandaesi":"potenz"},
        "m": {"stoiniz":"stoiniz","eta":"effconserv","etain":"effIN","etaout":"effOUT","filb":"funzMIN","fiub":"funzMAX", "csiin":"rampaIN","csiout":"rampaOUT","costosistema":"costoSTO","storagecapacity":"stocap"},
        "g": {"numgiorni":"numgiorni"},
    }
    for dim, mapping in mappings.items():
        for name,excel in mapping.items():
            d.put(name,[dim],{label:w.scalar(f"{excel}{i}") for i,label in enumerate(d.domain(dim),1)})
    G,T = len(d.domain("g")),len(d.domain("t"))
    observations = {name:w.values(excel) for name,excel in [("d","domandaElettrica"),("r","rinnovabile"),("pacq","Pacq"),("pvend","Pven")]}
    if any(v.shape != (G,T) for v in observations.values()):
        raise InputError("Dimensioni dei profili discordanti con ore/giorni tipo")
    for name in ["pacq","pvend"]:
        d.put(name,["g","t"],{f"{g}.{t}":observations[name][gi,ti] for gi,g in enumerate(d.domain("g")) for ti,t in enumerate(d.domain("t"))})
    if deterministic:
        for name in ["d","r"]:
            d.put(name,["t","g"],{f"{t}.{g}":observations[name][gi,ti] for gi,g in enumerate(d.domain("g")) for ti,t in enumerate(d.domain("t"))})
    else:
        # Use the actual named range or an explicit user override.
        add_domain(d,"scenari","s",w.count("scenari") if scenario_count is None else scenario_count,["s"])
        S = len(d.domain("s"))
        d.put("prob",["s"],{s:1/S for s in d.domain("s")})
        rng = np.random.default_rng(seed)
        # s,t,g,{d,r} loop order mirrors MATLAB; RNG samples deliberately differ.
        noise = rng.standard_normal((S,T,G,2))
        for ni,name in enumerate(["d","r"]):
            d.put(name,["t","g","s"],{f"{t}.{g}.{s}":observations[name][gi,ti]*(1+.1*noise[si,ti,gi,ni])
                for ti,t in enumerate(d.domain("t")) for gi,g in enumerate(d.domain("g")) for si,s in enumerate(d.domain("s"))})
    d.validate()
    return d


def deterministic_scenario(d: Dataset) -> Dataset:
    d = copy.deepcopy(d)
    if d.has_domain("s"):
        return d
    add_domain(d,"scenari","s",1,["s"])
    d.put("prob",["s"],{"s1":1})
    for name in ["d","r"]:
        d.put(name,["t","g","s"],{f"{key}.s1":value for key,value in d.parameters[name].items()})
    d.validate()
    return d


def price_scenarios(mean=.22, sigma=.05, tariff=.15, betas=None, scenarios=50, seed=0, direction="sell", probabilities=None) -> Dataset:
    betas = [.2,.4,.6,.8,1.] if betas is None else betas
    if direction not in {"buy","sell"} or not all(math.isfinite(v) for v in [mean,sigma,tariff,*betas]) or sigma < 0:
        raise InputError("Parametri degli scenari prezzo non validi")
    if not isinstance(scenarios,int) or not 1 <= scenarios <= 1000 or not 1 <= len(betas) <= 100 or any(not 0 <= b <= 1 for b in betas):
        raise InputError("Numero scenari o frazioni non valido")
    weights = scenario_probabilities(scenarios, probabilities)
    d = Dataset()
    add_domain(d,"setn","i",len(betas),["i"])
    add_domain(d,"scenari","s",scenarios,["s"])
    spread = max(0,mean-tariff) if direction == "sell" else max(0,tariff-mean)
    d.scalars = {"delta":spread,"tv":tariff}
    prices = np.random.default_rng(seed).normal(mean,sigma,scenarios)
    d.put("beta",["i"],dict(zip(d.domain("i"),betas)))
    d.put("p",["s"],dict(zip(d.domain("s"),prices)))
    d.put("prob",["s"],dict(zip(d.domain("s"),weights)))
    sign = 1 if direction == "sell" else -1
    d.put("alfa",["s","i"],{f"{s}.{i}":float(sign*(price-(tariff+sign*beta*spread))>=0)
        for s,price in zip(d.domain("s"),prices) for i,beta in zip(d.domain("i"),betas)})
    return d


def bgp2_excel(content: bytes, seed=0, direction="sell", scenario_count=None) -> Dataset:
    w = NamedWorkbook(content)
    betas = w.values("Beta").ravel().tolist()
    if len(betas) != w.count("N_beta"):
        raise InputError("N_beta e Beta discordanti")
    count = scenario_count if scenario_count is not None else (w.count("scenari") if "scenari" in w.book.defined_names else 50)
    return price_scenarios(w.scalar("PV_atteso"),w.scalar("sigma"),w.scalar("Tariffa_vendita"),betas,count,seed,direction)


def import_excel(content: bytes, model: str, seed=0, deterministic=False, direction="sell", scenario_count=None) -> Dataset:
    if model == "wdp":
        return wdp_excel(content)
    if model == "bgp1":
        return bgp1_excel(content,seed,deterministic,scenario_count)
    if model == "bgp2":
        return bgp2_excel(content,seed,direction,scenario_count)
    raise InputError("Modello Excel non valido")


def scenario_probabilities(count: int, probabilities=None) -> list[float]:
    if not isinstance(count, int) or not 1 <= count <= 1000:
        raise InputError("Numero scenari consentito: 1–1000")
    weights = [1/count]*count if probabilities is None else list(probabilities)
    if len(weights) != count or any(not math.isfinite(x) or x < 0 for x in weights) or not math.isclose(sum(weights),1,abs_tol=1e-8):
        raise InputError("Le probabilità devono corrispondere agli scenari e sommare a uno")
    return weights


def generate_energy_scenarios(base: Dataset, count=50, seed=0, probabilities=None,
                              demand_sigma=.1, renewable_sigma=.1) -> Dataset:
    """Generate any supported scenario count from profiles or a frozen ensemble.

    For an ensemble, the probability-weighted profiles become the new baseline.
    Generation is explicit; imported frozen scenarios are otherwise unchanged.
    """
    base.validate()
    if any(not math.isfinite(x) or x < 0 for x in [demand_sigma,renewable_sigma]):
        raise InputError("Dispersioni degli scenari non valide")
    weights = scenario_probabilities(count,probabilities)
    d = copy.deepcopy(base)
    profiles = {}
    for name in ["d","r"]:
        if base.has_domain("s"):
            previous_weights = scenario_probabilities(len(base.domain("s")),[base.p("prob",s) for s in base.domain("s")])
            profiles[name] = {(t,g):sum(w*base.p(name,t,g,s) for s,w in zip(base.domain("s"),previous_weights)) for t in base.domain("t") for g in base.domain("g")}
        else:
            profiles[name] = {(t,g):base.p(name,t,g) for t in base.domain("t") for g in base.domain("g")}
    if base.has_domain("s"):
        scenario_set = d.aliases.get("s","s")
        # Regeneration cannot silently invent values for extra scenario tensors.
        extra = [name for name,dims in d.dimensions.items() if name not in {"d","r","prob"} and any(d.aliases.get(dim,dim)==scenario_set for dim in dims)]
        if extra:
            raise InputError(f"Rigenerazione non supportata per i parametri aggiuntivi: {', '.join(extra)}")
        d.sets[scenario_set] = [f"s{i}" for i in range(1,count+1)]
    else:
        add_domain(d,"scenari","s",count,["s"])
    d.put("prob",["s"],dict(zip(d.domain("s"),weights)))
    rng = np.random.default_rng(seed)
    noise = rng.standard_normal((count,len(d.domain("t")),len(d.domain("g")),2))
    for ni,(name,sigma) in enumerate([("d",demand_sigma),("r",renewable_sigma)]):
        d.put(name,["t","g","s"],{f"{t}.{g}.{s}":profiles[name][t,g]*(1+sigma*noise[si,ti,gi,ni])
              for ti,t in enumerate(d.domain("t")) for gi,g in enumerate(d.domain("g")) for si,s in enumerate(d.domain("s"))})
    d.validate()
    return d
