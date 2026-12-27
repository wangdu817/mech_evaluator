import {useEffect,useState,type FormEvent} from 'react';
import {api,shortId,wasFault,type Fault,type Project,type Resource} from '../bridge/client';
import {Modal} from '../review/Plot';
import type {ArchivePreview,ProjectView,SaveScope,SimulationChoice} from './model';

export function StartPage({projects,current,online,onNew,onOpen,onWorkspace,onResult}:{
  projects:Project[];current?:Project|null;online:boolean;onNew:()=>void;
  onOpen:(id:string)=>void;onWorkspace:()=>void;onResult:()=>void;
}){
  const [id,setId]=useState('');
  return <section className="start-page">
    <h1>ReSpecTh Workbench</h1>
    <p>选择项目，或直接审阅独立结果。</p>
    <div className="start-actions">
      <button className="primary" disabled={!online} onClick={onNew}>新建空白项目…</button>
      <button onClick={onWorkspace}>选择工作区…</button>
      <button disabled={!online} onClick={onResult}>打开独立结果包…</button>
    </div>
    <section aria-label="最近项目"><h2>最近项目</h2>
      {projects.map(project=><button key={project.project_id} className="recent-project" onClick={()=>onOpen(project.project_id)}>
        <strong>{project.name}</strong><small>{project.logical_revision} · {shortId(project.project_id)}</small>
      </button>)}
      {!projects.length&&<p className="muted">此工作区暂无最近项目。</p>}
    </section>
    <form className="button-line" onSubmit={event=>{event.preventDefault();if(id.trim())onOpen(id.trim());}}>
      <label>打开已有项目 ID <input value={id} onChange={event=>setId(event.target.value)} placeholder={current?.project_id}/></label>
      <button disabled={!online||!id.trim()}>打开项目</button>
    </form>
  </section>;
}

export function SimulationList({project,items,selected,onSelect,onNew,onCopy,disabled}:{
  project:Project|null;items:SimulationChoice[];selected:string;onSelect:(id:string)=>void;
  onNew:()=>void;onCopy:()=>void;disabled:boolean;
}){
  return <section className="simulations">
    <div className="rail-project"><strong>{project?.name??'未打开项目'}</strong><small>{project?.logical_revision??''}</small></div>
    <div className="rail-heading"><strong>模拟</strong>
      <button className="flat" disabled={disabled||!project} onClick={onNew}>新增…</button>
      <button className="flat" disabled={disabled||!selected} onClick={onCopy}>复制…</button>
    </div>
    {items.map(item=><button key={item.simulation_id} className="rail-link sim-entry" aria-pressed={item.simulation_id===selected}
      onClick={()=>onSelect(item.simulation_id)}>{item.name}<small>{item.live?'已登记':'定义'}</small></button>)}
    {!items.length&&<p className="rail-placeholder muted">添加模拟以配置工况与机理</p>}
  </section>;
}

export function NameDialog({title,action,initial='',close,submit}:{
  title:string;action:string;initial?:string;close:()=>void;submit:(name:string)=>void;
}){
  const [name,setName]=useState(initial);
  function confirm(event?:FormEvent){
    event?.preventDefault();
    if(name.trim())submit(name.trim());
  }
  return <Modal title={title} onClose={close}
    footer={<button className="primary" disabled={!name.trim()} onClick={()=>confirm()}>{action}</button>}>
    <form className="simple-dialog project-form" onSubmit={confirm}>
      <label>名称 <input aria-label="名称" value={name} maxLength={100} onChange={event=>setName(event.target.value)}/></label>
    </form>
  </Modal>;
}

export function Inputs({session,name,disabled,onFault,onApply}:{
  session:string;name:string;disabled:boolean;onFault:(fault:Fault)=>void;
  onApply:(datasets:Resource[],mechanisms:Resource[])=>void;
}){
  const [datasets,setDatasets]=useState<Resource[]>([]);
  const [mechanisms,setMechanisms]=useState<Resource[]>([]);
  const [picking,setPicking]=useState(false);
  async function choose(kind:'dataset'|'mechanism'){
    if(picking)return;
    setPicking(true);
    try{
      const item=await api.choose(kind,session);
      if(item)(kind==='dataset'?setDatasets:setMechanisms)(old=>[...old,item]);
    }catch(error){onFault(wasFault(error));}
    finally{setPicking(false);}
  }
  return <section className="plan-view configuration">
    <h2>配置模拟 · {name}</h2>
    <p>从当前工作区选择 ReSpecTh XML 和 Cantera YAML 文件。</p>
    <div className="config-columns">
      <div><h3>实验数据</h3><button disabled={disabled||picking||datasets.length>=24} onClick={()=>void choose('dataset')}>添加 XML…</button>
        <InputList items={datasets} remove={handle=>setDatasets(old=>old.filter(item=>item.handle!==handle))}/></div>
      <div><h3>Cantera 机理</h3><button disabled={disabled||picking||mechanisms.length>=24} onClick={()=>void choose('mechanism')}>添加机理…</button>
        <InputList items={mechanisms} remove={handle=>setMechanisms(old=>old.filter(item=>item.handle!==handle))}/></div>
    </div>
    <button className="primary" disabled={disabled||picking||!datasets.length||!mechanisms.length}
      onClick={()=>onApply(datasets,mechanisms)}>登记输入并加载工况</button>
  </section>;
}

