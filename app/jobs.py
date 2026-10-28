"""Pure job execution. Worker owns transactions; solvers never write offers."""
import time

from .solver.inc import Dataset, export_inc
from .solver.models import solve_wdp, solve_bgp1, solve_bgp2
from .solver.prepare import deterministic_scenario, price_scenarios


def execute(model: str, snapshot: dict) -> tuple[dict,dict]:
    d = Dataset.from_dict(snapshot["dataset"])
    params = snapshot["params"]
    artifacts = {"effective.inc":export_inc(d)}
    seconds = params["time_limit"]
    if model == "wdp":
        result = solve_wdp(d,params["alfa"],seconds)
        mapping = snapshot.get("offer_mapping",{})
        for offer in result["purchases"]+result["sales"]:
            offer.update(mapping.get(offer["id"],{}))
        return result,artifacts
    if model == "bgp2":
        return solve_bgp2(d,params["delta"],params["direction"],seconds),artifacts
    started = time.monotonic()
    d = deterministic_scenario(d)
    artifacts["effective.inc"] = export_inc(d)
    quantities = snapshot.get("source_quantities") if model == "bgp" else None
    if quantities is None:
        quantities = solve_bgp1(d,params["day"],params["storage"],params["pv_size"],seconds)
    if model == "bgp1":
        return quantities,artifacts
    proposals = []
    for item in quantities["hourly"]:
        for direction,quantity,tariff in [("buy",item["purchase"],item["purchase_tariff"]),("sell",item["sale"],item["sale_tariff"])]:
            if quantity < 1e-7:
                continue
            cfg = params["pricing"]
            seed = (params["seed"] + item["hour"]*2 + (direction=="sell")) % 2**32
            prices = price_scenarios(cfg["mean"],cfg["sigma"],tariff,cfg["betas"],cfg["scenarios"],seed,direction)
            pricing = solve_bgp2(prices,params["delta"],direction,seconds-(time.monotonic()-started))
            artifacts[f"prices-{item['hour']:02d}-{direction}.inc"] = export_inc(prices)
            proposals.append({"hour":item["hour"],"direction":direction,"quantity":quantity,"price":pricing["price"],"pricing":pricing,"seed":seed})
    return {"quantities":quantities,"proposals":proposals,"objective":quantities["objective"],"status":"optimal"},artifacts
