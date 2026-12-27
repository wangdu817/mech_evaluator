import {api,rowKey,type Node,type RowRef,type ScopeProjection,type Simulation,type SummaryNode} from '../bridge/client';

export async function restoreSelection(session:string,sim:Simulation,signal:AbortSignal) {
  const binding={edit_seq:sim.edit_seq,draft_ref:sim.draft_ref,scope_version:sim.scope_version,project_revision:sim.logical_revision};
  const rows=new Map<string,RowRef>();
  const mechanisms:string[]=[];
  let cursor:string|null=null, mechanismCursor:string|null=null, first=true, known=false;
  do {
    signal.throwIfAborted();
    const page=await api.selection(session,sim,binding,cursor,mechanismCursor);
    signal.throwIfAborted();
    if(page.project_id!==sim.project_id || page.simulation_id!==sim.simulation_id ||
       page.project_revision!==sim.logical_revision || page.edit_seq!==sim.edit_seq || page.scope_version!==sim.scope_version || page.draft_ref!==sim.draft_ref) {
      throw {code:'SnapshotRequired',reason:'选集代已更新'};
    }
    if(first||cursor){if(rows.size!==page.offset)throw {code:'SnapshotRequired',reason:'选集行分页不连续'};page.rows.forEach(r=>rows.set(rowKey(r),r));}
    if(first||mechanismCursor){if(mechanisms.length!==page.mechanism_offset)throw {code:'SnapshotRequired',reason:'机理分页不连续'};mechanisms.push(...page.mechanisms);}
    known=page.selection_known;
    cursor=first||cursor?page.next_cursor:null;
    mechanismCursor=first||mechanismCursor?page.mechanism_next_cursor:null;
    first=false;
  } while(cursor||mechanismCursor);
  return {rows,mechanisms,known};
}

export async function loadScopeViewport(session:string,sim:Simulation,signal:AbortSignal){
  const summary=await api.summary(session,sim);
  signal.throwIfAborted();
  const ancestors:SummaryNode[]=[...summary.nodes];
  let cursor=summary.next_cursor;
  const seenCursors=new Set<string>();
  while(cursor){
    if(seenCursors.has(cursor))throw {code:'SnapshotRequired',reason:'范围摘要游标重复'};
    seenCursors.add(cursor);
    const next=await api.summary(session,sim,cursor);
    signal.throwIfAborted();
    if(next.node_count!==summary.node_count || next.first_parent_id!==summary.first_parent_id ||
       next.selection_state!==summary.selection_state)throw {code:'SnapshotRequired',reason:'范围摘要版本不一致'};
    ancestors.push(...next.nodes);
    cursor=next.next_cursor;
  }
  const [root,...branches]=ancestors;
  if(root?.kind!=='root'||root.id!=='root'||ancestors.length!==summary.node_count)
    throw {code:'SnapshotRequired',reason:'范围摘要树不完整'};
  const nodes=new Map<string,Node>(),children=new Map<string,string[]>(),parent=new Map<string,string>();
  const counts=new Map<string,{n:number;s:number}>();
  for(const {id,parent_id,kind,label,child_count,total,selected} of branches){
    if(!parent_id||(parent_id!=='root'&&!nodes.has(parent_id))||nodes.has(id)||kind==='root')
      throw {code:'SnapshotRequired',reason:'范围摘要树关系不一致'};
    const node:Node={id,kind,label,child_count,row:null,coordinate_si:null,scan_name:null,fixed_si:[],issues:[],property_ids:[]};
    nodes.set(id,node);parent.set(id,parent_id);
    const items=children.get(parent_id)??[];
    items.push(id);children.set(parent_id,items);
    counts.set(id,{n:total,s:selected??0});
  }
  let leaves:Node[]=[];
  const rows=new Map<string,RowRef>();
  const first=summary.first_parent_id;
  if(first){
    if(nodes.get(first)?.kind!=='physical')throw {code:'SnapshotRequired',reason:'首组不是物理工况'};
    const page=await api.scope(session,sim,first,null,32);
    signal.throwIfAborted();
    if(page.total!==counts.get(first)?.n || page.items.length!==Math.min(32,page.total))
      throw {code:'SnapshotRequired',reason:'首组工况页计数不一致'};
    leaves=page.items;
    const selected=new Set(summary.viewport_selected_ids??[]);
    for(const leaf of leaves){
      if(!leaf.row||leaf.kind!=='row'||nodes.has(leaf.id))throw {code:'SnapshotRequired',reason:'首组工况行无效'};
      nodes.set(leaf.id,leaf);parent.set(leaf.id,first);
      if(selected.delete(leaf.id))rows.set(rowKey(leaf.row),leaf.row);
    }
    if(selected.size)throw {code:'SnapshotRequired',reason:'首组勾选身份不一致'};
    children.set(first,leaves.map(row=>row.id));
  }
  const scope:ScopeProjection={nodes,children,parent,leaves,roots:children.get('root')??[],
    preview:{counts,total:root.total,selected:root.selected}};
  return {scope,rows,known:summary.selection_state==='known'};
}

export async function loadScope(session:string,sim:Simulation,signal:AbortSignal):Promise<ScopeProjection>{
  const nodes=new Map<string,Node>(),children=new Map<string,string[]>(),parent=new Map<string,string>(),leaves:Node[]=[];
  async function visit(parentId:string){
    let cursor:string|null=null;
    const descendants:Node[]=[];
    do {
      signal.throwIfAborted();
      const page=await api.scope(session,sim,parentId,cursor);
      signal.throwIfAborted();
      descendants.push(...page.items);
      cursor=page.next_cursor;
    }while(cursor);
    children.set(parentId,descendants.map(n=>n.id));
    for(const node of descendants){
      nodes.set(node.id,node);parent.set(node.id,parentId);
      if(node.row)leaves.push(node);
      if(node.child_count)await visit(node.id);
    }
  }
  await visit('root');
  return {nodes,children,parent,leaves,roots:children.get('root')??[]};
}
