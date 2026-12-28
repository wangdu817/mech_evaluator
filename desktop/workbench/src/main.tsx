import React,{ useCallback,useEffect,useMemo,useReducer,useRef,useState } from 'react';
import {createRoot} from 'react-dom/client';
import {api,paint,shortId,wasFault,type Attempt,type Fault,type PlanHead,type PlanKey,
  type Project,type Resource,type ResultHead,type RowRef,type ScopeProjection,type Simulation,type Task} from './bridge/client';
import {useWorkspace} from './state/workspace';
import {loadScope,loadScopeViewport,restoreSelection} from './state/selection';
import {ScopeGrid,ScopeTree} from './scope/Scope';
import {Modal,Plot} from './review/Plot';
import {StartPage,SimulationList,NameDialog,Inputs,ArchiveDialog,type ArchiveKind} from './projects/Projects';
import {collectProject,mergeSimulations,recentProjects,type ProjectView,type SaveScope} from './projects/model';
import {executionReducer,mayStart} from './state/execution';
import {locateTask} from './review/navigation';
import {ResultLibrary} from './results/Library';
import {GridPanel} from './extensions/grid/GridPanel';
import type {GridChange} from './extensions/grid';
import {SolverPanel} from './extensions/solvers/SolverPanel';
import {productionBlock,type SolverChange} from './extensions/solvers';

const phases:Record<string,string>={accepted:'已受理',dispatching:'派发',running:'求解',scoring:'评分',plotting:'绘图',completed:'完成',
  failed:'失败',cancelled:'已取消',partial:'部分提交',indeterminate:'待对账'};
const active=new Set(['accepted','dispatching','running','scoring','plotting']);
const labels={home:'开始',scope:'工况范围',grid:'加密与工作量',solvers:'求解器',plan:'检查与运行',plot:'图表',results:'成果库',compare:'比较'};
type Tab=keyof typeof labels;
type Draft={base:string;rows:Map<string,RowRef>;mechanisms:string[];seq:number;known:boolean;dirty:boolean};
type Dialog='save'|'confirm'|'cancel'|'open'|'leave'|'new_project'|'new_simulation'|'copy_simulation'|ArchiveKind|null;
const none=new Map<string,RowRef>();
function errorReason(code?:string,reason?:string){
  if(!reason)return '';
  const text=reason.trim();
  if(code&&text===code)return '';
  return code&&text.startsWith(code)&&/^[\s:·—-]/u.test(text.slice(code.length))
    ?text.slice(code.length).replace(/^[\s:·—-]+/u,''):text;
}

