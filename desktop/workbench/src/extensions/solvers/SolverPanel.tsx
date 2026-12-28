import React,{useEffect,useRef,useState} from 'react';
import {api,wasFault,type Fault,type Resource,type Simulation} from '../../bridge/client';
import {backends,diagnosticLabel,models,parseComposition,previewBlock,productionBlock,
  type Backend,type BindingChoice,type InstallationBinding,type Matrix,type Model,type Parameters,type SolverChange,
  type SolverDoctor,type SolverOptions,type SolverPreview,type SolverSettings} from './index';

type Props = {
  session:string; simulation:Simulation; disabled:boolean; applyDisabled:boolean;
  onApply:(change:SolverChange)=>Promise<boolean>; onPendingChange:(dirty:boolean)=>void;
};
type FileSlot = 'mechanism'|'thermo'|'transport';
const nativeInputs = {
  mechanism:{purpose:'preview_mechanism',label:'气相机理'},
  thermo:{purpose:'preview_thermo',label:'热力学数据'},
  transport:{purpose:'preview_transport',label:'输运数据（可选）'},
} as const;
const numericFields = {
  temperature_K:'温度 (K)', pressure_Pa:'压力 (Pa)', volume_m3:'容积 (m³)', end_time_s:'终止时间 (s)',
  sample_interval_s:'采样间隔 (s)', atol:'ATOL', rtol:'RTOL',
} as const;
type NumericField = keyof typeof numericFields;
const modelList=Object.keys(models) as Model[];
const fileSlots=Object.keys(nativeInputs) as FileSlot[];
const numbers=Object.keys(numericFields) as NumericField[];

function Report({report,binding}:{report:SolverDoctor|null;binding:InstallationBinding}){
  if(!report)return <p className="muted">尚未检测。点击「检测环境」检查候选安装与组件文件。</p>;
  const componentRows=Object.entries(report.components??{});
  return <>
    <p className={report.code==='ok'?'':'solver-warning'} role="status">
      <strong>{diagnosticLabel(report.code)}</strong> <code>{report.code}</code>
      <small className="solver-reason">{report.reason}</small>
    </p>
    {report.backend!=='cantera'&&<p className="muted">
      版本 {report.actual_version??'未知'}{report.requested_version&&' · 期望 '+report.requested_version}
      {report.package_version&&' · PyChemkin '+report.package_version}
    </p>}
    {report.backend==='chemkin_cli'&&<p className="muted">
      {binding.mode==='explicit'?binding.display_name:diagnosticLabel(report.source??'not_probed')}
      {report.install_layout&&<> · <code>{report.install_layout.bin}</code></>}
    </p>}
    {!!report.candidates?.length&&<details className="solver-details" open={report.candidates.length>1}>
      <summary>安装候选（{report.candidates.length}）</summary>
      <ul>{report.candidates.map((item,index)=><li key={index}>
        {item.actual_version??item.directory_version??'未知版本'} · {diagnosticLabel(item.source??'unknown')} ·{' '}
        {item.code?<code>{item.code}</code>:item.files_present?'运行库目录存在':'缺运行库目录'}
        {item.reason&&item.code!=='ok'&&<small> {item.reason}</small>}
      </li>)}</ul>
    </details>}
    {!!componentRows.length&&<details className="solver-details">
      <summary>组件检查（{componentRows.filter(([,item])=>item.present).length}/{componentRows.length}）</summary>
      <ul>{componentRows.map(([name,item])=><li key={name}><code title={item.relative_path}>{name}</code>{' '}
        {item.present?'齐备':'缺失'}{!item.present&&item.reason&&<small> {item.reason}</small>}</li>)}</ul>
    </details>}
  </>;
}

