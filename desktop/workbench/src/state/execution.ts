import type {Attempt,PlanHead,PlanKey} from '../bridge/client';

export type FrozenPlan = {head:PlanHead;key:PlanKey;binding:string};
export type Execution = {plan:FrozenPlan;attempt?:Attempt};
export type ExecutionAction =
  | {type:'confirm';plan:FrozenPlan}
  | {type:'accepted';planId:string;attempt:Attempt}
  | {type:'update';attempt:Attempt};

export function executionReducer(state:Execution|null, action:ExecutionAction):Execution|null {
  if(action.type==='confirm')return {plan:action.plan};
  if(!state||state.plan.key.plan_id!==action.attempt.plan_id||
      state.plan.key.project_id!==action.attempt.project_id||
      state.plan.key.simulation_id!==action.attempt.simulation_id)return state;
  if(action.type==='accepted'){
    if(action.planId!==state.plan.key.plan_id||state.attempt)return state;
    return {...state,attempt:action.attempt};
  }
  if(state.attempt?.attempt_id!==action.attempt.attempt_id||state.attempt.run_id!==action.attempt.run_id)return state;
  return {...state,attempt:action.attempt};
}

export function mayStart(execution:Execution|null,binding:string,sequence:number,dirty:boolean):execution is Execution {
  return !!execution&&!execution.attempt&&!dirty&&execution.plan.binding===binding&&execution.plan.head.edit_seq===sequence;
}