function InputList({items,remove}:{items:Resource[];remove:(handle:string)=>void}){
  return <ul className="input-list">{items.map(item=><li key={item.handle}>
    <span>{item.display_name}</span><button className="flat" onClick={()=>remove(item.handle)} aria-label={'移除 '+item.display_name}>×</button>
  </li>)}</ul>;
}

export type ArchiveKind='copy_project'|'project_archive'|'simulation_archive';
export function ArchiveDialog({kind,project,simulation,session,close,submit}:{
  kind:ArchiveKind;project:ProjectView;simulation?:SimulationChoice;
  session:string;close:()=>void;submit:(name:string,scope:SaveScope)=>void;
}){
  const archive=kind!=='copy_project',single=kind==='simulation_archive';
  const suffix=single?'.ptsim.zip':'.ptproj.zip';
  const [name,setName]=useState((single?simulation?.name??'Simulation':project.name)+(archive?suffix:' 副本'));
  const [mode,setMode]=useState<SaveScope['mode']>('inputs_and_simulations_only');
  const [selected,setSelected]=useState<string[]>([]);
  const [available,setAvailable]=useState<string[]>([]);
  const [preview,setPreview]=useState<ArchivePreview|null>(null);
  const [fault,setFault]=useState<Fault|null>(null);
  const selection=JSON.stringify(selected);
  useEffect(()=>{
    if(single)return;
    let live=true;
    void api.previewArchive(session,project,{mode:'all',selected:[]}).then(result=>{
      if(live)setAvailable(result.attachments.filter(item=>item.startsWith('runs/')));
    }).catch(error=>{if(live)setFault(wasFault(error));});
    return ()=>{live=false;};
  },[session,project.project_id,project.logical_revision,single]);
  useEffect(()=>{
    if(single)return;
    let live=true;
    setPreview(null);setFault(null);
    void api.previewArchive(session,project,{mode,selected:JSON.parse(selection)}).then(result=>{
      if(!live)return;
      if(result.project_id!==project.project_id||result.revision!==project.logical_revision)
        throw {code:'RevisionConflict',reason:'保存范围引用的项目修订已更新'};
      setPreview(result);
    }).catch(error=>{if(live)setFault(wasFault(error));});
    return ()=>{live=false;};
  },[session,project.project_id,project.logical_revision,mode,selection,single]);
  return <Modal title={single?'另存模拟归档':archive?'导出项目归档':'项目另存为'} onClose={close}
    footer={<button className="primary" disabled={!name.trim()||(!single&&!preview)||!!fault}
      onClick={()=>submit(name.trim(),{mode,selected})}>{archive?'导出':'另存'}</button>}>
    <div className="simple-dialog project-form">
      <p>{project.name} · {project.logical_revision}{single&&' · '+simulation?.name}</p>
      <label>{archive?'文件名':'新项目名称'} <input aria-label={archive?'文件名':'新项目名称'} value={name} maxLength={120}
        onChange={event=>setName(event.target.value)}/></label>
      {archive&&<small>归档位置为工作区 exchange 目录，文件后缀 {suffix}。</small>}
      {!single&&<fieldset><legend>保存范围</legend>
        <label><input type="radio" checked={mode==='inputs_and_simulations_only'} onChange={()=>setMode('inputs_and_simulations_only')}/>输入与模拟</label>
        <label><input type="radio" checked={mode==='all'} onChange={()=>setMode('all')}/>含全部已保存批次</label>
        <label><input type="radio" checked={mode==='selected'} onChange={()=>setMode('selected')}/>含指定批次</label>
        {mode==='selected'&&available.map(item=><label key={item} className="archive-item"><input type="checkbox"
          checked={selected.includes(item)} onChange={event=>setSelected(old=>event.target.checked?[...old,item]:old.filter(value=>value!==item))}/>{item}</label>)}
      </fieldset>}
      {preview&&<p>{preview.attachments.length} 个附件 · {preview.file_count} 个文件 · {preview.estimated_bytes.toLocaleString()} B</p>}
      {fault&&<p role="alert">{fault.code} · {fault.reason}</p>}
    </div>
  </Modal>;
}
