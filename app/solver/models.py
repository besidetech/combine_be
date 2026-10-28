"""COMBINE equations, translated from the three supplied GAMS models."""
from __future__ import annotations

import math
import time

import pyomo.environ as p
from pyomo.opt import TerminationCondition as TC

from .inc import Dataset, InputError

MODEL_VERSION = "combine-1.0.0"


class SolveError(RuntimeError):
    def __init__(self, status: str, message: str):
        super().__init__(message)
        self.status = status


def solve(model, seconds: float):
    if seconds <= 0:
        raise SolveError("timeout", "Tempo massimo esaurito")
    solver = p.SolverFactory("appsi_highs")
    solver.options.update(time_limit=seconds, mip_rel_gap=0.0, threads=1)
    result = solver.solve(model, load_solutions=False)
    status = result.solver.termination_condition
    if status == TC.maxTimeLimit:
        raise SolveError("timeout", "HiGHS: tempo massimo esaurito; ottimalità non provata")
    if status in {TC.infeasible, TC.infeasibleOrUnbounded}:
        raise SolveError("infeasible", f"HiGHS: {status}")
    if status == TC.unbounded:
        raise SolveError("unbounded", "HiGHS: problema illimitato")
    if status != TC.optimal:
        raise SolveError("failed", f"HiGHS: {status}")
    model.solutions.load_from(result)
    return result


def residuals(model) -> dict:
    violation = 0.0
    count = 0
    for c in model.component_data_objects(p.Constraint, active=True):
        body = p.value(c.body)
        lo = p.value(c.lower) if c.has_lb() else -math.inf
        up = p.value(c.upper) if c.has_ub() else math.inf
        violation = max(violation, lo - body, body - up)
        count += 1
    for v in model.component_data_objects(p.Var):
        value = p.value(v, exception=False)
        if value is None:
            continue
        violation = max(violation, (v.lb - value) if v.has_lb() else 0, (value - v.ub) if v.has_ub() else 0)
        if v.is_binary():
            violation = max(violation, abs(value - round(value)))
    if violation > 1e-5:
        raise SolveError("failed", f"Soluzione non valida: violazione {violation}")
    return {"max_violation": violation, "constraints_checked": count}


def validate_wdp(d: Dataset):
    d.validate()
    for domain, names in [("i", ["pp", "pqmin", "pqmax"]), ("j", ["sp", "sqmin", "sqmax"])]:
        for label in d.domain(domain):
            values = [d.p(name, label) for name in names]
            if min(values) < 0 or values[1] > values[2]:
                raise InputError(f"Offerta non valida: {label}")


def solve_wdp(d: Dataset, alfa=10.0, time_limit=120.0) -> dict:
    validate_wdp(d)
    if not math.isfinite(alfa) or alfa < 0:
        raise InputError("alfa deve essere finito e non negativo")
    started = time.monotonic()
    I, J = d.domain("i"), d.domain("j")
    best = None
    candidates = 0
    # For any positive traded Q, optimal uniform buy/sell prices are respectively
    # the minimum limit of accepted buyers / maximum limit of accepted sellers.
    # Enumerating these limits therefore covers every economically distinct optimum.
    for pp in sorted({d.p("pp", i) for i in I}):
        for sp in sorted({d.p("sp", j) for j in J}):
            if pp < sp:
                continue
            m = p.ConcreteModel()
            m.x = p.Var(I, domain=p.Binary)
            m.y = p.Var(J, domain=p.Binary)
            m.PQ = p.Var(I, domain=p.NonNegativeReals)
            m.SQ = p.Var(J, domain=p.NonNegativeReals)
            m.c = p.ConstraintList()
            for idx, i in enumerate(I):
                m.c.add(m.PQ[i] >= d.p("pqmin", i) * m.x[i])
                m.c.add(m.PQ[i] <= d.p("pqmax", i) * m.x[i])
                m.c.add(pp * m.x[i] <= d.p("pp", i))
                for later in I[idx + 1:]:
                    m.c.add(m.x[i] >= m.x[later])
                    m.c.add(m.PQ[i] >= d.p("pqmax", i) * m.x[later])
            for idx, j in enumerate(J):
                m.c.add(m.SQ[j] >= d.p("sqmin", j) * m.y[j])
                m.c.add(m.SQ[j] <= d.p("sqmax", j) * m.y[j])
                m.c.add(sp >= d.p("sp", j) * m.y[j])
                for later in J[idx + 1:]:
                    m.c.add(m.y[j] >= m.y[later])
                    m.c.add(m.SQ[j] >= d.p("sqmax", j) * m.y[later])
            m.balance = p.Constraint(expr=sum(m.PQ.values()) == sum(m.SQ.values()))
            m.obj = p.Objective(expr=(pp - sp + alfa) * sum(m.SQ.values()), sense=p.maximize)
            try:
                solve(m, time_limit - (time.monotonic() - started))
            except SolveError as exc:
                if exc.status == "infeasible":
                    continue
                raise
            candidates += 1
            obj = p.value(m.obj)
            if best is None or obj > best["objective"] + 1e-8:
                quantity = sum(p.value(v) for v in m.SQ.values())
                def offers(labels, accepted, quantities, association):
                    return [{"id": label, "accepted": round(p.value(accepted[label])), "quantity": p.value(quantities[label]),
                             "prosumers": [k for k in d.domain("k") if d.p(association, label, k, default=0) == 1]}
                            for label in labels]
                best = {"objective": obj, "quantity": quantity, "purchase_price": pp if quantity else 0.0,
                        "sale_price": sp if quantity else 0.0, "surplus": quantity * (pp-sp),
                        "purchases": offers(I, m.x, m.PQ, "gamma"), "sales": offers(J, m.y, m.SQ, "delta"),
                        "validation": residuals(m)}
    if best is None:
        best = {"objective": 0.0, "quantity": 0.0, "purchase_price": 0.0, "sale_price": 0.0, "surplus": 0.0,
                "purchases": [{"id": i, "accepted": 0, "quantity": 0, "prosumers": []} for i in I],
                "sales": [{"id": j, "accepted": 0, "quantity": 0, "prosumers": []} for j in J],
                "validation": {"max_violation": 0, "constraints_checked": 0}}
    return best | {"status": "optimal", "alfa": alfa, "price_pairs_solved": candidates,
                   "unique_prosumer_constraint": False, "model_version": MODEL_VERSION}


