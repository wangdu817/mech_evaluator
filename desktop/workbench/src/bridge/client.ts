import type {ArchivePreview,ProjectPage,ProjectReceipt,SaveScope} from '../projects/model';
import type {GridChange,GridPreview,GridSettings} from '../extensions/grid';
import type {Backend,BindingChoice,InstallationBinding,SolverChange,SolverDoctor,SolverPreview,SolverSettings,
  PreviewRequest,SolverPurpose} from '../extensions/solvers';
import { invoke } from '@tauri-apps/api/core';
import { listen } from '@tauri-apps/api/event';

export type RowRef = { input_id:string; sha256:string; group_id:string; point_index:number };
export type Node = {
  id:string; label:string; kind:'row'|'xml'|'dataGroup'|'physical'; row:RowRef|null;
  coordinate_si:number|null; scan_name:string|null; fixed_si:[string,unknown][]; issues:string[];
  property_ids:string[]; child_count:number;
};
export type Project = { project_id:string; name:string; logical_revision:string; latest_revision:string };
export type Simulation = {
  project_id:string; simulation_id:string; edit_seq:number; expected_revision:number;
  logical_revision:string; scope_version:string; draft_ref:string; plan_id:string|null; backend?:Backend;
};
export type Totals = Record<'T'|'H'|'F'|'B'|'Q',number>;
export type Attempt = {
  project_id:string|null; simulation_id:string; plan_id:string; run_id:string; attempt_id:string;
  phase:string; totals:Totals; submitted:number|null; committed:number|null;
  reason:string|null; log_ref:string|null; result_generation:string|null;
};
export type ResultRef = { result_id:string; generation:string };
export type ResultHead = ResultRef & {
  scope:string; status?:string; completeness:string; case_count:number;
  plan_id?:string; run_id?:string; pending_cases?:number;
  capabilities:{can_view:boolean;can_plot:boolean;can_score:boolean;can_analyze:boolean;can_rerun:boolean};
};
export type Snapshot = {
  workspace_id:string; last_event_seq:string; state:{
    schema_version:1; current_project:Project|null; simulations:Simulation[]; active_attempts:Attempt[];
    results:ResultHead[]; result_count?:number; attachments:{count:number|null}; permissions:{write:boolean};
  };
};
export type JournalItem = {
  seq:string; workspace_id:string; code:string; phase:string; reason?:string; log_ref?:string;
  progress?:{ done:number;total:number }; task_id?:string; case_id?:string; attempt_id?:string;
  project_id?:string; simulation_id?:string; run_id?:string; plan_id?:string;
};
export type Fault = { code:string; reason?:string; phase?:string; status?:number; differences?:unknown[] };
export type ThemeFrame = { epoch:string; theme:'light'|'dark'|'hc'; material:'mica'|'solid'; scale:number; reason:string };
export type SelectionBinding = { edit_seq:number; draft_ref:string|null; scope_version:string|null; project_revision:string|null };
export type SelectionPage = SelectionBinding & {
  project_id:string|null; simulation_id:string; rows:RowRef[]; mechanisms:string[]; selection_known:boolean;
  offset:number; total:number; mechanism_offset:number; mechanism_total:number;
  next_cursor:string|null; mechanism_next_cursor:string|null;
};
export type Page<T> = {items:T[]; next_cursor:string|null; total:number};
export type PlanHead = { plan_id:string; config_digest:string; edit_seq:number; expected_revision:number;
  simulation_id:string; logical_revision:string; totals:Totals; task_count:number; warnings?:string[] };
export type PlanKey = Pick<PlanHead,'plan_id'|'config_digest'|'expected_revision'|'simulation_id'> & {project_id:string};
export type Task = { task_id:string; case_id:string; action:string; reason:string; mechanism_id:string; source_rows:RowRef[] };
export type Resource = {handle:string;display_name:string};
export type SummaryNode = Pick<Node,'id'|'label'|'child_count'> & {
  kind:'root'|'xml'|'dataGroup'|'physical'; parent_id:string|null; total:number; selected:number|null;
};
export type ScopeSummary = {
  project_id:string; simulation_id:string; scope_version:string|null; edit_seq:number; draft_ref:string|null;
  nodes:SummaryNode[]; node_count:number; next_cursor:string|null; selection_state:'known'|'unknown';
  first_parent_id:string|null; viewport_selected_ids:string[]|null;
};
export type ScopeProjection = { roots:string[]; nodes:Map<string,Node>; children:Map<string,string[]>; leaves:Node[]; parent:Map<string,string>;
  preview?:{counts:Map<string,{n:number;s:number}>; selected:number|null; total:number};
};
export type ResultPoint = {
  series_id:string; case_id:string|null; point_indices:number[]; group_id:string; status:string; role:string;
  target?:{key:string|null};
  experimental:number|null; prediction:number|null;
  display:{ x:number|null; experimental:number|null; prediction:number|null };
  display_uncertainty:number|null|{low?:number;high?:number};
  failure_reason?:string; ignition_criterion?:{type:string;target:string}|null;
};
export type SeriesHead = {
  series_id:string;
  identity: Record<string,unknown>;
  units:{x?:string;y?:string;display_x?:string;display_y?:string;[key:string]:unknown};
  scan:string;
};
export type Series = SeriesHead & {
  points: ResultPoint[]; sampling:{displayed:number;total:number;method:string}; transform?:unknown;
};
export type Slice = ResultRef & {
  schema_version:1; plot_version:number; series:Series[]; catalog?:SeriesHead[]; next_offset?:number|null;
  denominator:{required_observations:number}; definition?: {axis_transform?:{yscale?:string;reciprocal_temperature?:boolean}};
};

