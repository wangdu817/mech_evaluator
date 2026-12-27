import hashlib
import multiprocessing
import time
import zipfile
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from types import SimpleNamespace as NS
import pytest
from PIL import Image
from pyteck.respecth.models import file_hash
from pyteck.respecth.memory_control import pressure_reason,monitored_result,GIB
from pyteck.respecth.solvers import Cancelled
from pyteck.respecth.ui_artifacts import preview_image,deferred_archive
from pyteck.respecth.coverage import dataset_options

def test_streaming_hash_matches_sha_and_never_read_bytes(tmp_path,monkeypatch):
    data=b'actual-history-block'*70000
    path=tmp_path/'history.h5'; path.write_bytes(data)
    def forbidden(*args): raise AssertionError('whole-file read is forbidden')
    monkeypatch.setattr(Path,'read_bytes',forbidden)
    assert file_hash(path)==hashlib.sha256(data).hexdigest()

def test_guard_reserves_physical_and_commit_headroom():
    assert pressure_reason({'total':32*GIB,'available':GIB-1,'commit_available':20*GIB})
    assert 'commit' in pressure_reason({'total':32*GIB,'available':10*GIB,'commit_available':GIB-1})
    assert not pressure_reason({'total':32*GIB,'available':10*GIB,'commit_available':10*GIB})
    assert not pressure_reason({'total':128*GIB,'available':GIB,'commit_available':GIB})


def test_large_worker_recycles_without_cancelling_healthy_system(monkeypatch):
    import pyteck.respecth.memory_control as memory
    pool=NS(_processes={1:NS(pid=123)})
    monkeypatch.setattr(memory,'memory_snapshot',lambda:{'total':32*GIB,'available':12*GIB,'commit_available':40*GIB})
    monkeypatch.setattr(memory.psutil,'Process',lambda pid:NS(memory_info=lambda:NS(rss=GIB,private=3*GIB)))
    assert memory.pool_pressure(pool)==''
    assert memory.pool_recycle_reason(pool)==''
    assert 'private 3.00 GiB' in memory.pool_recycle_reason(pool,soft_limit=2*GIB)
    assert memory.pool_pressure(pool,worker_limit=2*GIB)
    monkeypatch.setattr(memory,'memory_snapshot',lambda:{'total':32*GIB,'available':GIB-1,'commit_available':40*GIB})
    assert 'physical available 1.00 GiB' in memory.pool_pressure(pool)


@pytest.mark.parametrize('soft_recycle', [True, False])
def test_soft_threshold_drains_pool_and_completes_remaining_cases(tmp_path,monkeypatch,soft_recycle):
    """Exercise scheduler rollover beyond the former 27-case failure point."""
    from tests.test_t05b_controlled import InlineSlot, staged_success
    from functools import partial
    from dataclasses import replace
    from pyteck.respecth import runner,process_entry,memory_control,reporting
    from pyteck.respecth.models import RunConfig,CaseResult,SimulationCase,Mechanism
    from pyteck.respecth.reader import load_experiment
    import json
    root=Path(__file__).resolve().parents[1]
    experiment=load_experiment(root/'examples/respecth/synthetic-pfr.xml')
    mechanism=Mechanism('test',str(root/'examples/respecth/mechanisms/h2o2.yaml'),'ohmech','test-hash',{},['H2','O2','AR'],True)
    config=RunConfig([experiment.path],[],str(tmp_path),workers=4)
    group=experiment.groups[0];series=experiment.observations[0]
    sample=SimulationCase('sample',experiment.id,group.id,[0],'pfr',group.conditions[0],mechanism,{},
        [{'key':series.id,'group_id':group.id,'quantity':series.quantity,'species':series.species,'units':series.units,'point_indices':[0]}])
    cases=[replace(sample,id=f'case-{i}') for i in range(40)]
    created=[];submitted=[]
    import threading
    release_slow_case = threading.Event()
    def pool_factory():
        pool = InlineSlot()
        created.append(pool)
        return pool
    def execute(data,output,cancel):
        submitted.append(data['id'])
        if len(submitted) == len(cases):
            release_slow_case.set()
        if data['id'] == 'case-0' and not soft_recycle:
            # A slow case must not block submission beyond workers * 8 cases.
            assert release_slow_case.wait(20), 'Other workers stopped receiving cases'
        time.sleep(.001)
        return staged_success(data, output, {t['key']:0. for t in data['targets']})
    monkeypatch.setattr(runner, 'TaskExecutor', partial(runner.TaskExecutor, worker_factory=pool_factory))
    monkeypatch.setattr(runner,'prepare_run',lambda config:([experiment],cases,[]))
    monkeypatch.setattr(process_entry,'execute_case',execute)
    monkeypatch.setattr(memory_control,'pool_pressure',lambda pool:'')
    monkeypatch.setattr(memory_control,'pool_recycle_reason',lambda pool:'Worker recycle: simulated private 2.1 GiB' if soft_recycle else '')
    monkeypatch.setattr(reporting,'render_figures',lambda *args:[])
    monkeypatch.setattr(reporting,'export_results',lambda *args:None)
    monkeypatch.setattr(reporting,'export_run_summary',lambda *args:None)
    manifest=runner._run(config,tmp_path,None,None)
    assert manifest['status']=='completed' and len(manifest['results'])==40
    assert all(r['status']=='success' for r in manifest['results'])
    assert len(submitted)==len(set(submitted))==40
    assert len(created)>1
    if soft_recycle:
        assert manifest['execution']['worker_recycles']
    else:
        assert manifest['execution']['individual_worker_recycles'] > 0
    assert 'memory_stop_reason' not in manifest['execution']
    assert not (tmp_path/'CANCEL').exists()
    # Completed entries are not submitted again on resume.
    resumed=runner._run(config,tmp_path,None,None)
    assert len(resumed['cache_hits'])==40 and not resumed['submitted_cases']
    assert len(submitted)==40

