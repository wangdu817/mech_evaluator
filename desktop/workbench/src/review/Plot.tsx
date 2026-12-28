import React,{useEffect,useLayoutEffect,useMemo,useRef,useState} from 'react';
import {api,shortId,wasFault,type Fault,type ResultHead,type ResultPoint,type Series,type SeriesHead,type Slice} from '../bridge/client';

const palette=['var(--curve-1)','var(--curve-2)','var(--curve-3)','var(--curve-4)','var(--curve-5)','var(--curve-6)'];
const dashes=['','9 4','11 4 2 4','3 4','10 5 2 5','4 3 1 3'];
const role=(s:SeriesHead)=>String(s.identity.role);
const model=(s:SeriesHead)=>String(s.identity.model_instance_id);
const group=(s:SeriesHead)=>JSON.stringify([s.identity.experiment_id,s.identity.group_id,s.identity.physical_group]);
const groupLabel=(s:SeriesHead)=>String(s.identity.group_id||'工况');
const observation=(s:SeriesHead)=>String(s.identity.observation_series_id);
const species=(s:SeriesHead)=>String(s.identity.species??s.identity.quantity??'数值');
const criteria=(s:SeriesHead)=>JSON.stringify(s.identity.criterion);
const unique=<T,>(list:T[],by:(item:T)=>string)=>[...new Map(list.map(item=>[by(item),item])).values()];
function incompatibility(a:SeriesHead,b:SeriesHead):string|null{
  if(!a.scan||a.scan!==b.scan||!a.identity.quantity||a.identity.quantity!==b.identity.quantity||species(a)!==species(b))
    return '扫描量、物理量或物种不一致';
  if(!a.units.display_x||!a.units.display_y||a.units.display_x!==b.units.display_x||a.units.display_y!==b.units.display_y)
    return '显示单位缺失或不一致';
  for(const key of ['axis_transform','event_origin','quantity_basis','definition','normalization','instrument']){
    if(JSON.stringify(a.identity[key])!==JSON.stringify(b.identity[key]))return '轴变换、事件原点或量基准不一致';
  }
  if(a.identity.quantity==='composition'&&a.scan==='temperature')return null;
  if(a.identity.quantity==='ignition delay'&&a.scan==='temperature'&&a.identity.criterion&&
    criteria(a)!=='{}'&&criteria(a)===criteria(b))return null;
  return '此预览缺少已核实的轴变换、事件原点或判据';
}
const finite=(n:unknown):n is number=>typeof n==='number'&&Number.isFinite(n);

export function Modal({title,onClose,children,footer,className=''}:{title:string;onClose:()=>void;
  children:React.ReactNode;footer?:React.ReactNode;className?:string}){
  const dialog=useRef<HTMLDialogElement>(null);
  const label=React.useId();
  useLayoutEffect(()=>{
    const previous=document.activeElement instanceof HTMLElement?document.activeElement:null;
    const element=dialog.current!;
    if(!element.open)element.showModal();
    return ()=>{if(element.open)element.close();previous?.focus();};
  },[]);
  return <dialog ref={dialog} aria-labelledby={label} className={className} onCancel={event=>{event.preventDefault();onClose();}}>
    <div className="dialog-header"><h2 id={label}>{title}</h2><button className="flat" aria-label="关闭" onClick={onClose}>×</button></div>
    {children}
    <div className="dialog-footer"><button autoFocus onClick={onClose}>返回</button>{footer}</div>
  </dialog>;
}

type Line={series:Series;color:string;dash:string;label:string;symbol:number};
type ChartProps={lines:Line[];unitX:string;unitY:string;scan:string;log:boolean;legend:boolean;
  zoom:[number,number]|null;onZoom?:(range:[number,number]|null)=>void;onInspect?:(point:ResultPoint,label:string)=>void};
