"""Independent instances: no original workbook, include, label or instance size."""
import io
from pathlib import Path

import numpy as np
from openpyxl import Workbook
from openpyxl.workbook.defined_name import DefinedName
import pytest

from app.schemas import PrepareInput
from app.solver.inc import Dataset, InputError, compare, export_inc, parse_inc
from app.solver.models import SolveError, solve_bgp1, solve_bgp2, solve_wdp
from app.solver.native import energy_data, offer_data, prepare_native
from app.solver.prepare import bgp1_excel, bgp2_excel, generate_energy_scenarios, price_scenarios


def profiles(hours,days=1,loads=False,storage_count=0):
    return {
        "demand":[[1+g+.05*t for t in range(hours)] for g in range(days)],
        "renewable":[[0.02 for _ in range(hours)] for _ in range(days)],
        "purchase_tariffs":[[.25 for _ in range(hours)] for _ in range(days)],
        "sale_tariffs":[[.1 for _ in range(hours)] for _ in range(days)],
        "non_interruptible":[{"id":"washer","hourly_energy":.5,"duration":1,"earliest":1,"latest":hours}] if loads else [],
        "interruptible":[{"id":"vehicle","energy":.25*hours,"max_hourly_energy":1,"min_hourly_energy":0,"earliest":1,"latest":hours}] if loads else [],
        "storages":[{"id":f"battery_{i}","capacity":100,"initial":50,"retention":1,"input_efficiency":1,"output_efficiency":1,"minimum_fraction":0,"maximum_fraction":1,"charge_fraction":1,"discharge_fraction":1} for i in range(storage_count)],
    }


@pytest.mark.parametrize("hours,days,count",[(1,1,1),(3,2,3),(7,1,5),(25,2,2)])
def test_new_dimensions_and_weighted_scenarios_without_devices(hours,days,count):
    request=PrepareInput(aggregation_id='test',model='bgp1',energy=profiles(hours,days),
                         scenarios={'count':count,'probabilities':(np.arange(1,count+1)/sum(range(1,count+1))).tolist(),
                                    'demand_sigma':0,'renewable_sigma':0})
    d,_=prepare_native(request)
    result=solve_bgp1(d,pv_size=2)
    assert len(result['hourly'])==hours
    assert len(result['storage_scenarios'])==count
    assert result['day']==1 and result['storage']==0
    expected=sum(1+.05*t-2*.02 for t in range(hours))*.25
    assert result['objective']==pytest.approx(expected)
    assert result['validation']['max_violation']<1e-7
    assert result['non_interruptible']==result['interruptible']==[]
    assert compare(d,parse_inc(export_inc(d)))['equal']


@pytest.mark.parametrize('storage_count',[1,3])
def test_new_loads_and_heterogeneous_scenarios(storage_count):
    request=PrepareInput(aggregation_id='test',model='bgp1',energy=profiles(6,2,True,storage_count),
                         scenarios={'count':7,'probabilities':[.1,.1,.1,.1,.2,.2,.2]},seed=99)
    d,_=prepare_native(request)
    result=solve_bgp1(d,day=2,storage=storage_count,pv_size=1)
    assert result['storage']==storage_count
    assert [row['id'] for row in result['non_interruptible']]==['washer']
    assert result['interruptible'][0]['id']=='vehicle'
    assert result['interruptible'][0]['energy']==pytest.approx([.25]*6)
    assert result['validation']['max_violation']<1e-7
    for scenario in result['storage_scenarios']:
        for ti,hour in enumerate(result['hourly']):
            loads=sum(row['energy'][ti] for row in result['non_interruptible']+result['interruptible'])
            net=d.p('d',f't{ti+1}','g2',scenario['scenario'])-d.p('r',f't{ti+1}','g2',scenario['scenario'])+loads
            assert hour['purchase']+scenario['out'][ti]-scenario['in'][ti]-hour['sale']==pytest.approx(net,abs=1e-6)


def test_scenario_regeneration_accepts_direct_domains_and_custom_probabilities():
    request=PrepareInput(aggregation_id='test',model='bgp1',energy=profiles(4),deterministic=True)
    base,_=prepare_native(request)
    # No alias requirement: dimension names can name sets directly.
    direct=Dataset(sets={alias:base.domain(alias) for alias in ['t','g','k','j','m']},
                   dimensions=base.dimensions,parameters=base.parameters)
    a=generate_energy_scenarios(direct,count=3,seed=77,probabilities=[.1,.2,.7])
    b=generate_energy_scenarios(direct,count=3,seed=77,probabilities=[.1,.2,.7])
    assert compare(a,b)['equal']
    assert len(a.domain('s'))==3
    a.sets['s']=a.sets.pop('scenari');a.aliases={}
    regenerated=generate_energy_scenarios(a,count=2,seed=78,probabilities=[.3,.7],demand_sigma=0,renewable_sigma=0)
    assert regenerated.parameters['prob']=={'s1':.3,'s2':.7}
    for t in direct.domain('t'):
        expected=sum(a.p('prob',s)*a.p('d',t,'g1',s) for s in a.domain('s'))
        assert regenerated.p('d',t,'g1','s1')==pytest.approx(expected)
        assert regenerated.p('d',t,'g1','s2')==pytest.approx(expected)


