"""Run as `python -m scripts.verify_reference`; does not require the API or DB."""
import json
from pathlib import Path

from app.solver.inc import parse_inc, export_inc, compare
from app.solver.models import solve_wdp, solve_bgp1, solve_bgp2
from app.solver.prepare import REFERENCES, EXCEL_REFERENCES, wdp_excel, bgp1_excel


def main():
    root = Path(__file__).resolve().parents[1] / "data" / "reference"
    data = {name:parse_inc((root/path).read_text(encoding="utf-8-sig")) for name,path in REFERENCES.items()}
    for name,d in data.items():
        check = compare(d,parse_inc(export_inc(d)),atol=0,rtol=0)
        assert check["equal"], (name,check)
    assert compare(data["wdp"],wdp_excel((root/EXCEL_REFERENCES["wdp"]).read_bytes()))["equal"]
    det_check = compare(data["bgp1_det"],bgp1_excel((root/EXCEL_REFERENCES["bgp1"]).read_bytes(), deterministic=True),atol=5e-5)
    assert det_check["equal"],det_check
    results = {"wdp":solve_wdp(data["wdp"]),"bgp1":solve_bgp1(data["bgp1"],day=3,storage=5),"bgp2":solve_bgp2(data["bgp2"])}
    for name,expected,tolerance in [("wdp",270.27,1e-6),("bgp1",1.7026,5e-5),("bgp2",.106722,1e-6)]:
        assert abs(results[name]["objective"]-expected) <= tolerance, (name,results[name]["objective"])
    assert abs(results["wdp"]["quantity"]-27)<1e-7
    assert abs(results["wdp"]["purchase_price"]-.15)<1e-7
    assert abs(results["wdp"]["sale_price"]-.14)<1e-7
    print(json.dumps({name:{"objective":v["objective"],"validation":v["validation"]} for name,v in results.items()},indent=2))


if __name__ == "__main__":
    main()