function labelNumber(n:number){
  const abs=Math.abs(n);if(abs>=10000||abs>0&&abs<.01)return n.toExponential(1).replace('e+','e').replace('-', '−');
  return String(Math.round(n*1000)/1000).replace('-', '−');
}
function ticks(low:number,high:number,steps=5){
  const raw=(high-low)/steps, magnitude=10**Math.floor(Math.log10(raw||1)),norm=raw/magnitude;
  const step=(norm<=1?1:norm<=2?2:norm<=2.5?2.5:norm<=5?5:10)*magnitude;
  const first=Math.ceil((low-1e-10)/step)*step;
  const values:number[]=[];
  for(let i=0;i<20;i++){const next=first+i*step;if(next>high+step/1000)break;values.push(next);}
  return values;
}
function marker(x:number,y:number,shape:number,color:string,fill=false){
  const props={fill:fill?color:'var(--surface)',stroke:color,strokeWidth:1.8};
  if(shape%3===1)return <rect x={x-3.8} y={y-3.8} width="7.6" height="7.6" {...props}/>;
  if(shape%3===2)return <path d={'M'+x+','+(y-5)+' L'+(x+4.8)+','+(y+3.6)+' H'+(x-4.8)+' Z'} {...props}/>;
  return <circle cx={x} cy={y} r="4" {...props}/>;
}
function Graph({lines,unitX,unitY,scan,log,legend,zoom,onZoom,onInspect}:ChartProps){
  const area=useRef<HTMLDivElement>(null);
  const id=React.useId();
  const [size,setSize]=useState([940,475]);
  useLayoutEffect(()=>{
    const el=area.current!;const update=()=>setSize([Math.max(340,el.clientWidth),Math.max(230,el.clientHeight)]);
    update();const observer=new ResizeObserver(update);observer.observe(el);return()=>observer.disconnect();
  },[]);
  const [width,height]=size;
  const xMin=90,xMax=width-32,yMin=30,yMax=height-55;
  const all=lines.flatMap(({series})=>series.points);
  const finiteX=all.map(p=>p.display.x).filter(finite);
  const valuesY=all.flatMap(p=>[p.display.experimental,p.display.prediction]).filter(n=>finite(n)&&(!log||n>0)) as number[];
  const yData=valuesY.map(y=>log?Math.log10(y):y);
  const xLow=zoom?.[0]??Math.min(...finiteX),xHigh=zoom?.[1]??Math.max(...finiteX);
  const base=Math.min(...yData),peak=Math.max(...yData);
  const yPad=(peak-base||1)*.09,yLow=base-yPad,yHigh=peak+yPad;
  const xPad=zoom?0:(xHigh-xLow||1)*.04;
  const lowX=xLow-xPad,highX=xHigh+xPad;
  const x=(v:number)=>xMin+(v-lowX)/(highX-lowX)*(xMax-xMin);
  const y=(v:number)=>yMax-((log?Math.log10(v):v)-yLow)/(yHigh-yLow)*(yMax-yMin);
  const xMarks=ticks(lowX,highX);
  const yMarks=log ? Array.from({length:Math.min(12,Math.max(0,Math.floor(yHigh)-Math.ceil(yLow)+1))},(_,i)=>10**(Math.ceil(yLow)+i)) : ticks(yLow,yHigh);
  const mkText=(value:number)=>labelNumber(value);
  const showInverse=unitX==='K⁻¹';
  const yLabel=lines[0]?species(lines[0].series)+' ('+unitY+')':unitY;
  const drag=useRef<number|null>(null);
  const [dragRange,setDragRange]=useState<[number,number]|null>(null);
  const localX=(e:React.PointerEvent<SVGSVGElement>)=>e.clientX-e.currentTarget.getBoundingClientRect().left;
  const toData=(px:number)=>lowX+(px-xMin)/(xMax-xMin)*(highX-lowX);
  const usable=finiteX.length>0&&valuesY.length>0&&lines.length>0;
  return <div className="graph" aria-label="数值预览绘图">
    <div className="graph-canvas" ref={area}>
    {usable?<svg width={width} height={height} viewBox={'0 0 '+width+' '+height} role="img"
      aria-label={yLabel+' 数值绘图'} onPointerDown={e=>{
        if(!onZoom||e.button!==0||e.target instanceof Element&&e.target.closest('[data-point]'))return;
        drag.current=localX(e);e.currentTarget.setPointerCapture(e.pointerId);
      }}
      onPointerMove={e=>{if(drag.current!==null)setDragRange([drag.current,localX(e)]);}}
      onPointerCancel={()=>{drag.current=null;setDragRange(null);}}
      onPointerUp={e=>{
        if(drag.current!==null&&onZoom){const a=Math.max(xMin,Math.min(localX(e),drag.current));
          const b=Math.min(xMax,Math.max(localX(e),drag.current));if(b-a>12)onZoom([toData(a),toData(b)]);}
        drag.current=null;setDragRange(null);
      }}>
      <defs><clipPath id={id}><rect x={xMin} y={yMin} width={xMax-xMin} height={yMax-yMin}/></clipPath></defs>
      {yMarks.map(value=><g key={value}><line className="plot-grid" x1={xMin} y1={y(value)} x2={xMax} y2={y(value)}/>
        <line className="axis" x1={xMin} y1={y(value)} x2={xMin+5} y2={y(value)}/>
        <line className="axis" x1={xMax} y1={y(value)} x2={xMax-5} y2={y(value)}/>
        <text className="tick-label" x={xMin-10} y={y(value)+4} textAnchor="end">{mkText(value)}</text></g>)}
      {xMarks.map(value=><g key={value}><line className="plot-grid" y1={yMin} x1={x(value)} y2={yMax} x2={x(value)}/>
        <line className="axis" x1={x(value)} y1={yMax} x2={x(value)} y2={yMax-5}/>
        <line className="axis" x1={x(value)} y1={yMin} x2={x(value)} y2={yMin+5}/>
        <text className="tick-label" x={x(value)} y={yMax+19} textAnchor="middle">{mkText(value)}</text>
        {showInverse&&value>0&&<text className="tick-label" x={x(value)} y={yMin-8} textAnchor="middle">{Math.round(1000/value)}</text>}</g>)}
      <rect x={xMin} y={yMin} width={xMax-xMin} height={yMax-yMin} className="axis" fill="none"/>
      <text className="axis-label" x={(xMin+xMax)/2} y={height-11} textAnchor="middle">
        {showInverse?'1000/T':scan==='temperature'?'温度 T':scan} ({unitX})
      </text>
      <text className="axis-label" transform={'translate(22 '+((yMax+yMin)/2)+') rotate(-90)'} textAnchor="middle">{yLabel}</text>
      <g clipPath={'url(#'+id+')'}>
      {lines.map(({series,color,dash,symbol,label})=>{
        const experiment=role(series)==='experiment';
        let drawTo=false;const parts:string[]=[];
        if(!experiment)for(const point of series.points){
          const {x:xx,prediction}=point.display;
          if(!finite(xx)||!finite(prediction)||log&&prediction<=0){drawTo=false;continue;}
          parts.push((drawTo?'L':'M')+x(xx).toFixed(2)+' '+y(prediction).toFixed(2));drawTo=true;
        }
        return <g key={series.series_id} aria-label={label}>
          {!experiment&&<path d={parts.join(' ')} fill="none" stroke={color} strokeWidth="2.2" strokeDasharray={dash||undefined}/>}
          {series.points.map((point,i)=>{
            const value=experiment?point.display.experimental:point.display.prediction, xx=point.display.x;
            if(!finite(xx)||!finite(value)||log&&value<=0){
              if(!experiment&&finite(xx)&&point.status!=='observed'){
                const reason=point.failure_reason??(log&&finite(value)&&value<=0?'对数轴要求正值':point.status);
                const caption=label+' · 原始行 '+point.point_indices.join(',')+' · '+reason;
                const inspect=()=>onInspect?.({...point,failure_reason:reason},label);
                return <g key={i} data-point role="button" aria-label={caption} tabIndex={0} onClick={inspect}
                  onKeyDown={e=>{if(e.key==='Enter'||e.key===' '){e.preventDefault();inspect();}}}>
                  <text x={x(xx)} y={yMax-10} fill={color} fontSize={21} fontWeight={600} textAnchor="middle">×</text><title>{caption}</title>
                </g>;
              }
              return null;
            }
            const uncertainty=point.display_uncertainty;
            const bounds=experiment?(finite(uncertainty)?[value-uncertainty,value+uncertainty]:
              uncertainty&&finite(uncertainty.low)&&finite(uncertainty.high)?[uncertainty.low,uncertainty.high]:null):null;
            const px=x(xx),py=y(value);
            return <g key={point.case_id+'-'+i} data-point onClick={()=>onInspect?.(point,label)} tabIndex={onInspect?0:undefined}
                onKeyDown={e=>{if(e.key==='Enter'||e.key===' ')onInspect?.(point,label);}}>
              {bounds&&(!log||bounds[0]>0)&&<path d={'M'+px+','+y(bounds[0])+' V'+y(bounds[1])+' M'+(px-4)+','+y(bounds[0])+' h8 M'+(px-4)+','+y(bounds[1])+' h8'}
                fill="none" stroke={color} strokeWidth="1.25"/>}
              {experiment?marker(px,py,symbol,color,true):point.role==='plotting'
                ?<path d={'M'+px+','+(py-4)+' l4 4 -4 4 -4 -4 Z'} fill={color}/>
                :<circle cx={px} cy={py} r="5" fill="transparent" stroke="none"/>}
              <title>{label+' · 原始行 '+point.point_indices.join(',')+' · '+labelNumber(value)+' '+unitY}</title>
            </g>;
          })}
        </g>;
      })}
      {dragRange&&<rect className="zoom-selection" x={Math.min(...dragRange)} y={yMin} width={Math.abs(dragRange[1]-dragRange[0])} height={yMax-yMin}/>}
      </g>
    </svg>:<p className="muted no-data">当前范围没有可绘制的数值</p>}
    </div>
    {usable&&<div className="plot-legend" aria-label="图例">
      {legend&&unique(lines, item=>item.label.startsWith('工况 ') ? group(item.series)+'|'+observation(item.series) : item.series.series_id).map(item=>{
        const combined=item.label.startsWith('工况 ');
        return <div className="legend-item" key={item.series.series_id} title={item.series.series_id}>
          <svg width="42" height="16" aria-hidden><line x1="2" x2="40" y1="8" y2="8"
             stroke={item.color} strokeWidth="2" strokeDasharray={item.dash||undefined}
             opacity={combined||role(item.series)!=='experiment'?1:0}/>
             {(combined||role(item.series)==='experiment')&&marker(21,8,item.symbol,item.color,true)}</svg>{item.label}
        </div>;
      })}
      {lines.some(line=>line.series.points.some(point=>point.role==='plotting'))&&
        <span className="legend-item muted">◆ 加密预测</span>}
      <span className="legend-item muted">× 预测失败或不可绘制 · 选择标记查看原因</span>
    </div>}
  </div>;
}

