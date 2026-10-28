import itertools
from .inc import Dataset, InputError


def validate_model_input(data: Dataset,model: str):
    """Fail before queueing when an effective model input is incomplete."""
    if model=='wdp':
        required={name:[dim] for dim,names in [('i',['pp','pqmin','pqmax']),('j',['sp','sqmin','sqmax'])] for name in names}
        required.update(gamma=['i','k'],delta=['j','k'])
    elif model=='bgp2':
        required={'beta':['i'],'p':['s'],'prob':['s'],'alfa':['s','i']}
        if not {'tv','delta'}<=data.scalars.keys():
            raise InputError('Scalari TV e Delta obbligatori')
    else:
        required={name:[dim] for dim,names in [('k',['dd','n','lo','up']),('j',['enmin','enmax','low','upp','domandaesi']),
            ('m',['stoiniz','storagecapacity','eta','etain','etaout','filb','fiub','csiin','csiout'])] for name in names}
        required.update(pacq=['g','t'],pvend=['g','t'])
        if data.has_domain('s'):
            required.update(d=['t','g','s'],r=['t','g','s'],prob=['s'])
        else:
            required.update(d=['t','g'],r=['t','g'])
    for name,dims in required.items():
        if data.dimensions.get(name)!=dims:
            raise InputError(f'Parametro o dimensioni mancanti: {name}({",".join(dims)})')
        for indices in itertools.product(*(data.domain(dim) for dim in dims)):
            data.p(name,*indices)
