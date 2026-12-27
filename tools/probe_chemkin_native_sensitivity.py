"""Manual isolated native ASEN/AROP output probe, retaining evidence in ASCII cwd."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

CHILD = r'''
from pathlib import Path
from pyteck.respecth.backends.compatibility import load_gas_core
ck=load_gas_core()
from ansys.chemkin.core.batchreactors.batchreactor import GivenVolumeBatchReactorEnergyConservation
c=ck.Chemistry(chem='chem.inp',therm='therm.dat',label='probe')
assert c.preprocess()==0
m=ck.Mixture(c)
m.temperature=1200.
m.pressure=1013250.
m.x=[('H2',2.),('O2',1.),('N2',3.76)]
m.volume=1.
r=GivenVolumeBatchReactorEnergyConservation(m,label='sen_probe')
r.time=.0001
r.timestep_for_saving_solution=.00001
r.set_solver_max_timestep_size(.00001)
from ansys.chemkin.core.reactormodel import Keyword
Keyword.no_fullkeyword=False
r.setkeyword('ASEN','TEMP')
r.setkeyword('ATLS',1e-10)
r.setkeyword('RTLS',1e-6)
r.setkeyword('EPST',0.)
Keyword.no_fullkeyword=True
r.set_rop_analysis(True,0.)
r.xml_output=True
r.suppress_output=False
print('RUN STATUS',r.run(),flush=True)
print('FILES',[p.name for p in Path.cwd().iterdir()],flush=True)
ck.done()
'''

def main():
    import cantera as ct
    from cantera.yaml2ck import convert
    root=Path(__file__).resolve().parents[1]
    work=Path(tempfile.mkdtemp(prefix='pyteck-sen-probe-'))
    source=Path(ct.__file__).parent/'data/h2o2.yaml'
    convert(ct.Solution(yaml=source.read_text(encoding='utf-8'),name='ohmech'),
            mechanism_path=work/'chem.inp',thermo_path=work/'therm.dat',overwrite=True)
    env=os.environ.copy()
    env['PYTHONPATH']=str(root/'src')
    env['PYTHONUTF8']='1'
    (work/'probe.py').write_text(CHILD,encoding='utf-8')
    with (work/'stdout.log').open('wb') as out,(work/'stderr.log').open('wb') as err:
        p=subprocess.run([sys.executable,str(work/'probe.py')],cwd=work,env=env,
                         stdout=out,stderr=err,timeout=90,
                         creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    print(json.dumps({'directory':str(work),'returncode':p.returncode,
                      'files':[x.name for x in work.iterdir()]}))
    print((work/'stdout.log').read_text(encoding='utf-8',errors='replace')[-7000:])
    print((work/'stderr.log').read_text(encoding='utf-8',errors='replace')[-3500:])

if __name__=='__main__': main()
