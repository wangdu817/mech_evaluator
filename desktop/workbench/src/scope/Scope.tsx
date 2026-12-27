import React,{useEffect,useLayoutEffect,useMemo,useRef,useState} from 'react';
import {rowKey,type Node,type RowRef,type ScopeProjection} from '../bridge/client';

import {Modal} from '../review/Plot';
import {previewPaste} from './paste';

const ROW=28;
type Props={scope:ScopeProjection|null; selection:ReadonlyMap<string,RowRef>; known:boolean;
  onEdit:(selection:Map<string,RowRef>)=>void; disabled:boolean; loading:boolean};
const setKeys=(selected:ReadonlyMap<string,RowRef>, rows:readonly Node[], checked:boolean)=>{
  const next=new Map(selected);
  for(const item of rows)if(item.row){const key=rowKey(item.row);if(checked)next.set(key,item.row);else next.delete(key);}
  return next;
};
function Check({value, label, onToggle, disabled, tabIndex=-1}:{value:boolean|'mixed';label:string;onToggle:()=>void;disabled?:boolean;tabIndex?:number}){
  const ref=useRef<HTMLInputElement>(null);
  useLayoutEffect(()=>{if(ref.current)ref.current.indeterminate=value==='mixed';},[value]);
  return <input type="checkbox" ref={ref} checked={value===true} aria-label={label} aria-checked={value}
    onChange={onToggle} disabled={disabled} tabIndex={tabIndex}/>;
}

function TreeLeafRange({rows,selection,known,disabled,onChoose,onLocate}:{rows:Node[];selection:ReadonlyMap<string,RowRef>;
  known:boolean;disabled:boolean;onChoose:(node:Node)=>void;onLocate:(id:string)=>void}){
  const scroll=useRef<HTMLDivElement>(null);
  const [top,setTop]=useState(0),[active,setActive]=useState(0);
  const height=Math.min(8,rows.length)*ROW;
  const start=Math.max(0,Math.floor(top/ROW)-4),end=Math.min(rows.length,Math.ceil((top+height)/ROW)+4);
  const node=rows[active]??rows[0];
  const focus=(index:number)=>{
    const el=scroll.current!;
    setActive(index);
    if(index*ROW<el.scrollTop)el.scrollTop=index*ROW;
    if((index+1)*ROW>el.scrollTop+height)el.scrollTop=(index+1)*ROW-height;
  };
  const onKey=(event:React.KeyboardEvent)=>{
    if(!node)return;
    if(event.key==='ArrowDown')focus(Math.min(active+1,rows.length-1));
    else if(event.key==='ArrowUp')focus(Math.max(active-1,0));
    else if(event.key==='Home')focus(0);
    else if(event.key==='End')focus(rows.length-1);
    else if(event.key==='Enter')onLocate(node.id);
    else if(event.key===' '&&!disabled&&known)onChoose(node);
    else return;
    event.stopPropagation();event.preventDefault();
  };
  return <div className="tree-leaves" role="group" aria-label="原始行" ref={scroll} tabIndex={0} style={{height}}
     onKeyDown={onKey} onScroll={e=>setTop(e.currentTarget.scrollTop)}>
    <div role="presentation" style={{height:rows.length*ROW,position:'relative'}}>
      {rows.slice(start,end).map((leaf,offset)=>{
        const row=leaf.row!;
        const checked=known&&selection.has(rowKey(row));
        return <div role="treeitem" aria-level={4} aria-checked={known?checked:undefined} key={leaf.id}
          className={'node tree-leaf '+(active===offset+start?'focus-node':'')} style={{top:(offset+start)*ROW}}
          onClick={e=>{e.stopPropagation();focus(offset+start);scroll.current?.focus();}}>
          <Check value={checked} label={'勾选原始行 '+row.point_index} disabled={disabled||!known} onToggle={()=>onChoose(leaf)}/>
          <button className="flat" tabIndex={-1} onClick={()=>onLocate(leaf.id)}>原始行 {row.point_index}</button>
          <small>{checked?'已选':'未选'}</small>
        </div>;
      })}
    </div>
  </div>;
}

