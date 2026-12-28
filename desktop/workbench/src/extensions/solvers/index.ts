export const backends = {
  cantera:'Cantera',
  chemkin:'Ansys Chemkin · PyChemkin',
  chemkin_cli:'Ansys Chemkin · 本地命令行',
} as const;
export type Backend = keyof typeof backends;
export const models = {
  ignition:'点火延迟',
  profile:'时间剖面',
  pfr:'等温流动反应器',
  jsr:'搅拌反应器',
  flame:'自由传播火焰',
  burner_profile:'燃烧器稳定火焰剖面',
} as const;
export type Model = keyof typeof models;
export type Cell = {
  files_present:boolean; env_ready:boolean; license_status:string; qualified:boolean;
  production_enabled:boolean; missing:string[]; reasons:string[];
};
export type Matrix = Record<Model,Cell>;
export type SolverOptions = {version?:string;max_workers?:number;timeout_seconds?:number;retain_raw?:'none'|'failed'|'all'};
export type SolverChange = {backend:Backend;options:SolverOptions};
export type SolverPurpose = 'solver_installation'|'solver_reactor'|'preview_mechanism'|'preview_thermo'|'preview_transport';
export type BindingChoice = {kind:'auto'}|{kind:'directory'|'reactor';handle:string};
export type InstallationBinding = {mode:'auto'|'explicit'|'unavailable';display_name:string|null};
export type Candidate = {
  actual_version:string|null; directory_version?:string|null; code?:string; reason?:string; source:string|null;
  files_present?:boolean; install_layout?:{root:string;bin:string}|null;
};
export type SolverDoctor = Candidate & {
  backend:Backend; code:string; reason:string; requested_version?:string|null; package_version?:string|null;
  license_status:string; environment_initialized?:boolean; candidates?:Candidate[]; binding?:InstallationBinding;
  capabilities?:Matrix; build_id?:string|null;
  components?:Record<string,{relative_path:string;present:boolean;reason?:string;sha256?:string|null}>;
};
export type SolverSettings = {
  backend:Backend; edit_seq:number; draft_ref:string; chemkin:SolverOptions; chemkin_cli:SolverOptions;
  binding:InstallationBinding; matrix:Matrix; numerics:{atol:number;rtol:number};
};
export type Parameters = {
  temperature_K:number; pressure_Pa:number; volume_m3:number; end_time_s:number;
  sample_interval_s:number; atol:number; rtol:number; mole_fractions:Record<string,number>;
};
export type PreviewRequest = {
  model:Model; version:string; build_id:string; mechanism:string; thermo:string; transport?:string; parameters:Parameters;
};
type FileSummary = {sha256:string;size_bytes:number;source:string};
export type SolverPreview = {code:string;reason?:string} & Partial<{
  model:Model;version:string;text:string;template_sha256:string;template_reference:string;
  text_summary:FileSummary&{lines:number};files:Record<string,FileSummary>;
  fields:Record<string,{si_value:number|Record<string,number>;si_unit:string;written_value:number|Record<string,number>;written_unit:string}>;
}>;

export function productionBlock(backend?:Backend){
  return backend==='chemkin_cli'?'HOLD · t14_qualification_missing · 缺少对应版本、模型和输入类型的实算验收证据':null;
}

export function previewBlock(report:SolverDoctor|null,model:Model){
  if(!report)return '请先检测本机安装';
  if(!['ok','installation_missing'].includes(report.code)||!report.capabilities?.[model]?.files_present||
      !report.build_id||!report.actual_version)return report.code+' · '+report.reason;
  if(report.actual_version!=='252'||!['ignition','profile'].includes(model))
    return 'unsupported_model · 此版本和模型暂无输入模板';
  return null;
}

export function parseComposition(text:string):Record<string,number>{
  const fractions=Object.create(null) as Record<string,number>;
  for(const term of text.split(',')){
    const [name,value,...extra]=term.trim().split('=');
    const key=name.trim();
    if(!/^[A-Za-z0-9][A-Za-z0-9_()+*.#-]{0,31}$/.test(key)||!value?.trim()||
        extra.length||key in fractions||!Number.isFinite(Number(value)))throw Error('配气格式为 H2=0.25, AR=0.75');
    fractions[key]=Number(value);
  }
  return fractions;
}

export function diagnosticLabel(code:string){
  const labels:Record<string,string> = {
    ok:'检查通过', installation_missing:'缺少 Ansys Chemkin 安装或组件',
    package_missing:'缺少 PyChemkin', package_version:'PyChemkin 版本不受支持',
    version_mismatch:'版本不匹配', license_error:'许可不可用', environment_failed:'环境检查失败',
    input_invalid:'输入无效', unsupported_model:'模型不受支持', not_probed:'待检测',
    environment_not_initialized:'环境未初始化', t14_qualification_missing:'缺 T14 实算验收',
    components_missing:'缺组件', input_preview_unavailable:'暂无输入模板',
    explicit:'手选', local_binding:'本机绑定', environment:'环境变量', program_files:'系统安装目录',
    unknown:'未知', not_applicable:'无需许可', metadata_only:'包与文件检查',
  };
  return labels[code]??code;
}