function App(){
  const workspace=useWorkspace(),state=workspace.snapshot?.state,advertised=state?.current_project;
  const [projectView,setProjectView]=useState<ProjectView|null>(null),[projectId,setProjectId]=useState('');
  const [recent,setRecent]=useState<Project[]>([]),[projectReload,reloadProject]=useReducer((n:number)=>n+1,0);
  const project=projectView?.project_id===projectId?projectView:null;
  const sims=mergeSimulations(project,state?.simulations??[]),results=state?.results??[];
  const [tab,setTab]=useState<Tab>('home'),[bId,setB]=useState(''),[cId,setC]=useState('');
  const [gridOpened,setGridOpened]=useState(''),[gridPendingBinding,setGridPendingBinding]=useState('');
  const [solverOpened,setSolverOpened]=useState(''),[solverPendingBinding,setSolverPendingBinding]=useState('');
  const [execution,dispatchExecution]=useReducer(executionReducer,null);
  const [localLive,setLocalLive]=useState<Simulation|null>(null),[configuring,setConfiguring]=useState(false);
  const [external,setExternal]=useState<ResultHead|null>(null);
  const [logLocation,setLogLocation]=useState<string|null>(null);
  const [comparisonLabel,setComparisonLabel]=useState('');
  const taskLocations=useRef(new Map<string,Task[]>());
  const selectedResult=useRef<ResultHead|null>(null);
  const [queue,setQueue]=useState<Record<string,Attempt>>({}),[aId,setA]=useState('');
  const [scope,setScope]=useState<ScopeProjection|null>(null),[draft,setDraft]=useState<Draft|null>(null);
  const [checked,setChecked]=useState<PlanHead|null>(null),[tasks,setTasks]=useState<Task[]>([]);
  const [filter,setFilter]=useState(''),[filtered,setFiltered]=useState<Set<string>|null>(null);
  const [reveal,setReveal]=useState<{id:string;serial:number}|null>(null),[loading,setLoading]=useState(false);
  const [busy,setBusy]=useState(false),[conflict,setConflict]=useState(false);
  const [fault,setFault]=useState<Fault|null>(null),[notice,setNotice]=useState('');
  const [dialog,setDialog]=useState<Dialog>(null),[target,setTarget]=useState<Attempt|null>(null);
  const [attach,setAttach]=useState(false),[full,setFull]=useState(false),[expanded,setExpanded]=useState(false),[drawer,setDrawer]=useState(false);
  const [comparison,setComparison]=useState<Record<string,unknown>[]>([]);
  const locked=useRef(false),startIntent=useRef<string|null>(null),cache=useRef(new Map<string,Draft>());
  const treeCache=useRef(new Map<string,ScopeProjection>());
  const mechanismOptions=useRef(new Map<string,Set<string>>());
  const session=workspace.session,generation=workspace.snapshot?.workspace_id??'';
  const selected=sims.find(item=>item.simulation_id===bId)??sims[0];
  const b=localLive&&localLive.project_id===projectId&&localLive.simulation_id===selected?.simulation_id&&
    (!selected.live||selected.live.edit_seq<localLive.edit_seq)?localLive:selected?.live;
  const c=external?.result_id===cId?external:results.find(item=>item.result_id===cId);
  selectedResult.current=c??null;
  const a=execution?.attempt?(queue[execution.attempt.attempt_id]??execution.attempt):
    execution?undefined:aId?queue[aId]:Object.values(queue).at(-1);
  const frozen=execution?.plan.head;
  const canWrite=workspace.live&&!busy,editable=canWrite&&!conflict&&!project?.read_only;
  const events=workspace.events.filter(e=>!a||e.attempt_id===a.attempt_id);
  const progress=events.findLast(e=>e.progress)?.progress;
  const latestTask=events.findLast(e=>e.task_id&&e.case_id);
  const done=progress?.done??a?.committed??null,total=progress?.total??a?.totals.Q??null;
  const progressText='A · '+(done??'—')+'/'+(total??'—');
  const cause=events.find(e=>e.reason&&/fail|error|reject|stale|timeout|memory|blocked/i.test(e.code));
  const alert=fault??workspace.fault;
  const firstCode=cause?.code??alert?.code;
  const firstReason=cause?errorReason(cause.code,cause.reason):errorReason(alert?.code,alert?.reason);
  const alertReason=errorReason(alert?.code,alert?.reason);
  const bKey=b?b.project_id+'|'+b.simulation_id:'';
  const binding=b?JSON.stringify([session,generation,bKey,b.scope_version,b.draft_ref,b.edit_seq,b.logical_revision,b.expected_revision]):'';
  const gridKey=session+'|'+bKey;
  const gridDirty=!!binding&&gridPendingBinding===binding;
  const solverDirty=!!binding&&solverPendingBinding===binding;
  const draftDirty=!!draft?.dirty||gridDirty||solverDirty;
  const blockedProduction=productionBlock(b?.backend);
  const startReady=!!b&&!blockedProduction&&mayStart(execution,binding,b.edit_seq,draftDirty);
  const onGridPending=useCallback((pending:boolean)=>{
    setGridPendingBinding(current=>pending?binding:current===binding?'':current);
  },[binding]);
  const onSolverPending=useCallback((pending:boolean)=>{
    setSolverPendingBinding(current=>pending?binding:current===binding?'':current);
  },[binding]);
  useEffect(()=>{if(tab==='grid'&&bKey)setGridOpened(gridKey);},[tab,gridKey]);
  useEffect(()=>{if(tab==='solvers'&&bKey)setSolverOpened(gridKey);},[tab,gridKey]);
  const currentBinding=useRef(binding), scopeRequest=useRef<AbortController|null>(null);
  const [renderedBinding,setRenderedBinding]=useState('');
  currentBinding.current=binding;

  useEffect(()=>{
    cache.current.clear();treeCache.current.clear();mechanismOptions.current.clear();
    setProjectId('');setProjectView(null);setRecent([]);setLocalLive(null);setExternal(null);
    setB('');setC('');setQueue({});setA('');setScope(null);setDraft(null);setChecked(null);setConflict(false);
  },[generation]);
  useEffect(()=>{if(advertised)setRecent(old=>recentProjects(old,advertised));},
    [generation,advertised?.project_id,advertised?.logical_revision]);
  const advertisedRevision=advertised?.project_id===projectId?advertised?.logical_revision:undefined;
  useEffect(()=>{
    if(!projectId||!session)return;
    let live=true;
    void api.openProject(session,projectId).then(first=>collectProject(first,cursor=>api.openProject(session,projectId,cursor))).then(view=>{
      if(!live)return;
      setProjectView(view);setRecent(old=>recentProjects(old,view));
      setB(old=>view.simulations.some(item=>item.simulation_id===old)?old:view.active_simulation_id??view.simulations[0]?.simulation_id??'');
    }).catch(error=>{if(live)setFault(wasFault(error));});
    return ()=>{live=false;};
  },[session,projectId,advertisedRevision,projectReload]);
  useEffect(()=>{setConfiguring(false);},[projectId,selected?.simulation_id]);
  useEffect(()=>{
    if(!state)return;
    setQueue(old=>{
      const next={...old};
      for(const item of state.active_attempts)next[item.attempt_id]=item;
      for(const e of workspace.events){
        const item=e.attempt_id&&next[e.attempt_id];
        if(item&&['AttemptFinished','AttemptFailed','AttemptNeedsReconciliation'].includes(e.code))
          next[item.attempt_id]={...item,phase:e.phase,reason:e.reason??null};
      }
      return next;
    });
  },[state,workspace.events]);
  useEffect(()=>{
    setChecked(null);setTasks([]);
    if(!b||!session){setScope(null);setDraft(null);return;}
    const old=cache.current.get(bKey);
    if(old?.dirty&&old.base!==b.draft_ref){
      setDraft(old);setConflict(true);setFault({code:'RevisionConflict',reason:'另一会话已登记新选集。本地草稿已保留。'});return;
    }
    scopeRequest.current?.abort();
    const abort=new AbortController(),treeKey=bKey+'|'+b.scope_version,remembered=treeCache.current.get(treeKey);
    scopeRequest.current=abort;
    const cached=old?.base===b.draft_ref&&old.seq>=b.edit_seq?old:null;
    setScope(null);setDraft(cached);setLoading(true);setFiltered(null);
    const active=()=>!abort.signal.aborted&&currentBinding.current===binding;
    async function open(){
      if(!b)return;
      if(!remembered||!cached){
        const viewport=await loadScopeViewport(session,b,abort.signal);
        if(!active())return;
        setScope(remembered??viewport.scope);setRenderedBinding(binding);
        if(!cached)setDraft({...viewport,mechanisms:[],base:b.draft_ref,seq:b.edit_seq,dirty:false});
        await paint();
        if(!active())return;
      }
      const [tree,selection]=await Promise.all([remembered??loadScope(session,b,abort.signal),
        cached?null:restoreSelection(session,b,abort.signal)]);
      if(!active())return;
      treeCache.current.set(treeKey,tree);
      if(treeCache.current.size>4)treeCache.current.delete(treeCache.current.keys().next().value!);
      setScope(tree);setRenderedBinding(binding);setLoading(false);setConflict(false);
      if(selection){
        const known=mechanismOptions.current.get(bKey)??new Set<string>();
        selection.mechanisms.forEach(id=>known.add(id));
        mechanismOptions.current.set(bKey,known);
        const next={...selection,base:b.draft_ref,seq:b.edit_seq,dirty:false};cache.current.set(bKey,next);setDraft(next);}
    }
    void open().catch(e=>{if(active()){setLoading(false);setFault(wasFault(e));if(wasFault(e).code==='SnapshotRequired')void workspace.refresh();}});
    return ()=>{abort.abort();scopeRequest.current?.abort();};
  },[binding]);
  const visible=useMemo(()=>filtered??new Set(scope?.leaves.map(row=>row.id)??[]),[filtered,scope]);
  const onFiltered=useCallback((value:Set<string>)=>setFiltered(value),[]);
  function remember(next:Draft){cache.current.set(bKey,next);setDraft(next);}
  function edit(rows:Map<string,RowRef>,mechanisms=draft?.mechanisms??[]){
    if(!draft||locked.current)return;
    remember({...draft,rows,mechanisms,seq:draft.seq+1,dirty:true});setChecked(null);startIntent.current=null;
  }
  const sameScope=renderedBinding===binding;
  const scopeLoading=loading||!sameScope;
  const grid={scope:sameScope?scope:null,selection:sameScope?draft?.rows??none:none,
    known:sameScope&&(draft?.known??false),onEdit:edit,loading:scopeLoading,
    disabled:!editable||scopeLoading||!!scope?.preview};
  const operationCurrent=(captured:string)=>currentBinding.current===captured;
  async function transact(action:()=>Promise<void>){
    if(locked.current||!workspace.live)return;
    locked.current=true;setBusy(true);setFault(null);
    try{await action();}catch(e){
      const item=wasFault(e);setFault(item);
      if(item.code==='PlanStale'){setChecked(null);}
      if(item.code==='RevisionConflict')setConflict(true);
      if(item.code==='SnapshotRequired')void workspace.refresh();
    }finally{locked.current=false;setBusy(false);}
  }
  function restore(discard:boolean){
    if(!b||!draft||locked.current)return;
    scopeRequest.current?.abort();
    const abort=new AbortController();
    scopeRequest.current=abort;
    setLoading(true);
    void Promise.all([loadScope(session,b,abort.signal),restoreSelection(session,b,abort.signal)]).then(([tree,selection])=>{
      if(abort.signal.aborted||!operationCurrent(binding))return;
      if(discard)remember({...selection,base:b.draft_ref,seq:draft.seq+1,dirty:true});
      else{remember({...selection,base:b.draft_ref,seq:b.edit_seq,dirty:false});setConflict(false);setFault(null);}
      setScope(tree);setRenderedBinding(binding);setChecked(null);
    }).catch(e=>{if(!abort.signal.aborted&&operationCurrent(binding))setFault(wasFault(e));})
      .finally(()=>{if(!abort.signal.aborted&&operationCurrent(binding))setLoading(false);});
  }
  function apply(){
    if(!b||!draft?.dirty||!draft.known||!editable||scopeLoading||!!scope?.preview)return;
    void transact(async()=>{const answer=await api.apply(session,b,draft.seq,[...draft.rows.values()],draft.mechanisms);
      if(operationCurrent(binding)){remember({...draft,base:answer.draft_ref,dirty:false});setNotice('B 已应用，等待检查');}
      await workspace.refresh();});
  }
  async function applySettings(gridChange?:GridChange,solverChange?:SolverChange){
    if(!b||!draft?.known||draft.dirty||draft.base!==b.draft_ref||grid.disabled||locked.current||
       (gridChange&&solverDirty)||(solverChange&&gridDirty))return false;
    let applied=false;
    await transact(async()=>{
      const answer=await api.apply(session,b,Math.max(draft.seq,b.edit_seq)+1,[...draft.rows.values()],draft.mechanisms,
        gridChange,solverChange);
      if(operationCurrent(binding)){
        const next={...b,...answer,plan_id:null};
        remember({...draft,base:next.draft_ref,seq:next.edit_seq,dirty:false});
        setLocalLive(next);setChecked(null);startIntent.current=null;
        setNotice(solverChange?'B 求解器设置已应用':'B 网格已应用，等待检查');applied=true;
      }
      await workspace.refresh();
    });
    return applied;
  }
  const key=(plan:PlanHead):PlanKey=>({project_id:b!.project_id,simulation_id:b!.simulation_id,
    plan_id:plan.plan_id,config_digest:plan.config_digest,expected_revision:plan.expected_revision});
  function check(){
    if(!b||!draft||draftDirty||blockedProduction||draft.base!==b.draft_ref||!editable||scopeLoading||!!scope?.preview)return;
    void transact(async()=>{
      const plan=await api.check(session,b,b.edit_seq);
      if(!operationCurrent(binding))return;
      if(plan.simulation_id!==b.simulation_id||plan.edit_seq!==b.edit_seq||plan.expected_revision!==b.expected_revision||plan.logical_revision!==b.logical_revision)
        throw {code:'SnapshotRequired',reason:'检查回包与当前模拟代不一致'};
      const expected=key(plan),page=await api.tasks(session,expected);
      if(!operationCurrent(binding))return;
      if(Object.entries(expected).some(([field,value])=>page.binding[field as keyof PlanKey]!==value)||
         page.total!==plan.task_count)throw {code:'SnapshotRequired',reason:'任务页与当前计划不一致'};
      const all=[...page.items];
      let cursor=page.next_cursor;
      while(cursor){
        const next=await api.tasks(session,expected,cursor);
        if(!operationCurrent(binding))return;
        if(next.total!==page.total||next.next_cursor===cursor||Object.entries(expected).some(([field,value])=>next.binding[field as keyof PlanKey]!==value))
          throw {code:'SnapshotRequired',reason:'任务页身份变化'};
        all.push(...next.items);cursor=next.next_cursor;
      }
      if(all.length!==page.total)throw {code:'InvalidServiceReply',reason:'任务计数不一致'};
      taskLocations.current.set(plan.plan_id,all);
      if(taskLocations.current.size>16)taskLocations.current.delete(taskLocations.current.keys().next().value!);
      setChecked(plan);setTasks(all);setTab('plan');
    });
  }
  function start(){
    if(!b||!startReady||!mayStart(execution,binding,b.edit_seq,draftDirty)||!editable)return;
    const plan=execution.plan;
    const intent=startIntent.current??crypto.randomUUID();startIntent.current=intent;
    void transact(async()=>{
      const answer=await api.start(session,plan.key,plan.head.edit_seq,intent);
      if(answer.plan_id!==plan.key.plan_id||answer.project_id!==plan.key.project_id||answer.simulation_id!==plan.key.simulation_id)
        throw {code:'InvalidServiceReply',reason:'受理回包与确认计划不一致'};
      dispatchExecution({type:'accepted',planId:plan.key.plan_id,attempt:answer});
      setQueue(old=>({...old,[answer.attempt_id]:answer}));setA(answer.attempt_id);startIntent.current=null;setExpanded(true);
    });
  }
  function selectSimulation(id:string){
    setB(id);setFilter('');setFiltered(null);setConflict(false);setFault(null);setTab('scope');
  }
  function selectProject(id:string){
    if(id!==projectId){setProjectView(null);setProjectId(id);setB('');setConflict(false);setFault(null);}
    reloadProject();setTab('scope');
  }
  function submitName(name:string){
    const operation=dialog;setDialog(null);
    if(operation==='new_project'){
      void transact(async()=>{
        const reply=await api.createProject(session,name);
        selectProject(reply.project_id);await workspace.refresh();
      });
    }else if(project&&(operation==='new_simulation'||operation==='copy_simulation')){
      void transact(async()=>{
        const reply=await api.createSimulation(session,project,name,operation==='copy_simulation'?selected?.simulation_id??null:null);
        if(reply.project_id!==project.project_id||!reply.simulation_id)throw {code:'InvalidServiceReply',reason:'模拟回包身份不一致'};
        selectSimulation(reply.simulation_id);reloadProject();await workspace.refresh();
      });
    }
  }
  function configure(datasets:Resource[],mechanisms:Resource[]){
    if(!project||!selected||project.read_only)return;
    void transact(async()=>{
      const response=await api.configureDraft(session,project.project_id,selected.simulation_id,b?.expected_revision??selected.revision,
        (b?.edit_seq??-1)+1,datasets.map(item=>item.handle),mechanisms.map(item=>item.handle));
      if(response.logical_revision!==project.logical_revision||!response.draft_ref||!response.scope_version)
        throw {code:'SnapshotRequired',reason:'输入登记回包与所选项目修订不一致'};
      cache.current.delete(project.project_id+'|'+selected.simulation_id);
      setLocalLive({...response,project_id:project.project_id,simulation_id:selected.simulation_id,plan_id:null});
      setConfiguring(false);setTab('scope');await workspace.refresh();
    });
  }
  function saveArchive(kind:ArchiveKind,name:string,saveScope:SaveScope){
    if(!project)return;
    setDialog(null);
    void transact(async()=>{
      if(kind==='copy_project'){
        const reply=await api.saveAs(session,project,name,saveScope);
        selectProject(reply.project_id);setNotice('已另存项目');await workspace.refresh();
      }else{
        const reply=await api.exportArchive(session,project,kind==='simulation_archive'?selected?.simulation_id??null:null,name,saveScope);
        setNotice('已导出 '+reply.archive);
      }
    });
  }
  function settings(){
    if(!project||!selected)return;
    void api.saveSettings(session,project.project_id,selected.simulation_id).then(reply=>{
      if(typeof reply.yaml!=='string'||!reply.yaml)throw {code:'InvalidServiceReply',reason:'设置导出为空'};
      const url=URL.createObjectURL(new Blob([reply.yaml],{type:'application/yaml'}));
      const link=document.createElement('a');link.href=url;
      link.download=selected.name.replace(/[^\p{L}\p{N} _-]+/gu,'_')+'.ptsettings.yaml';link.click();
      window.setTimeout(()=>URL.revokeObjectURL(url),30000);
    }).catch(error=>setFault(wasFault(error)));
  }
  function locateCause(){
    if(!cause)return;
    const matches=!!b&&(cause.project_id??a?.project_id)===b.project_id&&(cause.simulation_id??a?.simulation_id)===b.simulation_id;
    const place=locateTask(cause,taskLocations.current.get(cause.plan_id??a?.plan_id??'')??[],matches?scope:null);
    if(place.kind==='row'){
      setFilter('');setFiltered(null);setTab('scope');setReveal({id:place.id,serial:performance.now()});return;
    }
    setLogLocation(place.id);
    requestAnimationFrame(()=>document.getElementById('located-log')?.focus());
  }
  async function chooseWorkspace(){
    try{const handle=await api.choose('workspace');if(handle)await workspace.connect(handle.handle);}
    catch(e){setFault(wasFault(e));}
  }
  function openResult(kind:'result_file'|'result_directory'){
    setDialog(null);
    void transact(async()=>{const selected=await api.choose(kind,session);if(!selected)return;
      const answer=await api.open(session,selected.handle);
      if(!answer.capabilities?.can_view)throw {code:answer.status??'NotAvailable',reason:'结果隔离校验失败'};
      setExternal(answer);setC(answer.result_id);setTab('plot');await workspace.refresh();});
  }
  function save(){
    if(!b||draftDirty||!editable)return;setDialog(null);
    void transact(async()=>{await api.save(session,b,attach&&c&&c.run_id===a?.run_id?[c]:[]);setNotice('项目已保存');reloadProject();await workspace.refresh();});
  }
  function compare(){
    if(!c)return;
    const other=a&&results.find(r=>r.run_id===a.run_id&&(r.result_id!==c.result_id||r.generation!==c.generation));
    if(!other){setFault({code:'NotAvailable',reason:'执行计划 A 没有可与查看结果 C 比较的成果代'});return;}
    void transact(async()=>{const answer=await api.compare(session,c,other);
      if(selectedResult.current?.result_id!==c.result_id||selectedResult.current?.generation!==c.generation)return;
      setComparison(answer.items);
      setComparisonLabel('查看结果 C '+shortId(c.result_id)+' / '+shortId(c.generation)+' · 执行计划 A '+shortId(other.result_id)+' / '+shortId(other.generation));
      setTab('compare');});
  }
  function derived(result:ResultHead){setNotice('Python 工作副本完成 · '+shortId(result.result_id));void workspace.refresh();}
  const liveA=!!a&&active.has(a.phase),statusA=a?(phases[a.phase]??a.phase):frozen?'已确认':'无执行项';
  return <div className={'app-shell '+(full?'max-shell':'')+(expanded?' queue-expanded':'')}>
    <header className="object-strip">
      <Slot badge="项" label="项目" status={project?.logical_revision??'—'}
        name={<>{project?.name??'未打开项目'}<small>附件 {state?.attachments.count??'—'}</small></>}>
        <button onClick={()=>{setAttach(false);setDialog('save');}} disabled={!editable||!b||draftDirty}>保存项目…</button>
        <button className="flat" onClick={()=>setTab('home')}>开始</button>
        <button className="flat" disabled={!project||!canWrite} onClick={()=>setDialog('copy_project')}>另存…</button>
      </Slot>
      <Slot badge="B" label="编辑模拟 B" status={conflict?'修订冲突':draftDirty?'待应用':startReady?'已确认':checked?'已检查':draft?.known?'已应用':selected?'待配置':'未选择'}
        name={<><select aria-label="切换编辑模拟 B" value={selected?.simulation_id??''} onChange={e=>selectSimulation(e.target.value)}>
          {!sims.length&&<option value="">无模拟</option>}
          {sims.map(item=><option key={item.simulation_id} value={item.simulation_id}>{item.name}</option>)}</select>
        <small>{sameScope?(scope?.preview?scope.preview.selected??'—':draft?.rows.size??'—'):'—'} 行 · {scopeLoading?'—':draft?.mechanisms.length??'—'} 机理</small></>}>
        <button disabled={grid.disabled||!draft?.dirty} onClick={apply}>应用 B</button>
        <button disabled={grid.disabled||!draft?.known||draftDirty||!!blockedProduction||draft.base!==b?.draft_ref} title={blockedProduction??undefined} onClick={check}>检查 B</button>
        {conflict?<button onClick={()=>{if(window.confirm('放弃本地选择，读取 B 的新登记代？'))restore(false);}}>读取新代</button>
          :<button className="flat" onClick={()=>setTab('scope')}>范围</button>}
      </Slot>
      <Slot badge="A" label="执行计划 A" status={statusA} name={<span className="ids" title={a?[a.plan_id,a.run_id,a.attempt_id].join('\n'):undefined}>
        plan {shortId(a?.plan_id??frozen?.plan_id)} / run {shortId(a?.run_id)} / 尝试 {shortId(a?.attempt_id)}</span>}>
        <span className="mini-progress">{done??'—'}/{total??'—'} <progress max={total||1} value={done??0}/></span>
        <button onClick={()=>{setExpanded(true);document.getElementById('queue')?.focus();}}>定位 A</button>
        {a&&['completed','partial','cancelled'].includes(a.phase)&&<button disabled={!canWrite||!a.project_id}
         onClick={()=>void transact(async()=>{
           const existing=results.find(result=>result.run_id===a.run_id&&result.capabilities.can_view);
           const answer=existing??await api.openAttempt(session,a);
           if(!answer.capabilities?.can_view)throw {code:answer.status??'NotAvailable',reason:'此批次成果无法打开'};
           setExternal(answer);setC(answer.result_id);setTab('plot');await workspace.refresh();
         })}>查看 A 成果</button>}
        <button disabled={!editable||!liveA} onClick={()=>{if(a){setTarget(a);setDialog('cancel');}}}>取消 A…</button>
      </Slot>
      <Slot badge="C" label="查看结果 C" status={c?'只读 · '+(c.completeness==='complete'?'完整':c.completeness):'未打开结果'}
        name={<>{c?(c.scope==='package'?'独立结果包':'工作区结果'):'无结果'}<small title={c?.generation}>代 {shortId(c?.generation)}</small></>}>
        <button disabled={!c||!workspace.live} onClick={compare}>对比 C 与 A</button><button disabled={!editable} onClick={()=>setDialog('open')}>打开结果</button>
      </Slot>
    </header>
    <main className="work-deck">
      <aside className="rail" aria-label="项目树"><h2>项目树</h2>
        <SimulationList project={project} items={sims} selected={selected?.simulation_id??''}
          onSelect={selectSimulation} onNew={()=>setDialog('new_simulation')} onCopy={()=>setDialog('copy_simulation')} disabled={!editable}/>
        <button className={'rail-link '+(tab==='scope'?'active':'')} onClick={()=>setTab('scope')}>▾ 模拟 B · 四层范围</button>
        <ScopeTree {...grid} visible={visible} focusRow={id=>{setTab('scope');setReveal({id,serial:performance.now()});}}/>
        <div className="rail-results"><button className={'rail-link '+(tab==='plot'?'active':'')} onClick={()=>setTab('plot')}>▾ 结果 C · 图表</button>
          <div className="result-overview"><strong>{c?.scope==='package'?'外部结果包':c?'工作区结果':'未打开结果'}</strong><span className="pill">只读</span>
            <p>结果代 {shortId(c?.generation)}<br/>工况 {c?.case_count??'—'} · 待提交 {c?.pending_cases??0}</p></div>
          <button className="rail-link" onClick={()=>setTab('results')}>▸ 成果库 · {results.length}</button>
          <button className="rail-link" onClick={()=>{setExpanded(true);setDrawer(true);}}>▸ 消息与首因</button></div>
        <div className="rail-summary">已选 {draft?.rows.size??'—'} / {scope?.leaves.length??0} 行</div>
      </aside>
      <div className="main-deck">
        <div className="tabs" role="tablist" aria-label="工作台视图">
          {(Object.keys(labels) as Tab[]).map(k=><button key={k} role="tab" aria-selected={k===tab} className={k===tab?'active':''} onClick={()=>setTab(k)}>{labels[k]}</button>)}
          <span className="spacer"/><span className="muted tab-source">{tab==='plot'?'查看结果 C · 只读':tab==='scope'?'编辑模拟 B':project?.name}</span>
        </div>
        {tab==='home'&&<StartPage projects={recent} current={advertised} online={canWrite}
          onOpen={selectProject} onNew={()=>setDialog('new_project')}
          onWorkspace={()=>draftDirty?setDialog('leave'):void chooseWorkspace()} onResult={()=>openResult('result_file')}/>}
        {tab==='scope'&&(!project?<div className="empty"><h2>打开项目</h2><button onClick={()=>setTab('home')}>返回开始页</button></div>
          :!selected?<div className="empty"><h2>{project.name}</h2><p>项目为空。新建首个模拟开始编辑。</p>
            <button className="primary" disabled={!editable} onClick={()=>setDialog('new_simulation')}>新建模拟…</button></div>
          :!b||configuring?<Inputs key={projectId+'|'+selected.simulation_id} session={session} name={selected.name}
            onApply={configure} onFault={setFault} disabled={!editable}/>
          :<>
          <div className="project-tools button-line">
            <button onClick={()=>setConfiguring(true)} disabled={!editable}>编辑输入…</button>
            <button onClick={settings}>另存设置…</button>
            <button onClick={()=>setDialog('simulation_archive')} disabled={!canWrite}>导出模拟…</button>
            <button onClick={()=>setDialog('project_archive')} disabled={!canWrite}>导出项目…</button>
          </div>
          {draft?.known&&<div className="mechanism-strip" role="group" aria-label="B 机理范围">
            <strong>机理</strong>{[...(mechanismOptions.current.get(bKey)??new Set(draft.mechanisms))].map(id=>
              <label key={id}><input type="checkbox" checked={draft.mechanisms.includes(id)} disabled={busy||conflict} onChange={e=>{
                const choices=new Set(draft.mechanisms);
                if(e.target.checked)choices.add(id);else choices.delete(id);
                edit(new Map(draft.rows),[...choices]);
              }}/> {id}</label>)}
          </div>}
          <ScopeGrid key={bKey} simulation={b?.simulation_id??''} {...grid} filter={filter} setFilter={setFilter} onFiltered={onFiltered} reveal={reveal} onApply={apply}
            onDiscard={()=>{if(draft?.dirty)restore(true);}}/>
        </>)}
        {b&&(tab==='grid'||gridOpened===gridKey)&&<div className="grid-tab" hidden={tab!=='grid'}>
          <GridPanel key={gridKey} session={session} simulation={b} disabled={grid.disabled||solverDirty||tab!=='grid'}
            pendingSelection={!!draft?.dirty||!draft?.known} onPendingChange={onGridPending}
            onApply={change=>applySettings(change)} onCheck={()=>{setTab('plan');check();}}/>
        </div>}
        {tab==='grid'&&!b&&<div className="empty"><h2>加密与工作量</h2><p>配置模拟 B 后可核算加密成本。</p></div>}
        {b&&(tab==='solvers'||solverOpened===gridKey)&&<div className="solver-tab" hidden={tab!=='solvers'}>
          <SolverPanel key={binding} session={session} simulation={b} disabled={!canWrite||tab!=='solvers'}
            applyDisabled={grid.disabled||gridDirty||!draft?.known||!!draft?.dirty||draft.base!==b.draft_ref}
            onPendingChange={onSolverPending} onApply={change=>applySettings(undefined,change)}/>
        </div>}
        {tab==='solvers'&&!b&&<div className="empty"><h2>求解器配置</h2><p>配置模拟 B 后可选择求解器。</p></div>}
        {tab==='plan'&&<section className="plan-view"><h2>编辑模拟 B · 检查与运行</h2>
          {blockedProduction?<div className="button-line"><button disabled>运行 B 计划</button>
            <p className="solver-warning">{blockedProduction}</p>
            <button onClick={()=>setTab('solvers')}>打开求解器配置</button></div>:checked?<><div className="plan-counters">{Object.entries(checked.totals).map(([k,v])=><span key={k} className="chip">{k} · {v}</span>)}</div>
            <p>冻结计划 {shortId(checked.plan_id)} · 编辑代 {checked.edit_seq} · {checked.task_count} 项</p>
            <div className="button-line"><button disabled={!editable||!checked.task_count||draftDirty} onClick={()=>setDialog('confirm')}>确认计划…</button>
              <button className="primary" disabled={!editable||!startReady} onClick={start}>运行 B 计划</button></div>
            <table className="tasks"><thead><tr><th>任务 ID</th><th>机理</th><th>原始行</th><th>分区</th><th>原因</th></tr></thead>
              <tbody>{tasks.map(item=><tr key={item.task_id}><td title={item.task_id}>{shortId(item.task_id)}</td><td>{item.mechanism_id}</td>
                <td>{item.source_rows.map(row=>row.point_index).join(', ')}</td><td>{item.action}</td><td>{item.reason}</td></tr>)}</tbody></table></>
            :<p>应用 B 的选集后，点击「检查 B」冻结计划。</p>}
        </section>}
        {tab==='plot'&&(c?.capabilities.can_plot?<Plot key={c.result_id+'|'+c.generation} session={session} result={c} live={canWrite}
          full={full} onFull={setFull} progress={progressText} onFault={setFault} onDerived={derived}/>:
          <div className="empty"><h2>数值图表</h2><p>{c?'此成果没有健康的数值系列。':'打开成果包后可预览数值图表。'}</p>
            <button disabled={!editable} onClick={()=>setDialog('open')}>打开结果</button></div>)}
        {tab==='results'&&<ResultLibrary results={results} current={c} total={state?.result_count??results.length} live={canWrite}
          select={result=>{setC(result.result_id);setTab('plot');}} open={()=>openResult('result_file')} compare={compare}
          score={()=>void transact(async()=>{if(c)derived(await api.score(session,c));})}/>}
        {tab==='compare'&&<section className="plan-view"><h2>成果差集</h2><p>{comparisonLabel}</p><table className="tasks"><thead><tr><th>case_id</th><th>当前</th><th>C</th></tr></thead>
          <tbody>{comparison.map(row=><tr key={String(row.case_id)}><td title={String(row.case_id)}>{shortId(String(row.case_id))}</td>
            <td>{String(row.other??'当前缺')}</td><td>{String(row.current??'C 缺')}</td></tr>)}</tbody></table></section>}
      </div>
    </main>
    <footer id="queue" className="queue" tabIndex={-1}>
      <div className="queue-bar"><button className="flat" aria-expanded={expanded} onClick={()=>setExpanded(!expanded)}>{expanded?'▾':'▸'} 任务队列</button>
        <span>{statusA} · {progressText}</span><button className="flat" onClick={()=>{setExpanded(true);setDrawer(!drawer);}}>首因{firstCode&&' '+firstCode}</button>
        {alert&&!(expanded&&drawer)?<span className="notice queue-fault" role="status" title={alertReason}>{alertReason}</span>:
          notice&&<span className="notice" role="status">{notice}</span>}<span className="spacer"/><span className="muted">{workspace.status}</span>
        <span className={'pill '+(workspace.live?'good':'warn')}>{workspace.live?'可写':'只读'}</span>
        {!workspace.live&&<button className="flat" onClick={()=>void workspace.connect()}>重连</button>}</div>
      {expanded&&<div className="queue-body"><div className="queue-items">
        {Object.values(queue).slice(-32).reverse().map(item=><button key={item.attempt_id} onClick={()=>setA(item.attempt_id)}
          aria-pressed={item.attempt_id===a?.attempt_id}>{phases[item.phase]??item.phase} · {shortId(item.run_id)} / {shortId(item.attempt_id)} · Q {item.totals.Q}</button>)}
        {!Object.keys(queue).length&&<p>暂无活动尝试</p>}
        {a&&latestTask?.task_id&&latestTask.case_id&&liveA&&<button disabled={!editable} onClick={()=>{
          if(window.confirm('跳过当前活动任务 '+shortId(latestTask.task_id)+'？'))void transact(async()=>{
            await api.skip(session,a,latestTask.task_id!,latestTask.case_id!);setNotice('单项跳过意图已受理');
          });
        }}>跳过当前任务…</button>}</div>
        {drawer&&<div className="cause" aria-label="首因详情"><strong>{firstCode??'暂无首因'}</strong>
          {firstReason&&<p>{firstReason}</p>}
          {(cause?.phase??alert?.phase)&&<small>{cause?.phase??alert?.phase}</small>}
          {cause?.log_ref&&<small>{' · '+cause.log_ref}</small>}
          {cause&&<button onClick={locateCause}>定位{cause.case_id?'案例 '+shortId(cause.case_id):'日志'}</button>}
          {!cause&&alert&&<button onClick={()=>{setLogLocation('local');requestAnimationFrame(()=>document.getElementById('located-log')?.focus());}}>定位消息</button>}
          {logLocation&&<pre id="located-log" tabIndex={-1}>{logLocation==='local'&&alert
            ?(alert.differences?.length?JSON.stringify(alert.differences,null,2):'没有附加详情')
            :workspace.events.filter(item=>item.seq===logLocation).map(item=>[item.seq,item.code,item.reason,item.log_ref].filter(Boolean).join(' · ')).join('\n')}</pre>}
          {alert?.code==='WorkspaceLocked'&&<button onClick={()=>void workspace.connect()}>重新发现服务</button>}
          {alert?.code==='RevisionConflict'&&<div><button onClick={()=>{reloadProject();if(b&&draft)restore(false);else setConflict(false);}}>重新读取修订</button>
            <button disabled={!project||!canWrite} onClick={()=>setDialog('copy_project')}>另存项目…</button></div>}
          </div>}</div>}
    </footer>
    {dialog==='confirm'&&checked&&<Modal title="确认 B 的冻结计划" onClose={()=>setDialog(null)} footer={<button className="primary" onClick={()=>{if(b&&checked.edit_seq===b.edit_seq&&!draftDirty&&!blockedProduction){dispatchExecution({type:'confirm',plan:{head:checked,key:key(checked),binding}});startIntent.current=null;}setDialog(null);}}>确认计划</button>}>
      <div className="simple-dialog"><p>计划 {shortId(checked.plan_id)} · B 编辑代 {checked.edit_seq} · 新求解 {checked.totals.Q} 项</p></div></Modal>}
    {dialog==='save'&&<Modal title="保存项目" onClose={()=>setDialog(null)} footer={<button className="primary" onClick={save}>确认保存</button>}>
      <div className="simple-dialog"><p>{project?.name} · {project?.logical_revision} · 已有附件 {state?.attachments.count??0}</p>
        {a?.run_id&&c?.run_id===a.run_id&&<label><input type="checkbox" checked={attach} onChange={e=>setAttach(e.target.checked)}/>追加当前 A 的成果副本</label>}</div></Modal>}
    {dialog==='cancel'&&target&&<Modal title="取消执行计划 A" onClose={()=>setDialog(null)} footer={<button className="danger" onClick={()=>{
      const original=target;setDialog(null);void transact(async()=>{await api.cancel(session,original,crypto.randomUUID());setNotice('取消意图已受理');});
    }}>确认取消尝试</button>}><div className="simple-dialog"><p>批次 {target.run_id}</p><p>尝试 {target.attempt_id}</p></div></Modal>}
    {dialog==='open'&&<Modal title="打开只读结果" onClose={()=>setDialog(null)} footer={<><button onClick={()=>openResult('result_directory')}>选择结果目录</button>
      <button className="primary" onClick={()=>openResult('result_file')}>选择结果包…</button></>}>
      <div className="simple-dialog"><p>独立结果包可从本机选择。结果目录须位于当前工作区。</p></div></Modal>}
    {(dialog==='new_project'||dialog==='new_simulation'||dialog==='copy_simulation')&&
      <NameDialog key={dialog} title={dialog==='new_project'?'新建空白项目':dialog==='copy_simulation'?'复制模拟':'新建模拟'}
        action={dialog==='copy_simulation'?'复制':'创建'} initial={dialog==='copy_simulation'?(selected?.name??'模拟')+' 副本':''}
        close={()=>setDialog(null)} submit={submitName}/>}
    {project&&(dialog==='copy_project'||dialog==='project_archive'||dialog==='simulation_archive')&&
      <ArchiveDialog kind={dialog} project={project} simulation={selected} session={session} close={()=>setDialog(null)}
        submit={(name,scope)=>saveArchive(dialog,name,scope)}/>}
    {dialog==='leave'&&<Modal title="B 有未应用选择" onClose={()=>setDialog(null)} footer={<button className="danger" onClick={()=>{setDialog(null);void chooseWorkspace();}}>放弃并切换</button>}>
      <div className="simple-dialog"><p>返回可保留本地选择。</p></div></Modal>}
  </div>;
}
function Slot({badge,label,status,name,children}:{badge:string;label:string;status:string;name:React.ReactNode;children:React.ReactNode}){
  return <section className="object"><div className="object-label"><span className={'tile '+(badge==='B'?'':'pale')}>{badge}</span><strong>{label}</strong>
    <span className="spacer"/><span className={'pill '+(badge==='C'?'good':'')}>{status}</span></div>
    <div className="object-name">{name}</div><div className="object-actions">{children}</div></section>;
}
createRoot(document.getElementById('root')!).render(<App/>);