type TreeProps=Props & {visible:ReadonlySet<string>;focusRow:(key:string)=>void};
export function ScopeTree({scope,selection,known,onEdit,disabled,loading,visible,focusRow}:TreeProps){
  const [collapsed,collapse]=useState(new Set<string>());
  const [active,setActive]=useState<string|null>(null);
  const tree=useRef<HTMLDivElement>(null);
  const nodes=useMemo(()=>{
    const list:{id:string;level:number}[]=[];
    if(!scope)return list;
    function add(ids:string[],level:number){
      for(const id of ids){
        const node=scope!.nodes.get(id)!;
        list.push({id,level});
        if(node.kind==='physical'||collapsed.has(id))continue;
        add(scope!.children.get(id)??[],level+1);
      }
    }
    add(scope.roots,1);
    return list;
  },[scope,collapsed]);
  function descendants(id:string):Node[]{
    const branch=scope?.nodes.get(id);
    if(!scope||!branch)return [];
    if(branch.row)return [branch];
    return (scope.children.get(id)??[]).flatMap(descendants);
  }
  const counts=useMemo(()=>{
    if(scope?.preview)return scope.preview.counts;
    const result=new Map<string,{n:number;s:number}>();
    for(const leaf of scope?.leaves??[]){
      const selected=leaf.row&&selection.has(rowKey(leaf.row))?1:0;
      let item:string|undefined=leaf.id;
      while(item&&item!=='root'){
        const count=result.get(item)??{n:0,s:0};count.n++;count.s+=selected;result.set(item,count);
        item=scope!.parent.get(item);
      }
    }
    return result;
  },[scope,selection]);
  const [extra,setExtra]=useState<string|null>(null);
  const activeNode=nodes.some(x=>x.id===active)?active:nodes[0]?.id;
  function toggleCollapsed(id:string){const next=new Set(collapsed);if(next.has(id))next.delete(id);else next.add(id);collapse(next);}
  function checked(id:string){
    const value=counts.get(id);
    return !value?.s ? false : value.s===value.n ? true : 'mixed';
  }
  function choose(id:string){
    if(disabled||!known)return;
    const rows=descendants(id);
    const hidden=rows.filter(r=>!visible.has(r.id)).length;
    if(hidden&&!window.confirm('此分支含 '+hidden+' 个筛选隐藏行。更新全部后代的勾选？'))return;
    onEdit(setKeys(selection,rows,checked(id)!==true));
  }
  function keyDown(event:React.KeyboardEvent<HTMLDivElement>){
    if(!activeNode||!scope)return;
    const pos=nodes.findIndex(x=>x.id===activeNode),node=scope.nodes.get(activeNode)!;
    if(event.key==='ArrowDown'||event.key==='ArrowUp'){
      const offset=event.key==='ArrowDown'?1:-1;
      setActive(nodes[Math.max(0,Math.min(nodes.length-1,pos+offset))]?.id??null);
    }else if(event.key==='ArrowRight'){
      if(node.kind==='physical'){
        const first=scope.children.get(node.id)?.[0];if(first){setExtra(node.id);focusRow(first);}
      }else if(collapsed.has(node.id))toggleCollapsed(node.id);
      else {const first=scope.children.get(node.id)?.[0];if(first)setActive(first);}
    }else if(event.key==='ArrowLeft'){
      if(node.kind!=='physical'&&!collapsed.has(node.id))toggleCollapsed(node.id);
      else {const upper=scope.parent.get(node.id);if(upper&&upper!=='root')setActive(upper);}
    }else if(event.key===' '){choose(node.id);}
    else if(event.key==='Enter'){
      const first=descendants(node.id)[0];if(first){setExtra(node.id);focusRow(first.id);}
    }else if(event.key==='Escape'){setExtra(null);}
    else return;
    event.preventDefault();
  }
  return <div className="scope-tree" role="tree" tabIndex={0} aria-label={loading?'四层工况树 · 加载中':'四层工况树 · 工况已加载'}
      aria-activedescendant={activeNode? 'tree-'+activeNode:undefined} ref={tree} onKeyDown={keyDown}>
    {loading&&<p className="muted">读取冻结范围…</p>}
    {nodes.map(({id,level})=>{
      const node=scope!.nodes.get(id)!;
      const count=counts.get(id);
      const expanded=node.kind==='physical' ? extra===id : !collapsed.has(id);
      const label=node.kind==='physical'? (node.scan_name==='temperature'?'温度扫描':node.label)+' · '+(count?.n??0)+' 行' : node.label;
      const current=extra===id?descendants(id):[];
      return <React.Fragment key={id}><div id={'tree-'+id} role="treeitem" aria-level={level}
        aria-checked={known?checked(id):undefined} aria-expanded={node.child_count?expanded:undefined}
        className={'node '+(id===activeNode?'focus-node':'')} style={{paddingInlineStart:6+(level-1)*16}}
        onClick={()=>{setActive(id);tree.current?.focus();}}>
        <button className="flat disclosure" tabIndex={-1} aria-label={expanded?'折叠':'展开'} onClick={()=>{
          if(node.kind==='physical')setExtra(extra===id?null:id);else toggleCollapsed(id);}}>{node.child_count?(expanded?'▾':'▸'):'·'}</button>
        <Check value={known?checked(id):false} disabled={disabled||!known||!count?.n} label={'勾选 '+label} onToggle={()=>choose(id)} />
        <span className="node-label">{label}</span><small>{known?count?.s??0:'—'}/{count?.n??0}</small>
      </div>
      {current.length>0&&<TreeLeafRange rows={current} selection={selection} known={known} disabled={disabled}
        onChoose={leaf=>onEdit(setKeys(selection,[leaf],!selection.has(rowKey(leaf.row!))))} onLocate={focusRow}/>}
      </React.Fragment>;
    })}
  </div>;
}

