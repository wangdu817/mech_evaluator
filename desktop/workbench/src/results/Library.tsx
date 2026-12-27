import {useMemo,useState} from 'react';
import {shortId,type ResultHead} from '../bridge/client';

const source=(result:ResultHead)=>result.scope==='package'?'独立结果包':result.scope==='working_copy'?'派生副本':'工作区结果';
const identity=(result:ResultHead)=>result.result_id+'|'+result.generation;

type Props = {
  results:ResultHead[];total:number;current:ResultHead|undefined|null;live:boolean;
  select:(result:ResultHead)=>void;compare:()=>void;score:()=>void;open:()=>void;
};

export function ResultLibrary({results,total,current,live,select,compare,score,open}:Props){
  const [query,setQuery]=useState('');
  const [origin,setOrigin]=useState('all');
  const visible=useMemo(()=>{
    const search=query.trim().toLowerCase();
    return results.filter(item=>(origin==='all'||(origin==='package')===(item.scope==='package'))&&
      [item.result_id,item.run_id,item.plan_id,item.generation,item.completeness,source(item)]
        .some(value=>value?.toLowerCase().includes(search))).toReversed();
  },[results,query,origin]);
  return <section className="plan-view result-library">
    <h2>成果库 · 只读</h2>
    <div className="button-line">
      <label>筛选 <input value={query} placeholder="结果、批次或代次" onChange={event=>setQuery(event.target.value)}/></label>
      <label>来源 <select value={origin} onChange={event=>setOrigin(event.target.value)}>
        <option value="all">全部</option><option value="package">独立结果包</option><option value="workspace">工作区与派生</option>
      </select></label>
      <button disabled={!live} onClick={open}>打开结果包…</button>
    </div>
    <p className="muted">显示 {visible.length} 项 · 当前服务快照 {results.length} / {total}</p>
    <table className="tasks"><thead><tr><th>结果与来源</th><th>代次</th><th>完整度</th><th>案例</th><th>可用能力</th></tr></thead>
      <tbody>{visible.map(result=><tr key={identity(result)}>
        <td><button aria-pressed={!!current&&identity(current)===identity(result)} title={result.result_id}
          onClick={()=>select(result)}>{source(result)} · {shortId(result.result_id)}</button></td>
        <td title={result.generation}>{shortId(result.generation)}</td>
        <td>{result.completeness}</td><td>{result.case_count}</td>
        <td>{[result.capabilities.can_view&&'查看',result.capabilities.can_plot&&'绘图',
          result.capabilities.can_score&&'评分',result.capabilities.can_analyze&&'分析'].filter(Boolean).join(' / ')||'不可用'}</td>
      </tr>)}</tbody>
    </table>
    <div className="button-line">
      <button disabled={!live||!current?.capabilities.can_score} onClick={score}>重新评分 C</button>
      <button disabled={!current||!live} onClick={compare}>比较 C 与 A</button>
    </div>
  </section>;
}
