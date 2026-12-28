import {strict as assert} from 'node:assert';
import {test} from 'node:test';
import {executionReducer,mayStart} from '../src/state/execution';
import {collectProject,recentProjects,type ProjectPage} from '../src/projects/model';
import {previewCurrent} from '../src/extensions/grid';
import {previewPaste,rowKey} from '../src/scope/paste';
import type {Attempt,PlanHead} from '../src/bridge/client';

const totals={T:1,H:0,F:0,B:0,Q:1};
const head:PlanHead={plan_id:'a',config_digest:'digest',simulation_id:'b',edit_seq:4,expected_revision:3,
  logical_revision:'r000003',totals,task_count:1};
const plan={head,key:{...head,project_id:'p'},binding:'workspace/p/b/r3/e4'};
const attempt:Attempt={project_id:'p',simulation_id:'b',plan_id:'a',run_id:'run',attempt_id:'attempt',
  phase:'running',totals,submitted:1,committed:0,reason:null,log_ref:null,result_generation:null};
test('an old B generation cannot submit while A remains confirmed',()=>{
  const before=executionReducer(null,{type:'confirm',plan});
  assert.equal(mayStart(before,plan.binding,4,false),true);
  assert.equal(mayStart(before,'workspace/p/c/r3/e4',4,false),false);
  assert.equal(mayStart(before,plan.binding,5,true),false);
  assert.equal(before?.plan,plan);
});
test('run receipts must match the confirmed plan and later updates match the exact attempt',()=>{
  const confirmed=executionReducer(null,{type:'confirm',plan});
  assert.equal(executionReducer(confirmed,{type:'accepted',planId:'a',attempt:{...attempt,project_id:'another'}}),confirmed);
  const running=executionReducer(confirmed,{type:'accepted',planId:'a',attempt});
  assert.equal(mayStart(running,plan.binding,4,false),false);
  assert.equal(executionReducer(running,{type:'update',attempt:{...attempt,attempt_id:'other'}}),running);
  assert.equal(executionReducer(running,{type:'update',attempt:{...attempt,phase:'completed'}})?.attempt?.phase,'completed');
});
const page:ProjectPage={project_id:'p',name:'project',revision:'r1',read_only:false,active_simulation_id:'s',
  items:[{simulation_id:'s',name:'Baseline',revision:1,draft:null}],next_cursor:null,total:1};
test('project pagination refuses a mismatched revision and recent entries retain identity',async()=>{
  const result=await collectProject(page,async()=>{throw new Error('Unexpected request');});
  assert.equal(result.simulations[0].name,'Baseline');
  await assert.rejects(collectProject({...page,next_cursor:'next'},async()=>({...page,revision:'r2'})),{code:'RevisionConflict'});
  assert.deepEqual(recentProjects([result],{...result,logical_revision:'r2'}).map(entry=>entry.logical_revision),['r2']);
});
test('paste matches only exact visible physical row identities and removes duplicates',()=>{
  const row={input_id:'i',sha256:'hash',group_id:'g',point_index:0};
  const other={...row,group_id:'other'};
  const result=previewPaste([rowKey(row),rowKey(row),rowKey(other)].join('\n'),[row]);
  assert.deepEqual(result.matches,[row]);assert.deepEqual(result.rejected,[rowKey(other)]);
});

test('grid preview is bound to the applied draft and the exact pending change',()=>{
  const draft={draft_ref:'baseline-A',edit_seq:4};
  assert.equal(previewCurrent(draft,draft,'local-max-gap-200','local-max-gap-200'),true);
  assert.equal(previewCurrent(draft,draft,'local-max-gap-200','local-max-gap-100'),false);
  assert.equal(previewCurrent(draft,{...draft,draft_ref:'baseline-B'},'local','local'),false);
  assert.equal(previewCurrent(draft,{...draft,edit_seq:5},'local','local'),false);
  const confirmed=executionReducer(null,{type:'confirm',plan});
  assert.equal(mayStart(confirmed,plan.binding,4,true),false);
  assert.equal(mayStart(confirmed,plan.binding,5,false),false);
  assert.equal(confirmed?.plan,plan);
});