type GridProps=Props & {simulation:string;filter:string; setFilter:(filter:string)=>void; onFiltered:(visible:Set<string>)=>void;
  reveal:{id:string; serial:number}|null; onApply:()=>void; onDiscard:()=>void};

export function ScopeGrid({simulation,scope,selection,known,onEdit,disabled,filter,setFilter,onFiltered,reveal,onApply,onDiscard,loading}:GridProps){
  const scroll=useRef<HTMLDivElement>(null);
  const input=useRef<HTMLInputElement>(null);
  const worker=useRef<Worker|null>(null);
  const serial=useRef(0);
  const index=useMemo(()=>scope?.leaves.map(n=>({key:n.id,text:[
    n.row?.point_index,n.row?.group_id,n.scan_name,n.coordinate_si,...n.property_ids,...n.issues
  ].join(' ').toLocaleLowerCase()}))??[],[scope]);
  const [filteredKeys,setKeysVisible]=useState<{serial:number;ids:string[]}>({serial:0,ids:[]});
  const [pending,setPending]=useState(false);
  const keys=useMemo(()=>filter?filteredKeys.ids:index.map(row=>row.key),[filter,filteredKeys,index]);
  const [offset,setOffset]=useState(0);
  const [height,setHeight]=useState(360);
  const [focus,setFocus]=useState<string|null>(null);
  const [col,setCol]=useState(0);
  const [paste,setPaste]=useState<ReturnType<typeof previewPaste>|null>(null);
  const anchor=useRef<string|null>(null);
  const lastVisibleAnchor=useRef<string|null>(null);
  const frame=useRef(0);
  useEffect(()=>{
    const w=new Worker('filter-worker.js',{name:'scope-filter'});worker.current=w;
    w.onmessage=({data}:{data:{serial:number;ids:string[]}})=>{
      if(data.serial!==serial.current)return;
      setKeysVisible(data);setPending(false);onFiltered(new Set(data.ids));
    };
    return ()=>{w.terminate();worker.current=null;};
  },[onFiltered]);
  const published=useRef<typeof index|null>(null);
  useLayoutEffect(()=>{
    const changed=published.current!==index;
    published.current=index;
    setPending(!!filter);
    worker.current?.postMessage({...(changed?{index}:{}),query:filter,serial:++serial.current});
  },[index,filter]);
  useEffect(()=>{
    // Publish the initial index after creating the worker.
    worker.current?.postMessage({index,query:filter,serial:++serial.current});
  },[]);
  useLayoutEffect(()=>{
    const viewport=scroll.current;
    if(!viewport)return;
    const observer=new ResizeObserver(()=>setHeight(viewport.clientHeight));
    observer.observe(viewport);return ()=>observer.disconnect();
  },[]);
  useLayoutEffect(()=>{
    if(!scroll.current||!keys.length)return;
    const id=focus&&keys.includes(focus)?focus:lastVisibleAnchor.current;
    if(id&&keys.includes(id))scroll.current.scrollTop=keys.indexOf(id)*ROW;
    else scroll.current.scrollTop=0;
    setOffset(scroll.current.scrollTop);
  },[keys]);
  useEffect(()=>{
    if(!reveal||!keys.includes(reveal.id)||!scroll.current)return;
    setFocus(reveal.id);scroll.current.scrollTop=keys.indexOf(reveal.id)*ROW;scroll.current.focus();
  },[reveal,keys]);
  const onScroll=()=>{
    if(frame.current)return;
    frame.current=requestAnimationFrame(()=>{frame.current=0;const next=scroll.current?.scrollTop??0;setOffset(next);
      lastVisibleAnchor.current=keys[Math.floor(next/ROW)]??null;});
  };
  const start=Math.max(0,Math.floor(offset/ROW)-10);
  const end=Math.min(keys.length,Math.ceil((offset+height)/ROW)+10);
  const actual=focus&&keys.includes(focus)?focus:keys[start];
  const hidden=useMemo(()=>{
    if(!scope)return 0;
    let n=selection.size;
    for(const id of keys){
      const row=scope.nodes.get(id)?.row;
      if(row&&selection.has(rowKey(row)))n--;
    }
    return Math.max(0,n);
  },[keys,scope,selection]);
  function choose(i:number, range=false, checked?:boolean){
    if(disabled||pending||!known||!scope)return;
    const id=keys[i],node=scope.nodes.get(id);
    if(!node?.row)return;
    const a=range?keys.indexOf(anchor.current??id):i;
    const rows=keys.slice(Math.min(a<0?i:a,i),Math.max(a<0?i:a,i)+1).map(k=>scope.nodes.get(k)!);
    onEdit(setKeys(selection,rows,checked??!selection.has(rowKey(node.row))));
    if(!range)anchor.current=id;
  }
  function selectFiltered(){
    if(disabled||pending||!known||!scope)return;
    onEdit(setKeys(selection,keys.map(id=>scope.nodes.get(id)!),true));
  }
  function keyDown(event:React.KeyboardEvent){
    if(!scope)return;
    if(event.ctrlKey&&event.key.toLowerCase()==='a'){event.preventDefault();selectFiltered();return;}
    if(event.ctrlKey&&event.key.toLowerCase()==='c'&&actual){
      const row=scope.nodes.get(actual)?.row;
      if(row){event.preventDefault();void navigator.clipboard.writeText(rowKey(row)).catch(()=>{});}
      return;
    }
    if(event.key==='Escape'){event.preventDefault();onDiscard();return;}
    if(event.key==='Enter'){event.preventDefault();onApply();return;}
    if(!actual)return;
    const pos=keys.indexOf(actual);
    if(event.key===' '){event.preventDefault();choose(pos,event.shiftKey);return;}
    if(['ArrowLeft','ArrowRight'].includes(event.key)){
      event.preventDefault();setCol(c=>Math.max(0,Math.min(4,c+(event.key==='ArrowLeft'?-1:1))));return;
    }
    const shift=({ArrowDown:1,ArrowUp:-1,PageDown:Math.floor(height/ROW),PageUp:-Math.floor(height/ROW)})[event.key];
    const index=event.key==='Home'?0:event.key==='End'?keys.length-1:shift===undefined?-1:Math.max(0,Math.min(keys.length-1,pos+shift));
    if(index<0)return;
    event.preventDefault();setFocus(keys[index]);
    if(event.shiftKey){if(!anchor.current)anchor.current=keys[pos];choose(index,true,true);}
    const viewport=scroll.current!;
    if(index*ROW<viewport.scrollTop)viewport.scrollTop=index*ROW;
    else if((index+2)*ROW>viewport.scrollTop+viewport.clientHeight)viewport.scrollTop=(index+2)*ROW-viewport.clientHeight;
  }
  const countText=loading
    ?(scope?.preview?'首屏 '+scope.leaves.length+' / '+scope.preview.total+' · 正在补齐工况':'正在读取工况')
    :pending?'正在筛选':keys.length+' 命中 · '+selection.size+' 已选 · 隐藏 '+hidden;
  return <section id="active-simulation-scope" className="grid-view" aria-label={'工况面板 '+simulation}>
    <div className="grid-tools">
      <label htmlFor="scope-filter">筛选工况</label>
      <input id="scope-filter" aria-label="筛选工况" ref={input} disabled={loading||!!scope?.preview}
        value={filter} onChange={e=>setFilter(e.target.value)} placeholder="组、原始行、温度或属性"/>
      <button onClick={selectFiltered} disabled={disabled||pending||!known}>全选筛选集</button>
      <button disabled={!filter||loading} onClick={()=>setFilter('')}>清筛选</button>
      <output id="scope-filter-count" aria-label={'工况筛选计数 '+countText} aria-live="polite">{countText}</output>
    </div>
    <div className="grid-scroll" role="grid" ref={scroll} tabIndex={0} aria-label="虚拟工况表"
      aria-rowcount={keys.length+1} aria-colcount={5} aria-activedescendant={actual&&keys.indexOf(actual)>=start&&keys.indexOf(actual)<end?'grid-'+actual+'-'+col:undefined}
      onScroll={onScroll} onKeyDown={keyDown} onPaste={event=>{
        if(disabled||pending||!known||!scope)return;
        event.preventDefault();
        const rows=keys.flatMap(id=>{const row=scope.nodes.get(id)?.row;return row?[row]:[];});
        setPaste(previewPaste(event.clipboardData.getData('text/plain'),rows));
      }}>
      <div className="grid-row grid-header" role="row" aria-rowindex={1}>
        {['勾选','原始行 / 组','扫描坐标','单位','属性 / 首因'].map(text=><span role="columnheader" key={text}>{text}</span>)}
      </div>
      <div style={{height:keys.length*ROW,position:'relative'}} role="presentation">
        {keys.slice(start,end).map((id,j)=>{
          const row=scope?.nodes.get(id);if(!row?.row)return null;
          const selected=selection.has(rowKey(row.row)),index=start+j;
          const attrs=(column:number)=>({id:'grid-'+id+'-'+column,role:'gridcell',className:actual===id&&col===column?'active-cell':undefined});
          return <div key={id} role="row" aria-rowindex={index+2} aria-selected={selected} className={'grid-row virtual '+(selected?'selected':'')}
            style={{top:index*ROW}} onClick={()=>{setFocus(id);scroll.current?.focus();}}>
            <span {...attrs(0)}><Check value={known&&selected} label={'勾选表行 '+row.row.point_index} disabled={disabled||!known} onToggle={()=>choose(index)}/></span>
            <span {...attrs(1)}>{row.row.point_index} · {row.row.group_id}{selected?' · 已选':''}</span>
            <span {...attrs(2)}>{row.coordinate_si?.toPrecision(6)??'—'}</span>
            <span {...attrs(3)}>{row.scan_name==='temperature'?'K':row.scan_name==='pressure'?'Pa':'—'}</span>
            <span {...attrs(4)} title={row.issues.join(' · ')}>{row.issues.length?'! '+row.issues[0]:row.property_ids.join(' · ')}</span>
          </div>;
        })}
      </div>
      {!keys.length&&<p className="muted grid-empty">{loading?'读取冻结工况…':'没有匹配行'}</p>}
    </div>
    {paste&&<Modal title="粘贴选择预览" onClose={()=>setPaste(null)}
      footer={<button className="primary" disabled={!paste.matches.length||disabled||pending} onClick={()=>{
        const next=new Map(selection);
        const allowed=new Set(keys.flatMap(id=>{
          const row=scope?.nodes.get(id)?.row;
          return row?[rowKey(row)]:[];
        }));
        for(const row of paste.matches){const key=rowKey(row);if(allowed.has(key))next.set(key,row);}
        onEdit(next);setPaste(null);
      }}>加入匹配行</button>}>
      <div className="simple-dialog"><p>{paste.matches.length} 个当前可见行可加入选择。</p>
        {paste.rejected.length>0&&<p>无法匹配的行（最多 20 条）</p>}
        <ul>{paste.rejected.map((line,index)=><li key={index}>{line}</li>)}</ul>
      </div>
    </Modal>}
  </section>;
}
