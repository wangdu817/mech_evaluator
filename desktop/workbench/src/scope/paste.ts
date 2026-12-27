import type {RowRef} from '../bridge/client';

export function previewPaste(text:string, rows:readonly RowRef[]) {
  if(text.length>1024*1024)return {matches:[],rejected:['剪贴板超过 1 MiB']};
  const keys=new Map(rows.map(row=>[rowKey(row),row]));
  const matches=new Map<string,RowRef>();
  const rejected:string[]=[];
  for(const part of text.split(/\r?\n/)){
    const line=part.trim();
    if(!line)continue;
    const row=keys.get(line);
    if(row)matches.set(line,row);
    else if(rejected.length<20)rejected.push(line.slice(0,140));
  }
  return {matches:[...matches.values()],rejected};
}
export const rowKey = (row:RowRef) => JSON.stringify([row.input_id,row.sha256,row.group_id,row.point_index]);