const journals=[
  {name:'C&F · Combustion and Flame',detail:'单栏 90 mm · 通栏 190 mm',formats:'TIFF / EPS',dpi:1000,width:'90'},
  {name:'ACS · Energy & Fuels',detail:'单栏 ≤240 pt · 双栏 300–504 pt',formats:'TIFF / EPS',dpi:1200,width:'84.67'},
  {name:'IJCK · International Journal of Chemical Kinetics',detail:'栏宽按所投模板核实',formats:'TIFF / EPS',dpi:600,width:''},
  {name:'PROCI · Proceedings of the Combustion Institute',detail:'待核所投卷模板',formats:'待核',dpi:0,width:''},
];
function ExportDialog({close,render,live,summary,result}:{close:()=>void;render:()=>void;live:boolean;summary:string;result:ResultHead}){
  const [preset,setPreset]=useState(0),[format,setFormat]=useState('PNG'),[art,setArt]=useState('线稿');
  const paper=journals[preset];
  return <Modal title="导出图片…" onClose={close} className="export-dialog" footer={<button className="primary"
      disabled={!live||format!=='PNG'||preset===3} onClick={render}>生成普通重绘副本</button>}>
    <div className="export-columns">
      <nav aria-label="期刊预设"><h3>期刊预设</h3>{journals.map((j,i)=><button key={j.name} className={'journal '+(i===preset?'chosen':'')}
        aria-pressed={i===preset} onClick={()=>{setPreset(i);setFormat(i===3?'待核':'PNG');}}>
        <strong>{j.name}</strong><small>{j.detail}</small></button>)}</nav>
      <div className="export-fields"><h3>图稿与版心</h3><div className="export-grid">
        <label>图稿类型<select value={art} onChange={e=>setArt(e.target.value)}><option>线稿</option><option>组合图</option><option>照片</option></select></label>
        <label>列宽<select><option>单栏</option><option>双栏</option></select></label>
        <label>参考宽度（mm）<input readOnly value={paper.width||'待核'}/></label>
        <label>格式<select value={format} onChange={e=>setFormat(e.target.value)}>
          <option>PNG</option><option>TIFF</option><option>EPS</option><option>待核</option></select></label>
        <label>参考分辨率<input readOnly value={paper.dpi?paper.dpi+' dpi':'待核'}/></label>
        <label>字体<select><option>Segoe UI</option><option>Arial</option></select></label>
      </div><div className="paper-proof"><strong>正式出图由 Python 完整数据渲染</strong>
        <p>C · {shortId(result.generation)} · {summary}</p>
        <p>{paper.formats} 出版版心、字体嵌入和格式验收待对应模板接入。现有普通重绘使用 Python 完整数值数据。</p></div>
      <p className="muted">预览切片用于屏幕审阅。当前刊物预设用于核对投稿要求。</p></div>
    </div>
  </Modal>;
}

