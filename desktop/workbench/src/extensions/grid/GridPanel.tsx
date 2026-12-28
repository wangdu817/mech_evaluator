import React,{useEffect,useRef,useState} from 'react';
import {api,wasFault,type Fault,type Simulation} from '../../bridge/client';
import {previewCurrent,type GridChange,type GridCounts,type GridOptions,type GridPreview,type GridSettings} from './index';

const scans = [
  ['temperature','温度 (K)'],['time','时间 (s)'],['distance','距离 (m)'],
  ['equivalence ratio','当量比 (1)'],['pressure','压力 (Pa)'],['residence time','停留时间 (s)'],
];
const reasons:Record<string,string> = {
  selection_break:'未选或无效行断点', insufficient_points:'锚点不足', isolated_endpoint:'孤立锚点',
  max_gap:'超过最大间距', duplicate_coordinate:'坐标去重（相对及绝对 1e−12）',
  duplicate_anchors:'重复锚点（相对及绝对 1e−12）', numerical_collision:'近邻碰撞（相对及绝对 1e−12）',
  group_limit:'每组 10,000 点上限', group_limit_cap:'每组 10,000 点上限',
  max_extra_per_group:'组预算为零', max_extra_per_group_cap:'组预算上限', budget_cap:'轮次预算取舍',
  extra_per_point_zero:'每锚点预算为零', missing_or_invalid_rule:'联动规则缺失或无效',
  span_lookup_failed:'锚点区间不可用', linkage_constraint:'联动条件不满足',
};
const countKeys = ['H','F','B','Q'] as const;
const inputNumber = (value:number|undefined, fallback:number|string='') =>
  value===undefined?fallback:Number.isFinite(value)?value:'';
const signed = (value:number) => value>0? '+'+value:String(value);
const showCounts = (counts:GridCounts) => countKeys.map(name=>name+' '+counts[name]).join(' · ');

