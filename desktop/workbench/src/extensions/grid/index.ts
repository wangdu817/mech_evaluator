import type {Simulation} from '../../bridge/client';

export interface GridExtensionContext {
  readonly simulation:Simulation;
  readonly editSequence:number;
  readonly editable:boolean;
}
export type GridExtensionSlot = Readonly<{
  id:'local-grid';
  status:'reserved';
  context:GridExtensionContext;
}>;