def solve_bgp1(d: Dataset, day=None, storage=None, pv_size=6.0, time_limit=120.0) -> dict:
    from .prepare import deterministic_scenario
    d = deterministic_scenario(d)
    T, K, J, S = d.domain("t"), d.domain("k"), d.domain("j"), d.domain("s")
    day = 1 if day is None else day
    storage = (1 if d.domain("m") else 0) if storage is None else storage
    if not T or not S or not 1 <= day <= len(d.domain("g")) or not 0 <= storage <= len(d.domain("m")):
        raise InputError("Giorno tipo o accumulo fuori intervallo")
    if pv_size < 0 or not math.isfinite(pv_size):
        raise InputError("Taglia fotovoltaico non valida")
    g = d.domain("g")[day-1]
    st = d.domain("m")[storage-1] if storage else None
    for k in K:
        lo, up, n = (d.p(v, k) for v in ["lo", "up", "n"])
        if not (1 <= lo <= up <= len(T) and n >= 1 and all(x == int(x) for x in [lo, up, n])) or d.p("dd", k) < 0:
            raise InputError(f"Finestra o durata non valida: {k}")
    for j in J:
        lo, up = d.p("low", j), d.p("upp", j)
        if not (1 <= lo <= up <= len(T)) or any(x != int(x) for x in [lo, up]) or d.p("domandaesi", j) < 0:
            raise InputError(f"Finestra o consumo non valido: {j}")
    vals = {name: d.p(name, st) for name in ["storagecapacity", "stoiniz", "eta", "etain", "etaout", "filb", "fiub", "csiin", "csiout"]} if st else {
        "storagecapacity": 0, "stoiniz": 0, "eta": 1, "etain": 1, "etaout": 1,
        "filb": 0, "fiub": 1, "csiin": 0, "csiout": 0,
    }
    if vals["storagecapacity"] < 0 or vals["stoiniz"] < 0 or not 0 <= vals["filb"] <= vals["fiub"] <= 1:
        raise InputError("Capacità o soglie accumulo non valide")
    if not all(0 < vals[v] <= 1 for v in ["eta", "etain", "etaout"]) or min(vals["csiin"], vals["csiout"]) < 0:
        raise InputError("Efficienze o rampe accumulo non valide")
    probabilities = [d.p("prob", s) for s in S]
    if any(v < 0 for v in probabilities) or not math.isclose(sum(probabilities), 1, abs_tol=1e-6):
        raise InputError("Le probabilità devono sommare a uno")
    m = p.ConcreteModel()
    m.x = p.Var(T, domain=p.NonNegativeReals)
    m.y = p.Var(T, domain=p.NonNegativeReals)
    m.start = p.Var(K, T, domain=p.Binary)
    m.gamma = p.Var(J, T, domain=p.Binary)
    m.ESN = p.Var(K, T, domain=p.NonNegativeReals)
    m.ESI = p.Var(J, T, domain=p.NonNegativeReals)
    m.charge = p.Var(T, S, domain=p.NonNegativeReals, bounds=(0, vals["csiin"] * vals["storagecapacity"]))
    m.discharge = p.Var(T, S, domain=p.NonNegativeReals, bounds=(0, vals["csiout"] * vals["storagecapacity"]))
    m.level = p.Var(T, S, domain=p.NonNegativeReals, bounds=(vals["filb"] * vals["storagecapacity"], vals["fiub"] * vals["storagecapacity"]))
    m.c = p.ConstraintList()
    for k in K:
        m.c.add(sum(m.start[k,t] for ti,t in enumerate(T, 1) if d.p("lo",k) <= ti <= d.p("up",k)) == 1)
        for ti,t in enumerate(T,1):
            m.c.add(m.ESN[k,t] == d.p("dd",k) * sum(m.start[k,h] for hi,h in enumerate(T,1) if ti-d.p("n",k)+1 <= hi <= ti))
    for j in J:
        window = [t for ti,t in enumerate(T,1) if d.p("low",j) <= ti <= d.p("upp",j)]
        m.c.add(sum(m.ESI[j,t] for t in window) == d.p("domandaesi",j))
        for t in window:
            m.c.add(m.ESI[j,t] >= d.p("enmin",j) * m.gamma[j,t])
            m.c.add(m.ESI[j,t] == d.p("domandaesi",j)/(d.p("upp",j)-d.p("low",j)+1))
    for ti,t in enumerate(T):
        for s in S:
            m.c.add(m.x[t] + m.discharge[t,s] - m.charge[t,s] - m.y[t] ==
                    d.p("d",t,g,s) - pv_size*d.p("r",t,g,s) + sum(m.ESN[k,t] for k in K) + sum(m.ESI[j,t] for j in J))
            previous = vals["stoiniz"] if ti == 0 else vals["eta"] * m.level[T[ti-1],s]
            m.c.add(m.level[t,s] == previous + vals["etain"]*m.charge[t,s] - m.discharge[t,s]/vals["etaout"])
    cost = sum(d.p("pacq",g,t) * m.x[t] for t in T)
    revenue = sum(d.p("pvend",g,t) * m.y[t] for t in T)
    m.obj = p.Objective(expr=cost-revenue)
    solve(m, time_limit)
    v = p.value
    average = lambda var,t: sum(d.p("prob",s)*v(var[t,s]) for s in S)
    hourly = [{"period": t, "hour": ti, "purchase": v(m.x[t]), "sale": v(m.y[t]),
               "storage_in": average(m.charge,t), "storage_out": average(m.discharge,t), "storage_level": average(m.level,t),
               "demand": sum(d.p("prob",s)*d.p("d",t,g,s) for s in S),
               "renewable": pv_size*sum(d.p("prob",s)*d.p("r",t,g,s) for s in S),
               "purchase_tariff": d.p("pacq",g,t), "sale_tariff": d.p("pvend",g,t)} for ti,t in enumerate(T)]
    return {"status": "optimal", "objective": v(m.obj), "cost": v(cost), "revenue": v(revenue), "hourly": hourly,
            "non_interruptible": [{"id":k, "starts":[i for i,t in enumerate(T) if (v(m.start[k,t], exception=False) or 0) > .5], "energy":[v(m.ESN[k,t]) for t in T]} for k in K],
            "interruptible": [{"id":j, "energy":[v(m.ESI[j,t]) for t in T]} for j in J],
            "storage_scenarios": [{"scenario":s, "probability": d.p("prob",s), "in":[v(m.charge[t,s]) for t in T],
                                   "out":[v(m.discharge[t,s]) for t in T], "level":[v(m.level[t,s]) for t in T]} for s in S],
            "validation": residuals(m), "day": day, "storage": storage, "pv_size": pv_size, "model_version": MODEL_VERSION}


