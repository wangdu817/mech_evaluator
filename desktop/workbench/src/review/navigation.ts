import {rowKey,type JournalItem,type ScopeProjection,type Task} from '../bridge/client';

export function locateTask(event:JournalItem,tasks:readonly Task[],scope:ScopeProjection|null) {
  const task=tasks.find(item=>event.task_id?item.task_id===event.task_id:item.case_id===event.case_id);
  if(task&&scope){
    const keys=new Set(task.source_rows.map(rowKey));
    const row=scope.leaves.find(item=>item.row&&keys.has(rowKey(item.row)));
    if(row)return {kind:'row' as const,id:row.id,label:row.label};
  }
  return {kind:'log' as const,id:event.seq,label:event.log_ref??event.code};
}