type Props = {
  session:string; simulation:Simulation; disabled:boolean; pendingSelection:boolean;
  onApply:(change:GridChange)=>Promise<boolean>; onCheck:()=>void;
  onPendingChange:(pending:boolean)=>void;
};
export function GridPanel({session,simulation,disabled,pendingSelection,onApply,onCheck,onPendingChange}:Props){
  const [settings,setSettings]=useState<GridSettings|null>(null);
  const [scope,setScope]=useState('');
  const [patch,setPatch]=useState<GridOptions|null|undefined>();
  const [preview,setPreview]=useState<GridPreview|null>(null);
  const [checkedChange,setCheckedChange]=useState<string|null>(null);
  const [pending,setPending]=useState(false);
  const [recheck,setRecheck]=useState(false);
  const [fault,setFault]=useState<Fault|null>(null);
  const [scan,setScan]=useState('');
  const binding=JSON.stringify([session,simulation.project_id,simulation.simulation_id,simulation.edit_seq,
    simulation.expected_revision,simulation.draft_ref]);
  const latest=useRef('');
  const currentSettings=settings?.draft_ref===simulation.draft_ref&&settings.edit_seq===simulation.edit_seq?settings:null;
  const override=currentSettings?.mechanisms.find(item=>item.id===scope)?.grid;
  const source=override??currentSettings?.global_grid??{};
  const displayed=patch===null?currentSettings?.global_grid??{}:{...source,...patch};
  const mode=displayed.enabled?displayed.mode??'legacy':'off';
  const change:GridChange|null=patch===undefined?null:{mechanism_id:scope||null,options:patch};
  const requestKey=JSON.stringify([binding,change]);
  latest.current=requestKey;
  const validPreview=checkedChange===requestKey?preview:null;
  useEffect(()=>{
    onPendingChange(patch!==undefined);
    return ()=>onPendingChange(false);
  },[patch!==undefined,onPendingChange]);

  useEffect(()=>{
    let current=true;
    setPatch(undefined);setFault(null);setPreview(null);setCheckedChange(null);setPending(false);
    void api.gridSettings(session,simulation).then(response=>{
      if(current&&previewCurrent(response,simulation,binding,binding))setSettings(response);
    }).catch(error=>{if(current)setFault(wasFault(error));});
    return ()=>{current=false;};
  },[binding]);

  useEffect(()=>{
    if(!change||disabled||pendingSelection||!currentSettings)return;
    let current=true;
    setPending(true);setFault(null);
    const timer=window.setTimeout(()=>{
      void api.gridPreview(session,simulation,change).then(response=>{
        if(current&&previewCurrent(response,simulation,requestKey,latest.current)){
          setPreview(response);setCheckedChange(requestKey);
        }
      }).catch(error=>{if(current&&requestKey===latest.current)setFault(wasFault(error));})
        .finally(()=>{if(current&&requestKey===latest.current)setPending(false);});
    },350);
    return ()=>{current=false;window.clearTimeout(timer);};
  },[requestKey,disabled,pendingSelection,!!currentSettings]);

  function update(updates:GridOptions){
    setPatch(old=>({...old,...updates}));setFault(null);setPending(false);
  }

  async function more(){
    if(!change||!validPreview?.next_cursor)return;
    setPending(true);
    try{
      const response=await api.gridPreview(session,simulation,change,validPreview.next_cursor);
      if(previewCurrent(response,simulation,requestKey,latest.current)&&response.version===validPreview.version)
        setPreview({...response,items:[...validPreview.items,...response.items]});
    }catch(error){if(requestKey===latest.current)setFault(wasFault(error));}
    finally{if(requestKey===latest.current)setPending(false);}
  }

  async function apply(){
    if(change&&validPreview&&await onApply(change)){setPatch(undefined);setRecheck(true);}
  }

  const gap=displayed.max_gap;
  const scanValue=typeof gap==='object'&&gap!==null?gap[scan]:gap;
  const controlsOff=disabled||pendingSelection||!currentSettings;
  return <section className="grid-view" aria-label="实验点邻域加密">
    <header><h2>按实验点邻域加密</h2>
      <p className="muted">新增点只插值求解条件。实验测量值与冻结评分分母保持原样。</p>
    </header>
    <fieldset className="grid-settings" disabled={controlsOff}>
      <legend>编辑模拟 B</legend>
      <div className="grid-fields">
        <label>作用范围 <select value={scope} onChange={e=>{setScope(e.target.value);setPatch(undefined);setFault(null);setPending(false);}}>
          <option value="">全局默认</option>
          {currentSettings?.mechanisms.map(item=><option key={item.id} value={item.id}>{item.id} · {item.grid?'覆盖':'继承'}</option>)}
        </select></label>
        <label className="grid-toggle"><input type="checkbox" checked={!!displayed.enabled} onChange={e=>update({enabled:e.target.checked})}/>启用加密</label>
        <label>模式 <select value={mode} onChange={e=>{
          const value=e.target.value;
          if(value==='off')update({enabled:false});
          else update({enabled:true,mode:value as GridOptions['mode']});
        }}>
          <option value="off">关闭</option><option value="local">实验点邻域</option>
          <option value="count">总点数 (count)</option><option value="step">固定间距 (step)</option>
          <option value="legacy">旧版均匀网格 (legacy)</option><option value="none">仅原始点 (none)</option>
        </select></label>
        {scope&&override&&<button onClick={()=>{setPatch(null);setFault(null);}}>恢复继承…</button>}
      </div>
      {mode==='local'&&<div className="grid-fields">
        <label>每锚点新增 <input type="number" min="0" max="8" step="1" value={inputNumber(displayed.extra_per_point,1)}
          onChange={e=>update({extra_per_point:e.target.valueAsNumber})}/></label>
        <label>邻域比例 <input type="number" min="0" max=".5" step=".01" value={inputNumber(displayed.radius_fraction,.25)}
          onChange={e=>update({radius_fraction:e.target.valueAsNumber})}/></label>
        <label>每组新增上限 <input type="number" min="0" step="1" value={inputNumber(displayed.max_extra_per_group,100)}
          onChange={e=>update({max_extra_per_group:e.target.valueAsNumber})}/></label>
        <label>最大间距范围 <select value={scan} onChange={e=>setScan(e.target.value)}>
          <option value="">统一 (SI)</option>{scans.map(([value,label])=><option key={value} value={value}>{label}</option>)}
        </select></label>
        <label>最大间距 <input type="number" min="0" step="any" placeholder={typeof gap==='object'&&gap!==null&&!scan?'已按变量设置':'不限'}
          value={!scan&&typeof gap==='object'?'':inputNumber(scanValue??undefined)}
          onChange={e=>{
            const value=e.target.value===''?null:e.target.valueAsNumber;
            update({max_gap:scan?{...(typeof gap==='object'?gap:Object.fromEntries(scans.map(([name])=>[name,gap??null]))),[scan]:value}:value});
          }}/></label>
      </div>}
      {(mode==='count'||mode==='legacy')&&<div className="grid-fields"><label>目标点数 <input type="number" min="2" max="10000" step="1"
        placeholder="按工况默认" value={inputNumber(displayed.points,'')} onChange={e=>update({points:e.target.valueAsNumber})}/></label></div>}
      {mode==='step'&&<div className="grid-fields"><label>默认间距 (SI) <input type="number" min="0" step="any"
        placeholder="按扫描变量设置" value={inputNumber(displayed.step,'')} onChange={e=>update({step:e.target.valueAsNumber})}/></label>
        {displayed.steps&&<span>已保留逐变量固定间距</span>}</div>}
    </fieldset>
    <div className="grid-toolbar" aria-live="polite">
      {pendingSelection?<span>先应用工况与机理选择，再核算网格成本。</span>:
        pending?<span>正在核算计划…</span>:validPreview?<span>预计新增求解 {validPreview.before.Q} → {validPreview.after.Q}（{signed(validPreview.delta_q)}）</span>:
        recheck?<span>网格已应用。检查新计划后可确认运行。</span>:<span>更改网格设置后自动核算。</span>}
      <span className="spacer"/>
      {change&&<button disabled={disabled} onClick={()=>{setPatch(undefined);setFault(null);setPending(false);}}>放弃修改</button>}
      <button className="primary" disabled={controlsOff||pending||!validPreview||!!fault} onClick={()=>void apply()}>应用网格到 B</button>
      {recheck&&!change&&<button disabled={controlsOff} onClick={onCheck}>检查 B</button>}
    </div>
    {fault&&<p className="alert" role="status">{fault.code} · {fault.reason}</p>}
    {validPreview&&<>
      <div className="grid-summary">
        <span>冻结观测 <strong>{validPreview.required_observations}</strong></span>
        <span>更改前 {showCounts(validPreview.before)}</span><span>更改后 {showCounts(validPreview.after)}</span>
        <span>任务新增 {validPreview.membership.added} · 移除 {validPreview.membership.removed} · 动作变化 {validPreview.membership.action_changed}</span>
      </div>
      <p className="muted">H 缓存命中 · F 保留失败 · B 受阻 · Q 预计新增求解。预览使用共同的精确缓存口径，正式检查以当前可用缓存为准。共享轨迹可计入多个组。</p>
      <div className="grid-table-wrap"><table className="grid-accounting"><thead><tr>
        <th>数据集与组</th><th>原始 → 当前 → 拟议点数</th><th>加密预算与取舍</th><th>当前 → 拟议 H/F/B/Q</th>
      </tr></thead><tbody>{validPreview.items.map(({before,after})=>{
        const row=after??before!;
        const audit=after?.audit;
        return <tr key={JSON.stringify([row.mechanism_id,row.experiment_id,row.group_id])}>
          <th scope="row">{row.dataset} · {row.group_id} <small>{row.mechanism_id} · {row.scan}</small></th>
          <td>{row.points_before} → {before?.points_after??'—'} → {after?.points_after??'—'}<small>选中 {row.selected_rows} 行 · 拟议新增 {after?.added??0} 点</small></td>
          <td>{audit?<details><summary>{audit.status==='reported'?('预算 '+audit.budget+' · 未用 '+audit.unused_budget+
              ' · 锚点 '+audit.anchors):'加密审计未生成'}</summary>
            <small>物理组 {audit.physical_groups} · T10 实际生成 {audit.emitted}</small>
            {Object.entries(audit.reasons).map(([reason,count])=><div key={reason}>{reasons[reason]??reason} · {count}</div>)}
            {audit.rounds.map(round=><div key={round.round}>第 {round.round} 轮 · 候选 {round.generated} · 去重后 {round.deduped} · 保留 {round.kept}</div>)}
            {audit.messages.map(message=><small key={message}>{message}</small>)}
          </details>:<span>{after?.mode==='off'?'关闭':'旧模式'}</span>}</td>
          <td>{before?showCounts(before.totals):'—'}<small>{after?showCounts(after.totals):'—'}</small></td>
        </tr>;
      })}</tbody></table></div>
      {validPreview.next_cursor&&<button disabled={pending} onClick={()=>void more()}>加载更多组（{validPreview.items.length}/{validPreview.total}）</button>}
    </>}
  </section>;
}

