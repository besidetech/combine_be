from copy import deepcopy
from pathlib import Path
import math

import numpy as np
import pytest

from app.solver.inc import Dataset, InputError, compare, export_inc, parse_inc
from app.solver.models import SolveError, solve_bgp1, solve_bgp2, solve_wdp
from app.solver.prepare import EXCEL_REFERENCES, bgp1_excel, bgp2_excel, price_scenarios, wdp_excel

ROOT=Path(__file__).resolve().parents[1]/"data"/"reference"


def test_frozen_objectives_and_energy_balance(original):
    wdp=solve_wdp(original['wdp'])
    assert wdp['objective']==pytest.approx(270.27,abs=1e-7)
    assert [wdp['quantity'],wdp['purchase_price'],wdp['sale_price'],wdp['surplus']]==pytest.approx([27,.15,.14,.27])
    assert sum(x['quantity'] for x in wdp['purchases'])==pytest.approx(sum(x['quantity'] for x in wdp['sales']))
    phase1=solve_bgp1(original['bgp1'],day=3,storage=5)
    assert phase1['objective']==pytest.approx(1.7026,abs=5e-5)
    assert phase1['validation']['max_violation']<1e-7
    assert phase1['interruptible'][0]['energy'][:16]==pytest.approx([18/16]*16)
    for index,row in enumerate(phase1['hourly']):
        scheduled=sum(x['energy'][index] for x in phase1['non_interruptible']+phase1['interruptible'])
        assert row['purchase']+row['storage_out']-row['storage_in']-row['sale']==pytest.approx(row['demand']-row['renewable']+scheduled,abs=1e-7)
    phase2=solve_bgp2(original['bgp2'])
    assert phase2['objective']==pytest.approx(.106721756,abs=1e-9)
    assert phase2['price']==pytest.approx(.22)


def test_inc_roundtrip_and_excel_fidelity(original):
    for data in original.values():
        assert compare(data,parse_inc(export_inc(data)),atol=0,rtol=0)['equal']
    assert compare(original['wdp'],wdp_excel((ROOT/EXCEL_REFERENCES['wdp']).read_bytes()))['equal']
    deterministic=bgp1_excel((ROOT/EXCEL_REFERENCES['bgp1']).read_bytes(),deterministic=True)
    assert compare(original['bgp1_det'],deterministic,atol=5e-5)['equal']
    assert deterministic.p('d','t1','g3')==pytest.approx(.1648334,abs=1e-7)


def test_invalid_unused_alternative_is_rejected():
    # input2.inc contains n1..n5 vs i1..i5, and negative acceptance entries.
    with pytest.raises(InputError):
        parse_inc((Path(__file__).parent/'fixtures'/'invalid-price.inc').read_text())
    with pytest.raises(InputError):
        parse_inc('$include "secrets.inc";')
    with pytest.raises(InputError):
        parse_inc('set x /i1*i3/; alias(x,i); parameter p(i) /i4 1/;')


def test_seed_and_probability_reproducibility(original):
    workbook=(ROOT/EXCEL_REFERENCES['bgp1']).read_bytes()
    a=bgp1_excel(workbook,seed=17)
    b=bgp1_excel(workbook,seed=17)
    c=bgp1_excel(workbook,seed=18)
    assert compare(a,b,atol=0,rtol=0)['equal']
    assert not compare(a,c)['equal']
    assert math.isclose(sum(a.parameters['prob'].values()),1)
    for name in original['bgp1'].parameters.keys()-{'d','r'}:
        assert a.parameters[name].keys()==original['bgp1'].parameters[name].keys()
        assert list(a.parameters[name].values())==pytest.approx(list(original['bgp1'].parameters[name].values()),abs=5e-5)


def test_purchase_extension_is_symmetric():
    sale=price_scenarios(mean=.22,tariff=.15,sigma=0,seed=9)
    buy=price_scenarios(mean=.08,tariff=.15,sigma=0,seed=9,direction='buy')
    rs,rb=solve_bgp2(sale),solve_bgp2(buy,direction='buy')
    assert rs['objective']==pytest.approx(rb['objective'])
    assert rs['price']-.15==pytest.approx(.15-rb['price'])
    assert rb['source_replica'] is False
    assert rs['source_replica'] is True


def test_wdp_partial_minimum_and_no_trade(original):
    data=deepcopy(original['wdp'])
    # No acceptable seller can trade with these buyer limits.
    data.parameters['pp']={k:.01 for k in data.parameters['pp']}
    assert solve_wdp(data)['quantity']==0
    data=deepcopy(original['wdp'])
    data.parameters['pqmin']['i6']=4
    result=solve_wdp(data)
    for offer in result['purchases']:
        if offer['accepted']:
            assert offer['quantity']>=data.p('pqmin',offer['id'])-1e-8
    with pytest.raises(SolveError,match='Tempo massimo'):
        solve_wdp(original['wdp'],time_limit=0)


def test_bgp_failure_and_missing_data(original):
    data=deepcopy(original['bgp1'])
    data.parameters['stoiniz']['m5']=1000
    with pytest.raises(SolveError) as error:
        solve_bgp1(data,day=3,storage=5)
    assert error.value.status=='infeasible'
    data=deepcopy(original['bgp1'])
    data.parameters['d'].pop('t1.g3.s1')
    with pytest.raises(InputError,match='Parametro mancante'):
        solve_bgp1(data,day=3,storage=5)
    data=deepcopy(original['bgp2'])
    data.parameters['prob']['s1']=.5
    with pytest.raises(InputError,match='probabilità'):
        solve_bgp2(data)
