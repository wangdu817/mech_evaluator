from types import SimpleNamespace as NS
import h5py
import numpy as np
import pytest
from pyteck.respecth import analysis

@pytest.mark.parametrize('kind,key,unit',[('jsr','time','mol/m3'),('ignition','time','mol/m3'),('flame','grid','mol/m2/s'),('pfr','time','mol/m3')])
def test_modes_use_selected_coordinate_and_correct_units(tmp_path,monkeypatch,kind,key,unit):
    path=tmp_path/'history.h5'
    with h5py.File(path,'w') as h:
        h['temperature']=[300.,400.,500.]
        h['pressure']=[101325.]*3
        h['mass_fractions']=[[1.]]*3
    case=NS(kind=kind,config={},mechanism=NS(path='unused',phase='',species_map={}),condition=NS(residence_time=2.))
    result=NS(history_path=str(path))
    gas=NS(n_reactions=1,T=300.,P=101325.,net_production_rates=np.array([.001]),species_index=lambda name:0,reaction_equations=lambda:['A => B'])
    monkeypatch.setattr(analysis,'history_coordinates',lambda *args:(key,np.array([0.,1.,2.])))
    monkeypatch.setattr(analysis,'load_gas',lambda *args:gas)
    monkeypatch.setattr(analysis,'reaction_contributions',lambda *args:(np.array([1.]),np.array([0.]),np.array([1.]),0.))
    import pyteck.respecth.analysis_support as support
    import pyteck.respecth.native_analysis as native
    monkeypatch.setattr(support,'require_analysis_backend',lambda *args:None)
    monkeypatch.setattr(native,'guard',lambda *args:None)
    local=analysis.compute_rop(case,result,'B',1,rop_mode='point')
    integrated=analysis.compute_rop(case,result,'B',1,rop_mode='integral')
    assert local['aggregation']=='local_state'
    assert local['totals']['net']==1.
    assert integrated['totals']['net']==2.
    assert integrated['rate_unit']==unit
    assert integrated['quadrature']['passed']

def test_memory_guard_uses_global_headroom_not_process_size(monkeypatch):
    from pyteck.respecth import memory_control as memory
    monkeypatch.setattr(memory,'memory_snapshot',lambda:dict(total=128*memory.GIB,available=2*memory.GIB,commit_available=None))
    monkeypatch.setattr(memory.psutil,'Process',lambda *args:NS(memory_info=lambda:NS(rss=8*memory.GIB,private=8*memory.GIB)))
    pool=NS(_processes={1:NS(pid=1)})
    assert not memory.process_pressure_reason()
    assert not memory.pool_pressure(pool)
    assert not memory.pool_recycle_reason(pool)
    monkeypatch.setattr(memory,'memory_snapshot',lambda:dict(total=128*memory.GIB,available=memory.GIB-1,commit_available=None))
    assert 'physical available' in memory.process_pressure_reason()
    assert memory.pool_pressure(pool)