def test_supervisor_stops_only_owned_native_worker(monkeypatch):
    import pyteck.respecth.memory_control as memory
    with ProcessPoolExecutor(max_workers=1,mp_context=multiprocessing.get_context('spawn')) as pool:
        future=pool.submit(time.sleep,60)
        processes=list(pool._processes.values())
        monkeypatch.setattr(memory,'pool_pressure',lambda pool:'Memory guard: test pressure')
        with pytest.raises(Cancelled,match='Memory guard'): monitored_result(pool,future)
        assert processes and all(not process.is_alive() for process in processes)


def test_live_ui_explains_soft_recycling_without_cancellation(tmp_path):
    import json
    from streamlit.testing.v1 import AppTest
    (tmp_path/'progress.json').write_text(json.dumps({'xml_count':1,'mechanisms':['actual'],
        'completed_cases':27,'total_cases':40,'status_counts':{'success':27},'active':[],
        'pending_cases':13,'worker_recycle_count':1,'worker_recycle_pending':'Worker recycle: private 2.1 GiB',
        'cache_hits':0,'submitted_cases':27}),encoding='utf-8')
    code=f'''import streamlit as st
from unittest.mock import patch
from pyteck.respecth import app as ui
st.session_state['output']={str(tmp_path)!r}
with patch.object(ui, 'run_owner', return_value={{'active':True}}):
    ui._progress_panel()
'''
    app=AppTest.from_string(code,default_timeout=60).run()
    assert not app.exception
    assert any('回收计算进程' in value.value for value in app.info)
    assert not app.error

def test_preview_is_small_export_unchanged_and_archive_lazy(tmp_path):
    image=tmp_path/'figure.png'; Image.new('RGB',(3600,2400),'white').save(image)
    before=file_hash(image)
    preview=preview_image(image)
    with Image.open(preview) as displayed: assert max(displayed.size)<=1400
    assert file_hash(image)==before
    download=deferred_archive(tmp_path,[image])
    assert not (tmp_path/'download.zip').exists()
    assert download() and (tmp_path/'download.zip').exists()
    with zipfile.ZipFile(tmp_path/'download.zip') as archive: assert archive.namelist()==['figure.png']
    with pytest.raises(ValueError,match='64 MiB'): deferred_archive(tmp_path,[image],limit=1)()

def test_xml_classification_preserves_zero_instruments_and_mechanisms():
    experiment=NS(id='e',path='source.xml',observations=[NS(id='s',point_indices=[0,1]),NS(id='instrument2',point_indices=[0])])
    def case(identity,mechanism):
        return NS(id=identity,experiment_id='e',mechanism=NS(id=mechanism),role='scoring',
            targets=[{'key':'s','quantity':'composition','point_indices':[0,1]},
                     {'key':'instrument2','quantity':'composition','point_indices':[0]}])
    first=case('c','clear'); second=case('d','other')
    result=NS(case_id='c',status='success',predictions={'s':0.,'instrument2':1.},validation={'passed':True})
    options,rows=dataset_options([experiment],[first,second],[result])
    assert options['e']['category']=='部分完成'
    assert rows[0]['原始测量预测']==3 and rows[0]['分类']=='全部完成'
    assert rows[1]['分类']=='未运行'
    assert dataset_options([experiment],[first,second],[result],['clear'])[0]['e']['category']=='全部完成'
    result.predictions.pop('instrument2')
    assert dataset_options([experiment],[first],[result])[1][0]['原始测量预测']==2
    result.status='solver_failed'
    assert dataset_options([experiment],[first],[result])[0]['e']['category']=='计算失败或不可用'
