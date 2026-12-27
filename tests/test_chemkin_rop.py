import numpy as np
import pytest

from pyteck.respecth.backends.rop import contributions, reaction_mapping


def test_gross_reversible_flux_and_si_source_balance():
    # Near equilibrium both directional fluxes must remain visible.
    f,d,n,error=contributions([1,0],[0,1],[3,1],[2,0],0)
    np.testing.assert_array_equal(f,[2e6,1e6])
    np.testing.assert_array_equal(d,[3e6,0])
    np.testing.assert_array_equal(n,[-1e6,1e6])
    assert error==0 and sum(f+d)==6e6


def test_native_source_mismatch_rejected():
    with pytest.raises(ValueError,match='species source'):
        contributions([1],[0],[1],[0],2)


@pytest.mark.parametrize('forward', [[-1], [float('nan')], [float('inf')], [1,2]])
def test_bad_native_rates_rejected(forward):
    with pytest.raises(ValueError):
        contributions([1],[0],forward,[0],-1)


def test_reaction_bijection_handles_reordering_but_not_reversal():
    assert reaction_mapping(['A = B','B => C'],['B=>C','A <=> B'])==[1,0]
    with pytest.raises(ValueError):
        reaction_mapping(['B = A'],['A <=> B'])
    assert reaction_mapping(['H+2O2=HO2+O2'],['H+O2+O2<=>HO2+O2'])==[0]


def test_duplicate_reaction_cannot_be_silently_mapped():
    with pytest.raises(ValueError,match='Duplicate'):
        reaction_mapping(['A=B','A=B'],['A<=>B','A<=>B'])


def test_duplicate_reaction_unique_parameters_prove_order():
    assert reaction_mapping(['A=B','A=B'],['A=B','A=B'],[(10.,0.,5.),(20.,1.,6.)],[(20.,1.,6.),(10.,0.,5.)])==[1,0]
    with pytest.raises(ValueError,match='ambiguous'):
        reaction_mapping(['A=B','A=B'],['A=B','A=B'],[(10.,0.,5.),(10.,0.,5.)],[(10.,0.,5.),(10.,0.,5.)])


@pytest.mark.chemkin_integration
@pytest.mark.parametrize('full_mechanism',[False,True])
def test_real_native_rates_match_reference_at_fixed_state(tmp_path,full_mechanism):
    import os
    import json
    from pathlib import Path
    import cantera as ct
    import h5py
    from pyteck.respecth.gas_io import load_gas
    from pyteck.respecth.cases import prepare_mechanism
    from pyteck.respecth.backends.mechanism import prepare_chemkin_mechanism
    from pyteck.respecth.backends.rop import compute_rop
    from pyteck.respecth.models import Condition, SimulationCase, CaseResult
    if os.environ.get('PYTECK_CHEMKIN_INTEGRATION') != '1':
        pytest.skip('Explicit licensed native test opt-in required')
    reference=load_gas(Path(__file__).resolve().parents[1]/'examples/respecth/mechanisms/h2o2.yaml')
    gas=ct.Solution(thermo='ideal-gas',kinetics='gas',species=reference.species(),reactions=reference.reactions() if full_mechanism else [reference.reaction(2)])
    source=tmp_path/'single.yaml';source.write_text(gas.write_yaml(),encoding='utf-8')
    prepared=prepare_mechanism({'id':'single','path':str(source),'prepared_dir':str(tmp_path/'prepared')})
    prepared=prepare_chemkin_mechanism(prepared,{},tmp_path/'prepared')
    gas.TPX=1200,101325,'H2:1,O:0.1,H:0.01,OH:0.02,N2:3'
    case=SimulationCase('state-rop','e','g',[0],'profile',
        Condition('time',0.,gas.T,gas.P,dict(zip(gas.species_names,gas.X))),prepared,{'backend':'chemkin'},[])
    path=tmp_path/'history.h5'
    temperatures=[800.,1200.,1600.];pressures=[101325.,202650.,1013250.]
    massfractions=[];expected=[]
    index=gas.species_index('OH')
    for temperature,pressure in zip(temperatures,pressures):
        gas.TPX=temperature,pressure,'H2:1,O:0.1,H:0.01,OH:0.02,N2:3'
        massfractions.append(gas.Y.copy())
        expected.append((gas.product_stoich_coeffs[index]*gas.forward_rates_of_progress+gas.reactant_stoich_coeffs[index]*gas.reverse_rates_of_progress)*1000)
    with h5py.File(path,'w') as history:
        history.attrs.update(case_id=case.id,complete=True,species_names=json.dumps(gas.species_names))
        history['time']=[0.,1.,2.];history['temperature']=temperatures;history['pressure']=pressures;history['mass_fractions']=massfractions
    result=CaseResult(case.id,'success',history_path=str(path),validation={'passed':True})
    for row in range(3):
        data=compute_rop(case,result,'OH',row)
        assert data['rates_backend']=='chemkin'
        assert data['native_rate_input_basis']=='mole_fraction_v252'
        reaction_index=2 if full_mechanism else 0
        native_row=next(r for r in data['rows'] if r['reaction_index']==reaction_index)
        assert native_row['formation']==pytest.approx(expected[row][reaction_index],rel=1e-4)