type Props={result:ResultHead;session:string;live:boolean;full:boolean;onFull:(full:boolean)=>void;progress:string;
  onFault:(fault:Fault)=>void;onDerived:(head:ResultHead)=>void};
export function Plot({result,session,live,full,onFull,progress,onFault,onDerived}:Props){
  const [mode,setMode]=useState<'compare'|'publish'>('compare'),[catalog,setCatalog]=useState<SeriesHead[]>([]);
  const [picked,setPicked]=useState(new Set<string>()),[anchor,setAnchor]=useState(''),[whichModel,setWhichModel]=useState('');
  const [slice,setSlice]=useState<Slice|null>(null),[legend,setLegend]=useState(true);
  const [modal,setModal]=useState<'export'|'filters'|null>(null);
  const [draftGroups,setDraftGroups]=useState(new Set<string>());
  const [zoom,setZoom]=useState<[number,number]|null>(null);
  const [inspection,setInspection]=useState<{point:ResultPoint;label:string}|null>(null);
  const [problem,setProblem]=useState<Fault|null>(null);
  const [expanded,setExpanded]=useState(false);
  const versions=useRef(0);
  const returnFocus=useRef<HTMLElement|null>(null);
  const savedZoom=useRef<[number,number]|null>(null);

  useEffect(()=>{
    let ignore=false;
    async function browse(){
      let offset=0; const heads:SeriesHead[]=[];
      do{
        const page=await api.slice(session,result,++versions.current,null,null,800,offset);
        heads.push(...(page.catalog??page.series));
        offset=page.next_offset??0;
      }while(offset);
      if(ignore)return;
      setCatalog(unique(heads,s=>s.series_id));
      const first=heads.find(s=>role(s)==='prediction'&&species(s)==='H2O')??heads.find(s=>role(s)==='prediction');
      if(first){setAnchor(group(first));setPicked(new Set([group(first)]));setWhichModel(model(first));}
    }
    void browse().catch(e=>{if(!ignore)setProblem(wasFault(e));});
    return()=>{ignore=true;};
  },[session,result.generation,result.result_id]);
  const base=catalog.find(s=>group(s)===anchor&&role(s)==='prediction'&&species(s)==='H2O')??
    catalog.find(s=>group(s)===anchor&&role(s)==='prediction');
  const predictions=catalog.filter(s=>role(s)==='prediction');
  const allModels=unique(predictions,model);
  const allGroups=unique(predictions.filter(s=>!base||species(s)===species(base)),group);
  const publishSeries=(groups:Set<string>)=>predictions.filter(s=>model(s)===whichModel&&pickedSpecies(s)&&groups.has(group(s)));
  const pickedSpecies=(s:SeriesHead)=>!base||species(s)===species(base);
  const validGroups=unique(predictions.filter(s=>base&&model(s)===whichModel&&!incompatibility(base,s)),group);
  function unionError(groups:Set<string>){
    if(!base)return '尚未选择锚工况';
    const candidates=publishSeries(groups);
    if([...groups].some(g=>!candidates.some(s=>group(s)===g)))return '所选工况缺少此机理的同物种预测';
    if(groups.size>palette.length)return '所选工况超出单图可辨容量，请分开查看';
    for(const candidate of candidates){
      const reason=incompatibility(base,candidate);
      if(reason)return groupLabel(candidate)+' · '+reason;
    }
    return null;
  }
  const {plan,blocked}=useMemo(()=>{
    if(!base)return {plan:[],blocked:null};
    const only=mode==='compare'?predictions.filter(s=>group(s)===anchor&&observation(s)===observation(base)):publishSeries(picked);
    const combination=mode==='compare'?(only.length>palette.length?'所选机理超出单图可辨容量，请分开查看':
      only.map(s=>incompatibility(base,s)).find(Boolean)??null):unionError(picked);
    if(combination)return {plan:[],blocked:combination};
    const twins=only.map(s=>catalog.find(c=>role(c)==='experiment'&&observation(c)===observation(s)&&group(c)===group(s)));
    return {plan:unique([...twins.filter((t):t is SeriesHead=>!!t),...only],s=>s.series_id),blocked:null};
  },[catalog,base?.series_id,mode,picked,anchor,whichModel]);
  const query=plan.map(s=>s.series_id).join(',');
  const loaded=slice?.series.map(s=>s.series_id).join(',')===query?slice:null;
  useEffect(()=>{
    if(!query)return;
    let ignore=false;
    const version=++versions.current;
    const timer=window.setTimeout(()=>{
      void api.slice(session,result,version,query.split(','),zoom,1200).then(data=>{
        if(!ignore&&data.plot_version===version&&data.generation===result.generation){setSlice(data);setProblem(null);}
      }).catch(e=>{if(!ignore)setProblem(wasFault(e));});
    },18);
    return()=>{ignore=true;clearTimeout(timer);};
  },[query,session,result.generation,result.result_id,zoom]);
  const lines:Line[]=loaded?.series.map(series=>{
    const exp=role(series)==='experiment';
    const index=mode==='compare' ? Math.max(0,allModels.findIndex(s=>model(s)===model(series))) : Math.max(0,allGroups.findIndex(s=>group(s)===group(series)));
    return {series,color:mode==='compare'&&exp?'var(--exp)':palette[index%palette.length],
      dash:dashes[index%dashes.length],symbol:index,label:mode==='publish'?'工况 '+groupLabel(series):
      exp?'实验观测':'机理 '+shortId(String(series.identity.mechanism_revision))};
  })??[];
  const toggleFull=()=>{
    if(!full){returnFocus.current=document.activeElement as HTMLElement;savedZoom.current=zoom;onFull(true);}
    else{onFull(false);setZoom(savedZoom.current);requestAnimationFrame(()=>returnFocus.current?.focus());}
  };
  useEffect(()=>{
    const handler=(event:KeyboardEvent)=>{
      if(event.key==='Escape'&&full&&!modal){event.preventDefault();toggleFull();}
    };
    window.addEventListener('keydown',handler);return()=>window.removeEventListener('keydown',handler);
  },[full,modal]);
  function switchMode(next:'compare'|'publish'){setMode(next);setInspection(null);setZoom(null);}
  const displayed=lines.reduce((n,l)=>n+l.series.sampling.displayed,0);
  const total=lines.reduce((n,l)=>n+l.series.sampling.total,0);
  const methods=[...new Set(lines.filter(l=>l.series.sampling.displayed<l.series.sampling.total)
    .map(l=>l.series.sampling.method))].join('、');
  const summary=(displayed===total?'完整屏幕预览':'预览抽稀')+' · '+displayed+'/'+total+' 点';
  return <section className={'plot-view '+(full?'plot-maximized':'')} aria-label={full?'全客户区绘图':'结果图表'}>
    <div className="plot-tools">
      <div className="segment" role="group" aria-label="绘图模式">
        <button aria-pressed={mode==='compare'} className={mode==='compare'?'active':''} onClick={()=>switchMode('compare')}>机理对比模式</button>
        <button aria-pressed={mode==='publish'} className={mode==='publish'?'active':''} onClick={()=>switchMode('publish')}>工况出图模式</button>
      </div>
      <span className="spacer"/>
      {full&&mode==='publish'&&<button onClick={()=>{setDraftGroups(new Set(picked));setModal('filters');}}>兼容组筛选</button>}
      <button onClick={()=>setLegend(!legend)} aria-pressed={legend}>图例</button>
      <button onClick={()=>setZoom(null)}>范围复位</button>
      <button onClick={()=>setModal('export')} disabled={!base||!!blocked||!loaded}>导出图片…</button>
      <button className={full?'':'primary'} onClick={toggleFull}>{full?'Esc 返回':'最大化绘图'}</button>
      {full&&<span className="pill progress-chip" aria-label={'后台进度 '+progress}>{progress}</span>}
    </div>
    {!full&&<div className="plot-groups">
      <label>锚工况 <select value={anchor} onChange={e=>{setAnchor(e.target.value);setPicked(new Set([e.target.value]));setInspection(null);setZoom(null);}}>
        {allGroups.map(s=><option key={group(s)} value={group(s)}>{groupLabel(s)}</option>)}
      </select></label>
      {mode==='publish'&&<><label>机理 <select value={whichModel} onChange={e=>{setWhichModel(e.target.value);setPicked(new Set([anchor]));}}>
        {allModels.map(s=><option key={model(s)} value={model(s)}>{shortId(String(s.identity.mechanism_revision))}</option>)}
      </select></label><span className="divider"/>
      {[...picked].map(g=><span key={g} className="chip">{allGroups.find(s=>group(s)===g)?groupLabel(allGroups.find(s=>group(s)===g)!):'—'}</span>)}
      <button onClick={()=>{setDraftGroups(new Set(picked));setModal('filters');}}>兼容组筛选 · {validGroups.length} 组</button></>}
      {mode==='compare'&&<><span className="divider"/><span className="chip">实验 · 深色散点</span><span className="chip">{plan.filter(s=>role(s)==='prediction').length} 套机理</span></>}
      <span className="spacer"/><span className="muted">{summary}</span>
    </div>}
    <div className="plot-info">
      <h1>{base?(base.identity.quantity==='composition'?species(base)+' · 组分分布':species(base)===base.identity.quantity
        ?species(base):species(base)+' · '+String(base.identity.quantity)):'数值结果'}</h1>
      <span>{mode==='publish'?'同工况点线同色':'实验观测与模拟预测'}</span>
      <span className="muted">{full?summary+' · ':''}{methods?methods+' · ':''}抽稀仅用于屏幕预览，科学计算和导出使用完整数据</span>
      <span className="spacer"/><span className="muted">冻结观测 {loaded?.denominator.required_observations??'—'} · 只读</span>
    </div>
    {blocked&&<p className="alert" role="status">{blocked}</p>}
    {problem&&<p className="alert" role="status">{problem.code} · {problem.reason??'读取数值切片失败'}</p>}
    <Graph lines={lines} legend={legend} zoom={zoom} onZoom={setZoom}
      log={loaded?.series.some(s=>(s.transform as {y_scale?:string}|undefined)?.y_scale==='log')??false}
      unitX={String(base?.units.display_x??'—')} unitY={String(base?.units.display_y??'—')} scan={base?.scan??''}
      onInspect={(point,label)=>{setInspection({point,label});setExpanded(false);}} />
    {!full&&<div className="plot-readout" aria-live="polite">
      <strong>原行读数</strong>
      {inspection?<><span>{inspection.label} · 行 {inspection.point.point_indices.join(',')}</span>
        <span>实验 {inspection.point.display.experimental??'—'}</span>
        <span>预测 {inspection.point.display.prediction??'—'}</span>
        <span>{inspection.point.role==='plotting'?'加密预测':inspection.point.status==='observed'?'实验观测':'原始工况预测'}</span>
        <button className="flat" onClick={()=>setExpanded(!expanded)}>{expanded?'收起':'详情'}</button>
        {expanded&&<span className="muted">{inspection.point.status} · 目标 {inspection.point.target?.key??'—'} ·
          {inspection.point.ignition_criterion?.target??'—'} / {inspection.point.ignition_criterion?.type??'—'}
          {inspection.point.failure_reason&&' · '+inspection.point.failure_reason}</span>}
      </>:<span className="muted">选择图中的点查看原行与数值</span>}
    </div>}
    {modal==='filters'&&<Modal title="工况智能筛选" onClose={()=>setModal(null)} footer={<button className="primary"
        disabled={!!unionError(draftGroups)} onClick={()=>{setPicked(draftGroups);setModal(null);}}>应用所选工况</button>}>
      <div className="group-filter">
      <p>确认所选并集的固定条件和来源。物种、物理量与轴条件一致时可应用。</p>
      {unionError(draftGroups)&&<p className="alert" role="status">{unionError(draftGroups)}</p>}
      {allGroups.map(s=>{
        const g=group(s),allowed=validGroups.some(x=>group(x)===g),active=picked.has(g);
        return <label key={g} className="filter-choice"><input type="checkbox" disabled={!allowed||g===anchor} checked={draftGroups.has(g)}
          onChange={e=>{const next=new Set(draftGroups);if(e.target.checked)next.add(g);else next.delete(g);setDraftGroups(next);}}/>
          <strong>{groupLabel(s)}</strong><span className="spacer"/><span className="pill">{active?'当前图':allowed?'需确认':'不可加 · 轴或机理不相容'}</span></label>;
      })}
      </div>
    </Modal>}
    {modal==='export'&&<ExportDialog close={()=>setModal(null)} summary={summary} live={live} result={result} render={()=>{
      setModal(null);void api.redraw(session,result).then(onDerived).catch(e=>onFault(wasFault(e)));
    }}/>}
  </section>;
}