type Frame<T> = {workspace_id:string;epoch:string} & T;
const call = <T>(cmd:string,input:object) => invoke<T>(cmd,{input});
const ref = ({result_id,generation}:ResultRef) => ({result_id,generation});
const key = () => crypto.randomUUID();
const projectVersion = (project:Project) => ({project_id:project.project_id,expected_revision:project.logical_revision});
const simIds = (sim:Simulation) => ({project_id:sim.project_id, simulation_id:sim.simulation_id});
const simWrite = (sim:Simulation) => ({...simIds(sim),expected_revision:sim.expected_revision});
const solverScope = (session:string,sim:Simulation) => ({session,simulation:simWrite(sim),
  edit_seq:sim.edit_seq,draft_ref:sim.draft_ref});

export const api = {
  frame: (epoch:string) => call<void>('frame_ready',{epoch,ready:true}),
  choose: (purpose:'workspace'|'result_file'|'result_directory'|'dataset'|'mechanism'|SolverPurpose, session?:string) =>
    call<Resource|null>('choose_resource',{purpose,session}),
  connect: (resource?:string) =>
    call<{session:string;workspace_id:string;snapshot:Snapshot;trusted_ack:string|null}>('connect_workspace',{resource}),
  openProject: (session:string,project_id:string,cursor:string|null=null) =>
    call<ProjectPage>('open_project',{session,project_id,cursor}),
  createProject: (session:string,name:string) => call<ProjectReceipt>('create_project',{session,intent:key(),name}),
  createSimulation: (session:string,project:Project,name:string,copy:string|null) =>
    call<ProjectReceipt>('create_simulation',{session,intent:key(),project:projectVersion(project),name,copy}),
  configureDraft: (session:string,project_id:string,simulation_id:string,expected_revision:number,
      edit_seq:number,datasets:string[],mechanisms:string[]) =>
    call<Simulation>('configure_draft',{session,intent:key(),project_id,simulation_id,expected_revision,edit_seq,datasets,mechanisms}),
  previewArchive: (session:string,project:Project,scope:SaveScope) =>
    call<ArchivePreview>('preview_archive',{session,project:projectVersion(project),...scope}),
  saveAs: (session:string,project:Project,name:string,scope:SaveScope) =>
    call<ProjectReceipt>('save_as_project',{session,intent:key(),project:projectVersion(project),name,...scope}),
  exportArchive: (session:string,project:Project,simulation_id:string|null,filename:string,scope:SaveScope) =>
    call<{archive:string}>('export_project',{session,intent:key(),project:projectVersion(project),simulation_id,filename,...scope}),
  saveSettings: (session:string,project_id:string,simulation_id:string) =>
    call<{yaml:string}>('save_settings',{session,project_id,simulation_id}),
  snapshot: (session:string) => call<Snapshot>('workspace_snapshot',{session}),
  watch: (session:string,cursor:string|null) => call<string|null>('watch_events',{session,cursor}),
  ack: (session:string,epoch:string,seq:string) => call<void>('ack_events',{session,epoch,seq}),
  selection: (session:string,sim:Simulation,binding:SelectionBinding,cursor:string|null,mechanism_cursor:string|null) =>
    call<SelectionPage>('draft_selection_page',{session,...simIds(sim),binding,cursor,mechanism_cursor,limit:256}),
  summary: (session:string,sim:Simulation,cursor:string|null=null) =>
    call<ScopeSummary>('scope_summary',{session,...simIds(sim),scope_version:sim.scope_version,
      edit_seq:sim.edit_seq,draft_ref:sim.draft_ref,cursor}),
  scope: (session:string,sim:Simulation,parent_id:string,cursor:string|null,limit=256) =>
    call<Page<Node>>('scope_page',{session,...simIds(sim),scope_version:sim.scope_version,parent_id,cursor,limit}),
  gridSettings: (session:string,sim:Simulation) =>
    call<GridSettings>('grid_settings',{session,simulation:simWrite(sim),edit_seq:sim.edit_seq,draft_ref:sim.draft_ref}),
  gridPreview: (session:string,sim:Simulation,change:GridChange,cursor:string|null=null) =>
    call<GridPreview>('grid_preview',{scope:{session,simulation:simWrite(sim),edit_seq:sim.edit_seq,draft_ref:sim.draft_ref},
      change,cursor}),
  solverSettings: (session:string,sim:Simulation) => call<SolverSettings>('solver_settings',solverScope(session,sim)),
  solverBind: (session:string,choice:BindingChoice) => call<InstallationBinding>('solver_bind',{session,choice}),
  solverDoctor: (session:string,sim:Simulation,backend:Backend,version?:string) =>
    call<SolverDoctor>('solver_doctor',{scope:solverScope(session,sim),backend,version}),
  solverPreview: (session:string,sim:Simulation,preview:PreviewRequest) =>
    call<SolverPreview>('solver_preview',{scope:solverScope(session,sim),...preview}),
  apply: (session:string,sim:Simulation,edit_seq:number,rows:RowRef[],mechanism_ids:string[],grid_change?:GridChange,
      solver_change?:SolverChange) =>
    call<Simulation>('apply_draft',{session,intent:key(),simulation:simWrite(sim),edit_seq,base_ref:sim.draft_ref,
      rows,mechanism_ids,grid_change,solver_change}),
  check: (session:string,sim:Simulation,edit_seq:number) =>
    call<PlanHead>('check_plan',{session,intent:key(),simulation:simWrite(sim),edit_seq}),
  tasks: (session:string,plan:PlanKey,cursor:string|null=null) =>
    call<Page<Task>&{binding:PlanKey}>('plan_page',{session,plan,cursor,limit:100}),
  start: (session:string,plan:PlanKey,edit_seq:number,intent:string) =>
    call<Attempt>('start_run',{session,intent,plan,edit_seq}),
  cancel: (session:string,a:Attempt,intent:string) =>
    call('cancel_attempt',{session,intent,run_id:a.run_id,attempt_id:a.attempt_id}),
  skip: (session:string,a:Attempt,task_id:string,case_id:string) =>
    call('skip_task',{session,intent:key(),run_id:a.run_id,attempt_id:a.attempt_id,task_id,case_id}),
  save: (session:string,sim:Simulation,attachment_additions:ResultRef[]) =>
    call('save_project',{session,intent:key(),...simIds(sim),expected_revision:sim.logical_revision,
      draft_ref:sim.draft_ref,attachment_additions:attachment_additions.map(ref),confirmed_removed:[]}),
  open: (session:string,handle:string) => call<ResultHead>('open_result',{session,intent:key(),source:{kind:'selection',handle}}),
  openAttempt: (session:string,attempt:Attempt) =>
    call<ResultHead>('open_result',{session,intent:key(),source:{kind:'attempt',project_id:attempt.project_id,
      simulation_id:attempt.simulation_id,plan_id:attempt.plan_id,run_id:attempt.run_id,attempt_id:attempt.attempt_id}}),
  slice: (session:string,result:ResultRef,plot_version:number,series_ids:string[]|null=null,
          window:[number,number]|null=null,pixel_width=800,offset=0,full_rows=false) =>
    call<Slice>('result_slice',{session,result:ref(result),plot_version,series_ids,window,pixel_width,offset,full_rows}),
  score: (session:string,result:ResultRef) => call<ResultHead>('score_result',{session,intent:key(),result:ref(result)}),
  redraw: (session:string,result:ResultRef) => call<ResultHead>('redraw_result',{session,intent:key(),result:ref(result)}),
  compare: (session:string,result:ResultRef,other:ResultRef) =>
    call<Page<Record<string,unknown>>>('compare_results',{session,result:ref(result),other:ref(other),cursor:null,limit:100}),
  event: (fn:(frame:Frame<{item:JournalItem}>)=>void) => listen<Frame<{item:JournalItem}>>('l2-workspace', e=>fn(e.payload)),
  link: (fn:(frame:Frame<{state:string;fault:Fault|null}>)=>void) => listen<Frame<{state:string;fault:Fault|null}>>('l2-link', e=>fn(e.payload)),
  reset: (fn:(frame:Frame<{reason:string}>)=>void) => listen<Frame<{reason:string}>>('l2-reset', e=>fn(e.payload)),
  theme: (fn:(frame:ThemeFrame)=>void) => listen<ThemeFrame>('host-theme',e=>fn(e.payload)),
};
export {rowKey} from '../scope/paste';
export const shortId = (s?:string|null) => s?.slice(0,8) || '—';
export const paint = () => new Promise<void>(resolve=>requestAnimationFrame(()=>requestAnimationFrame(()=>resolve())));
export function wasFault(value:unknown):Fault {
  return typeof value === 'object' && value !== null && 'code' in value
    ? value as Fault : {code:'HostError',reason:String(value)};
}
