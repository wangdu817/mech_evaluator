import type {Simulation} from '../../bridge/client';

export interface SolverExtensionContext {
  readonly simulation:Simulation;
  readonly projectRevision:string;
  readonly executionActive:boolean;
}
export type SolverExtensionSlot = Readonly<{
  id:'solver-configuration';
  status:'reserved';
  context:SolverExtensionContext;
}>;