function CapabilityTable({matrix,version}:{matrix:Matrix;version?:string|null}){
  return <div className="solver-matrix">
    <div className="solver-bar"><h3>逐格能力矩阵</h3><span className="muted">{version??'版本待检测'} · 原生输入</span></div>
    <div className="solver-table-wrap"><table aria-label="本地 Chemkin 六格能力矩阵">
      <thead><tr><th>模型</th><th>组件</th><th title="qualified">实算资格</th><th title="production_enabled">生产</th><th>原因</th></tr></thead>
      <tbody>{modelList.map(model=>{
        const cell=matrix[model];
        const tested=!cell.reasons.includes('not_probed');
        return <tr key={model}><th scope="row">{models[model]}<small>{model}</small></th>
          <td title={tested&&cell.missing.length?cell.missing.join(', '):undefined}>{tested?(cell.files_present?'齐备':'缺失'):'待检测'}</td>
          <td>{cell.qualified?'PASS':'HOLD'}</td><td>{cell.production_enabled?'已开放':'禁用'}</td>
          <td><code title={cell.reasons.join(', ')}>t14_qualification_missing</code>
            {tested&&<small>{cell.reasons.filter(reason=>reason!=='t14_qualification_missing').map(diagnosticLabel).join(' · ')}</small>}
          </td></tr>;
      })}</tbody>
    </table></div>
    <p className="muted">转换输入暂无已验模板或实算资格。</p>
  </div>;
}

function PreviewReceipt({result}:{result:SolverPreview}){
  if(result.code!=='ok')return <p className="solver-warning" role="status"><code>{result.code}</code> · {result.reason}</p>;
  return <div className="solver-receipt" role="status">
    <strong>已生成 · 零求解</strong>
    <small>{result.version} · {result.model} · {result.text_summary?.lines} 行 · {result.text_summary?.size_bytes} 字节</small>
    <small className="solver-digest">模板 SHA-256 <code>{result.template_sha256}</code></small>
    <pre aria-label="生成的反应器输入">{result.text}</pre>
    <details className="solver-details"><summary>输入文件摘要与单位换算</summary>
      <ul>{Object.entries(result.files??{}).map(([name,file])=><li className="solver-digest" key={name}>
        {name} · {file.size_bytes} 字节 <code>{file.sha256}</code>
      </li>)}</ul>
      <ul>{Object.entries(result.fields??{}).map(([name,field])=><li key={name}>
        {name} · {JSON.stringify(field.si_value)} {field.si_unit} → {JSON.stringify(field.written_value)} {field.written_unit}
      </li>)}</ul>
    </details>
  </div>;
}