def solve_bgp2(d: Dataset, delta=.05, direction="sell", time_limit=120.0) -> dict:
    d.validate()
    if direction not in {"buy", "sell"} or not math.isfinite(delta) or delta < 0:
        raise InputError("Direzione o preferenza delta non valida")
    I, S = d.domain("i"), d.domain("s")
    if not I or not S:
        raise InputError("Scenari e frazioni beta obbligatori")
    if any(d.p("prob",s) < 0 for s in S) or not math.isclose(sum(d.p("prob",s) for s in S), 1, abs_tol=1e-6):
        raise InputError("Le probabilità devono sommare a uno")
    tv, spread = d.scalars["tv"], d.scalars["delta"]
    if spread < 0 or any(not 0 <= d.p("beta",i) <= 1 for i in I):
        raise InputError("Delta o frazioni beta non valide")
    if any(d.p("alfa",s,i) not in (0,1) for s in S for i in I):
        raise InputError("Matrice di accettazione non binaria")
    sign = 1 if direction == "sell" else -1
    scores = {i: sum(d.p("prob",s)*sign*(d.p("p",s)-tv)*d.p("alfa",s,i) for s in S) + delta*d.p("beta",i) for i in I}
    m = p.ConcreteModel()
    m.mu = p.Var(I, domain=p.Binary)
    m.one = p.Constraint(expr=sum(m.mu.values()) == 1)
    m.obj = p.Objective(expr=sum(scores[i]*m.mu[i] for i in I), sense=p.maximize)
    solve(m, time_limit)
    chosen = next(i for i in I if p.value(m.mu[i]) > .5)
    return {"status": "optimal", "objective": p.value(m.obj), "selected": chosen, "beta": d.p("beta",chosen),
            "price": tv+sign*d.p("beta",chosen)*spread, "direction": direction, "delta": delta,
            "acceptance_probability": sum(d.p("prob",s)*d.p("alfa",s,chosen) for s in S),
            "candidates": [{"id":i, "beta":d.p("beta",i), "objective":scores[i], "price":tv+sign*d.p("beta",i)*spread} for i in I],
            "validation": residuals(m), "model_version": MODEL_VERSION,
            "source_replica": direction == "sell"}
