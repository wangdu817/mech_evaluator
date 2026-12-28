export type GridMode = 'none'|'legacy'|'count'|'step'|'local';
export type GridOptions = {
  enabled?:boolean; mode?:GridMode; points?:number; step?:number; steps?:Record<string,number>;
  extra_per_point?:number; radius_fraction?:number; max_extra_per_group?:number;
  max_gap?:number|Record<string,number|null>|null;
};
export type GridChange = { mechanism_id:string|null; options:GridOptions|null };
export type GridSettings = {
  schema_version:1; draft_ref:string; edit_seq:number; global_grid:GridOptions;
  mechanisms:{ id:string; grid:GridOptions|null }[];
};
export type GridCounts = Record<'T'|'H'|'F'|'B'|'Q',number>;
export type GridGroup = {
  mechanism_id:string; experiment_id:string; dataset:string; group_id:string; scan:string;
  mode:GridMode|'off'; selected_rows:number; points_before:number; points_after:number; added:number;
  totals:GridCounts;
  audit:null|{status:'reported'|'unavailable'; physical_groups:number; anchors:number; budget:number;
    unused_budget:number; emitted:number; reasons:Record<string,number>; messages:string[];
    rounds:{round:number;generated:number;deduped:number;kept:number}[]};
};
export type GridPreview = {
  schema_version:1; draft_ref:string; edit_seq:number; version:string; cache_policy:'shared_exact';
  before:GridCounts; after:GridCounts; delta_q:number; required_observations:number;
  membership:{added:number;removed:number;action_changed:number};
  items:{before:GridGroup|null;after:GridGroup|null}[]; total:number; next_cursor:string|null;
};
export function previewCurrent(
  response:Pick<GridPreview,'draft_ref'|'edit_seq'>,
  scope:{draft_ref:string;edit_seq:number}, requestKey:string, visibleKey:string,
):boolean {
  return response.draft_ref===scope.draft_ref && response.edit_seq===scope.edit_seq && requestKey===visibleKey;
}