export function SolverPanel({session,simulation,disabled,applyDisabled,onApply,onPendingChange}:Props){
  const [settings,setSettings]=useState<SolverSettings|null>(null);
  const [backend,setBackend]=useState<Backend>('cantera');
  const [binding,setBinding]=useState<InstallationBinding>({mode:'auto',display_name:null});
  const [options,setOptions]=useState<SolverOptions>({});
  const [report,setReport]=useState<SolverDoctor|null>(null),[preview,setPreview]=useState<SolverPreview|null>(null);
  const [model,setModel]=useState<Model>('ignition');
  const [nativeFiles,setFiles]=useState<Partial<Record<FileSlot,Resource>>>({});
  const [values,setValues]=useState<Partial<Record<NumericField,string>>>({});
  const [composition,setComposition]=useState('');
  const [fault,setFault]=useState<Fault|null>(null),[busy,setBusy]=useState(false);
  const locked=useRef(false), alive=useRef(true);
  useEffect(()=>{
    alive.current=true;
    let current=true;
    void api.solverSettings(session,simulation).then(value=>{
      if(!current)return;
      if(value.draft_ref!==simulation.draft_ref||value.edit_seq!==simulation.edit_seq)
        throw {code:'PlanStale',reason:'求解器设置与当前 B 编辑代不一致'};
      setSettings(value);setBackend(value.backend);setBinding(value.binding);
      setOptions(value.backend==='cantera'?{}:value[value.backend]);
      setValues({atol:String(value.numerics.atol),rtol:String(value.numerics.rtol)});
    }).catch(e=>{if(current)setFault(wasFault(e));});
    return ()=>{current=false;alive.current=false;onPendingChange(false);};
  },[session,simulation.draft_ref,simulation.edit_seq,onPendingChange]);
  const prior=backend==='cantera'?{}:settings?.[backend];
  const dirty=!!settings&&(backend!==settings.backend||JSON.stringify(options)!==JSON.stringify(prior));
  useEffect(()=>{onPendingChange(dirty);},[dirty,onPendingChange]);

  async function operate(action:()=>Promise<void>){
    if(locked.current||disabled)return;
    locked.current=true;setBusy(true);setFault(null);
    try{await action();}catch(e){if(alive.current)setFault(wasFault(e));}
    finally{locked.current=false;if(alive.current)setBusy(false);}
  }
  function selectBackend(next:Backend){
    setBackend(next);setOptions(next==='cantera'?{}:settings?.[next]??{});
    setFault(null);setReport(null);setPreview(null);
  }
  function changeOptions(next:SolverOptions,changesDiscovery=false){
    setOptions(next);if(changesDiscovery){setReport(null);setPreview(null);}
  }
  function chooseInstallation(kind:'directory'|'reactor'|'auto'){
    void operate(async()=>{
      let choice:BindingChoice={kind:'auto'};
      if(kind!=='auto'){
        const resource=await api.choose(kind==='directory'?'solver_installation':'solver_reactor',session);
        if(!resource||!alive.current)return;
        choice={kind,handle:resource.handle};
      }
      const answer=await api.solverBind(session,choice);
      if(alive.current){setBinding(answer);setReport(null);setPreview(null);}
    });
  }
  function detect(){
    void operate(async()=>{
      setReport(null);setPreview(null);
      const answer=await api.solverDoctor(session,simulation,backend,options.version||undefined);
      if(alive.current){setReport(answer);if(answer.binding)setBinding(answer.binding);}
    });
  }
  function chooseFile(slot:FileSlot){
    void operate(async()=>{
      const resource=await api.choose(nativeInputs[slot].purpose,session);
      if(resource&&alive.current){setFiles(old=>({...old,[slot]:resource}));setPreview(null);}
    });
  }
  function generatePreview(){
    const mechanism=nativeFiles.mechanism,thermo=nativeFiles.thermo;
    if(!report?.actual_version||!report.build_id||!mechanism||!thermo||previewBlock(report,model))return;
    void operate(async()=>{
      let mole_fractions:Parameters['mole_fractions'];
      try{mole_fractions=parseComposition(composition);}
      catch(error){throw {code:'input_invalid',reason:(error as Error).message};}
      const quantities=Object.fromEntries(numbers.map(name=>[name,Number(values[name])])) as Record<NumericField,number>;
      const answer=await api.solverPreview(session,simulation,{model,version:report.actual_version!,build_id:report.build_id!,
        mechanism:mechanism.handle,thermo:thermo.handle,transport:nativeFiles.transport?.handle,
        parameters:{...quantities,mole_fractions}});
      if(alive.current)setPreview(answer);
    });
  }
  const unavailable=disabled||busy||!settings;
  const previewReason=previewBlock(report,model);
  const validOptions=(!options.version||/^[0-9]+$/.test(options.version))&&
    (options.max_workers===undefined||Number.isInteger(options.max_workers)&&options.max_workers>0)&&
    (options.timeout_seconds===undefined||Number.isFinite(options.timeout_seconds)&&options.timeout_seconds>0);
  const canPreview=!previewReason&&!!nativeFiles.mechanism&&!!nativeFiles.thermo&&
    numbers.every(name=>Number(values[name])>0)&&!!composition.trim();
  const permit=report?.license_status??'unknown';
  if(!settings)return <section className="solver-view"><h2>求解器配置</h2>
    {fault?<p className="solver-warning" role="status"><code>{fault.code}</code> · {fault.reason}</p>:<p>正在读取模拟 B 的设置…</p>}
  </section>;

  return <section className="solver-view" aria-label="求解器配置">
    <header className="solver-bar">
      <h2>求解器配置</h2><span className="muted">模拟 B · 当前 {backends[settings.backend]}</span><span className="spacer"/>
      <button disabled={unavailable||applyDisabled||!dirty||!validOptions} className="primary"
        onClick={()=>void operate(async()=>{await onApply({backend,options});})}>应用求解器设置</button>
    </header>
    <fieldset className="solver-backends" disabled={unavailable||applyDisabled}>
      <legend>选择后端</legend>
      {(Object.keys(backends) as Backend[]).map(item=><label key={item}>
        <input type="radio" name="solver-backend" checked={backend===item} onChange={()=>selectBackend(item)}/>{backends[item]}
      </label>)}
    </fieldset>
    {backend!=='cantera'&&<div className="solver-bar solver-controls">
      <label>期望版本 <input aria-label="期望版本" inputMode="numeric" placeholder="自动" value={options.version??''}
        disabled={unavailable||applyDisabled} onChange={e=>changeOptions({...options,version:e.target.value||undefined},true)}/></label>
      <label>并发上限 <input aria-label="并发上限" type="number" min={1} value={options.max_workers??1}
        disabled={unavailable||applyDisabled} onChange={e=>changeOptions({...options,max_workers:e.target.valueAsNumber})}/></label>
      <label>超时 (s) <input aria-label="超时秒数" type="number" min={1} step="any" value={options.timeout_seconds??1800}
        disabled={unavailable||applyDisabled} onChange={e=>changeOptions({...options,timeout_seconds:e.target.valueAsNumber})}/></label>
      {backend==='chemkin_cli'&&<label>原生解保留 <select value={options.retain_raw??'failed'} disabled={unavailable||applyDisabled}
        onChange={e=>changeOptions({...options,retain_raw:e.target.value as SolverOptions['retain_raw']})}>
        <option value="none">无</option><option value="failed">仅失败</option><option value="all">全部</option></select></label>}
    </div>}
    {backend==='chemkin_cli'&&<div className="solver-bar solver-install">
      <strong>本机安装</strong>
      <span className="pill">{binding.display_name??'自动发现'}</span>
      <span className="spacer"/>
      <button disabled={unavailable||binding.mode==='auto'} onClick={()=>chooseInstallation('auto')}>切换至自动发现</button>
      <button disabled={unavailable} onClick={()=>chooseInstallation('directory')}>浏览本机安装…</button>
      <button disabled={unavailable} onClick={()=>chooseInstallation('reactor')}>选择反应器文件…</button>
    </div>}
    {fault&&<p className="solver-warning" role="alert"><code>{fault.code}</code>{fault.reason&&' · '+fault.reason}</p>}
    <div className="solver-diagnostics">
      <section className="solver-environment" aria-label="环境探测">
        <div className="solver-bar"><h3>环境探测</h3><span className="spacer"/>
          <button disabled={unavailable} onClick={detect}>检测环境</button></div>
        <Report report={report} binding={binding}/>
      </section>
      <section className="solver-permit" aria-label="许可状态">
        <h3>许可状态</h3>
        <p><span className="pill">{backend==='cantera'?'无需许可':permit}</span></p>
        {backend!=='cantera'&&<p className="muted">文件探测不验证许可。许可缺失或不可用时，需独立验证才能确认。</p>}
      </section>
      {backend==='chemkin_cli'&&<CapabilityTable matrix={report?.capabilities??settings.matrix} version={report?.actual_version}/>}
    </div>
    {backend==='chemkin_cli'&&<>
      <div className="solver-bar solver-gate">
        <button disabled>提交生产任务</button><button disabled>运行最小验证算例</button>
        <span>{productionBlock(backend)}</span>
      </div>
      <section className="solver-preview" aria-label="输入预览">
        <div className="solver-bar"><h3>输入预览</h3><span className="muted">原生气相文件 · 独立副本</span><span className="spacer"/>
          <label>模型 <select aria-label="预览模型" value={model} disabled={unavailable}
            onChange={e=>{setModel(e.target.value as Model);setPreview(null);}}>
            {modelList.map(item=><option key={item} value={item}>{models[item]}</option>)}</select></label></div>
        <div className="solver-bar solver-files">
          {fileSlots.map(slot=><div key={slot}><button disabled={unavailable} onClick={()=>chooseFile(slot)}>{nativeInputs[slot].label}…</button>
            {nativeFiles[slot]&&<span title={nativeFiles[slot]?.display_name}>{nativeFiles[slot]?.display_name}</span>}
            {slot==='transport'&&nativeFiles.transport&&<button className="flat" aria-label="清除输运数据" disabled={unavailable}
              onClick={()=>{setFiles(old=>({...old,transport:undefined}));setPreview(null);}}>×</button>}
          </div>)}
        </div>
        <div className="solver-values">
          {numbers.map(name=><label key={name}>{numericFields[name]}<input aria-label={numericFields[name]} type="number" step="any"
            disabled={unavailable} value={values[name]??''} onChange={e=>{setValues(old=>({...old,[name]:e.target.value}));setPreview(null);}}/></label>)}
        </div>
        <div className="solver-bar solver-compose">
          <label>摩尔分数 <input value={composition} aria-label="摩尔分数" placeholder="H2=0.25, AR=0.75" disabled={unavailable}
            onChange={e=>{setComposition(e.target.value);setPreview(null);}}/></label>
          <button disabled={unavailable||!canPreview} onClick={generatePreview}>生成并查看输入</button>
        </div>
        {previewReason&&<p className="muted">{previewReason}</p>}
        {preview&&<PreviewReceipt result={preview}/>}
      </section>
    </>}
  </section>;
}
