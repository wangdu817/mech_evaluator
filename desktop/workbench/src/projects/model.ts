import type {Page,Project,Simulation} from '../bridge/client';

export type SavedSimulation = {
  simulation_id:string;
  name:string;
  revision:number;
  draft:unknown;
};
export type ProjectPage = Page<SavedSimulation> & {
  project_id:string;
  name:string;
  revision:string;
  read_only:boolean;
  active_simulation_id:string|null;
};
export type ProjectView = Project & {
  simulations:SavedSimulation[];
  read_only:boolean;
  active_simulation_id:string|null;
};
export type ProjectReceipt = Pick<Project,'project_id'|'logical_revision'> & {simulation_id?:string|null};
export type ArchiveMode = 'inputs_and_simulations_only'|'all'|'selected';
export type SaveScope = {mode:ArchiveMode;selected:string[]};
export type ArchivePreview = {
  project_id:string;
  revision:string;
  attachments:string[];
  file_count:number;
  estimated_bytes:number;
};
export type SimulationChoice = SavedSimulation & {live?:Simulation};

export async function collectProject(first:ProjectPage, next:(cursor:string)=>Promise<ProjectPage>):Promise<ProjectView> {
  const simulations=[...first.items];
  const seen=new Set<string>();
  let cursor=first.next_cursor;
  while(cursor){
    if(seen.has(cursor))throw {code:'InvalidServiceReply',reason:'项目分页游标重复'};
    seen.add(cursor);
    const page=await next(cursor);
    if(page.project_id!==first.project_id||page.revision!==first.revision||page.total!==first.total)
      throw {code:'RevisionConflict',reason:'读取期间项目修订变化，请刷新并审阅'};
    simulations.push(...page.items);
    cursor=page.next_cursor;
  }
  if(simulations.length!==first.total||new Set(simulations.map(item=>item.simulation_id)).size!==simulations.length)
    throw {code:'InvalidServiceReply',reason:'项目中的模拟标识或计数无效'};
  return {project_id:first.project_id,name:first.name,logical_revision:first.revision,latest_revision:first.revision,
    read_only:first.read_only,simulations,active_simulation_id:first.active_simulation_id};
}

export function mergeSimulations(project:ProjectView|null, current:readonly Simulation[]):SimulationChoice[] {
  const options=new Map(project?.simulations.map(item=>[item.simulation_id,item])??[]);
  for(const live of current){
    if(live.project_id!==project?.project_id)continue;
    const saved=options.get(live.simulation_id);
    options.set(live.simulation_id,{...saved,simulation_id:live.simulation_id,
      name:saved?.name??live.simulation_id,revision:saved?.revision??live.expected_revision,draft:saved?.draft??null,live} as SimulationChoice);
  }
  return [...options.values()];
}

export function recentProjects(current:readonly Project[], project:Project):Project[] {
  return [project,...current.filter(item=>item.project_id!==project.project_id)].slice(0,12);
}