@pytest.mark.parametrize('seed',range(5))
def test_random_markets_match_independent_prefix_enumeration(seed):
    rng=np.random.default_rng(seed)
    offers=[]
    for side,count in [('buy',int(rng.integers(1,6))),('sell',int(rng.integers(1,6)))]:
        for i in range(count):
            offers.append({'id':f'{side}-{i}','prosumer':f'user-{i}','direction':side,
                'minimum':float(rng.integers(0,2)), 'maximum':float(rng.integers(2,7)), 'price':float(rng.uniform(.05,.4))})
    d,_=offer_data(offers)
    result=solve_wdp(d,alfa=.2)
    buys=sorted((o for o in offers if o['direction']=='buy'),key=lambda o:-o['price'])
    sales=sorted((o for o in offers if o['direction']=='sell'),key=lambda o:o['price'])
    expected=0
    for i,buy in enumerate(buys):
        for j,sale in enumerate(sales):
            if buy['price']<sale['price']:continue
            lower=max(sum(o['maximum'] for o in buys[:i])+buy['minimum'],sum(o['maximum'] for o in sales[:j])+sale['minimum'])
            upper=min(sum(o['maximum'] for o in buys[:i+1]),sum(o['maximum'] for o in sales[:j+1]))
            if lower<=upper:expected=max(expected,(buy['price']-sale['price']+.2)*upper)
    assert result['objective']==pytest.approx(expected,abs=1e-7)


@pytest.mark.parametrize('direction',['buy','sell'])
def test_arbitrary_beta_count_and_nonuniform_price_probabilities(direction):
    probabilities=[.1,.15,.05,.3,.4]
    d=price_scenarios(mean=.2,sigma=.07,tariff=.25 if direction=='buy' else .1,
                     betas=[0,.1,.3,.6,1],scenarios=5,seed=123,direction=direction,probabilities=probabilities)
    result=solve_bgp2(d,direction=direction,delta=.037)
    sign=1 if direction=='sell' else -1
    expected=[]
    for i in d.domain('i'):
        price=d.scalars['tv']+sign*d.p('beta',i)*d.scalars['delta']
        value=sum(w*sign*(d.p('p',s)-d.scalars['tv'])*(sign*(d.p('p',s)-price)>=0) for s,w in zip(d.domain('s'),probabilities))+.037*d.p('beta',i)
        expected.append(value)
    assert result['objective']==pytest.approx(max(expected))


def workbook_bytes(price=False):
    w=Workbook();sheet=w.active;sheet.title='Custom'
    names={'PV_atteso':.2,'sigma':.04,'Tariffa_vendita':.1,'N_beta':3,'scenari':7} if price else {
        'ore':5,'giornitipo':2,'carichi':0,'carint':0,'numSto':0,'scenari':7,'numgiorni1':180,'numgiorni2':185}
    for row,(name,value) in enumerate(names.items(),1):
        sheet.cell(row,1,value);w.defined_names.add(DefinedName(name,attr_text=f"Custom!$A${row}"))
    if price:
        for row,value in enumerate([.1,.5,1],1):sheet.cell(row,3,value)
        w.defined_names.add(DefinedName('Beta',attr_text='Custom!$C$1:$C$3'))
    else:
        for offset,name,value in [(20,'domandaElettrica',1),(24,'rinnovabile',0),(28,'Pacq',.3),(32,'Pven',.1)]:
            for g in range(2):
                for t in range(5):sheet.cell(offset+g,t+1,value)
            w.defined_names.add(DefinedName(name,attr_text=f'Custom!$A${offset}:$E${offset+1}'))
    stream=io.BytesIO();w.save(stream);return stream.getvalue()


def test_new_excel_shapes_and_scenario_counts():
    energy=bgp1_excel(workbook_bytes(),scenario_count=3)
    assert len(energy.domain('t'))==5 and len(energy.domain('g'))==2 and len(energy.domain('s'))==3
    assert energy.domain('k')==energy.domain('j')==energy.domain('m')==[]
    deterministic=bgp1_excel(workbook_bytes(),deterministic=True)
    assert solve_bgp1(deterministic,pv_size=0)['objective']==pytest.approx(1.5)
    prices=bgp2_excel(workbook_bytes(price=True))
    assert len(prices.domain('s'))==7
    assert len(bgp2_excel(workbook_bytes(price=True),scenario_count=4).domain('s'))==4


def test_shared_labels_in_tables_are_valid():
    d=parse_inc('set i /a,b/; set k /a,b/; Table gamma(i,k)\n a b\n a 1 0\n b 0 1;')
    assert d.p('gamma','a','b')==0
    assert compare(d,parse_inc(export_inc(d)))['equal']


def test_unsupported_or_invalid_instances_fail_explicitly():
    with pytest.raises(ValueError,match='probabilità'):
        PrepareInput(aggregation_id='test',model='bgp1',energy=profiles(3),scenarios={'count':2,'probabilities':[.2,.2]})
    bad=profiles(3);bad['sale_tariffs']=[[.1]]
    with pytest.raises(InputError,match='stessi'):
        energy_data(bad,deterministic=True)
    d=energy_data(profiles(3),deterministic=True)
    with pytest.raises(InputError,match='fuori intervallo'):
        solve_bgp1(d,day=2)
    uncertain=generate_energy_scenarios(d,count=3,seed=1)
    with pytest.raises(SolveError) as error:
        solve_bgp1(uncertain)
    assert error.value.status=='infeasible'
