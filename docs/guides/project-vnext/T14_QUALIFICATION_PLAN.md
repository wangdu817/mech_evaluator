# T14 · Windows v252 逐版本 × 逐模型商业 Chemkin 资格验证方案与矩阵清单

> **状态**：`PREP READY / 全部 6 格 HOLD（production_enabled=false）`  
> **任务 ID**：`T14-PREP`（Wave 5 并行轨 2 · 纯文档规划，未修改任何代码、未启动任何商业求解器）  
> **上位依据**：[TASKS.md](TASKS.md)（`T14`） · [CHEMKIN_CLI.md](CHEMKIN_CLI.md)（全文，尤其 §4–6） · `T12a` 交接报告 · `T13` 交接报告  
> **适用后端**：仅 `chemkin_cli`（独立本地命令行路线）。历史 PyChemkin（`chemkin`）的通过结论与旧验证记录**不得**沿用或折算为本方案通过。

---

## 1. Windows v252 × Model × Input Type 资格矩阵

严格按 [TASKS.md](TASKS.md) `T14` 与 [CHEMKIN_CLI.md](CHEMKIN_CLI.md) §5 的放行顺序排列。**某一格受阻不阻止已通过的格独立发布；单格通过不授予其他格能力。**

| 顺序 | 资格格 ID | 模型 (`model`) | 输入类型 / 物理模型 | 候选反应器程序 (`MODEL_PROGRAMS`) | 依赖输运 (`tran.exe`) | 输入预览与模板 (`templates.py` / `inputs.py`) | `T13` 工程协议状态 | 当前 `qualified` | 当前 `production_enabled` | 当前资格状态 | 备注与隔离边界 |
| ---: | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | `T14-1` | `ignition` | 原生/气相 `.inp` · 绝热定容封闭反应器（IDT） | `CKReactorGenericClosed.exe` | 否 | 已实现（`render_closed_batch`） | **替身通过** | `false` | `false` | **HOLD** | 优先首格；须核验内部峰与无点火拦截 |
| 2 | `T14-2` | `profile` | 原生/气相 `.inp` · 反射激波后绝热定容时间剖面 | `CKReactorGenericClosed.exe` | 否 | 已实现（`render_closed_batch`） | **替身通过** | `false` | `false` | **HOLD** | 多物种共用轨迹；`X` 与浓度分别核验 |
| 3 | `T14-3` | `pfr` | 等温定压流体微团（`GenericClosed` 定压给温模式） | `CKReactorGenericClosed.exe` | 否 | 待适配（`input_preview_unavailable`） | 待模型适配 | `false` | `false` | **HOLD** | **严禁**直接改用空间 PlugFlow 程序替代 |
| 4 | `T14-4` | `jsr` | 独立初始化等温定压 PSR（非延续） | `CKReactorGenericPSR.exe` | 否 | 待适配（`input_preview_unavailable`） | 待模型适配 | `false` | `false` | **HOLD** | 核对实际体积、质量流量与停留时间定义；**JSR 延续单列后续卡** |
| 5 | `T14-5` | `flame` | 自由传播一维层流预混火焰（含输运） | `CKReactorFreelyPropagatingFlame.exe` | **是** | 待适配（`input_preview_unavailable`） | 待模型适配 | `false` | `false` | **HOLD** | 须追加 `tran.exe` 预处理、Soret 与域宽/网格复核 |
| 6 | `T14-6` | `burner_profile` | 燃烧器稳定一维火焰剖面（给定 `T(z)`，含输运） | `CKReactorBurnerStabilizedFlame.exe` | **是** | 待适配（`input_preview_unavailable`） | 待模型适配 | `false` | `false` | **HOLD** | 不得将观测 `T(z)` 当作独立入口温度 |

### 单列后续卡与范围排除
- **JSR 延续（Continuation）**：明确**不混入** `T14-4` 首格。待 `T14-4` 独立初始化 `jsr` 通过后，另立 `T14-4b` 子卡验收延续链、分支切换与前驱失效阻断。
- **其他发行版（非 v252）**：如后续需支持其他 `AWP_ROOT###` / `ANSYS###_DIR` 版本，必须另立独立版本矩阵，不得凭目录或文件存在自动继承 v252 资格。
- **诊断能力**：首版 `chemkin_cli` 能力表显式禁用 ROP 与敏感性导出（`export` 阶段固定 `-nosen -norop -all`），其资格验收不在本表 6 格范围内。

---

## 2. 逐格入场 / 出场核验清单

每张 `T14-k` 实算子卡开工前须完成 **入场核验**，结项提交 `PASS / FAIL / HOLD` 前须逐项满足 **出场核验**。

### 2.1 本机 v252 安装基线与指纹引用（来自 `T12a` / `T13` 与现盘核对）

| 核对项 | 现盘 / 交接记录值 | 核验要求 |
| --- | --- | --- |
| 环境变量与安装布局 | `AWP_ROOT252` → `E:\Program Files\ANSYS Inc\v252`，其下 `reaction\chemkin.win64\bin` 与 `reaction\chemkin.win64\data` | 实算前重新核对绝对路径、安装归属与无符号链接 |
| 声明发行版 / `build_id` | `25.2 / 252`；`build_id = e9662f79b0b770ed52b443f6c29859b42276711938b6c6b832a10ca648ffff96` | `runtime_observed` 当前为 `false`；首次实机初始化时须在子进程核验 `CHEMKIN_VERSION` / `CHEMKIN_VERS` 与实际 `bin` |
| 环境初始化脚本 | `bin/run_chemkin_env_setup.bat` · `sha256 = 7147a28d1954db83b1a15e014eeee4fb488da78cc6a513a4212d9fee2d8d684e`<br>`bin/run_chemkin_env_setup_part2.bat` · `sha256 = 68fecd35387e67aeab7389dbb50d7bf4db867ea44a46b380375e501a3eae36df` | 仅在受控 Windows Job 子进程中通过 `cmd.exe /d /u /v:off /c init.bat` 调用；父进程 `os.environ` 逐键不变 |
| v252 封闭批次模板哈希 | `templates.py` `_TEMPLATE_HASH`（`ignition` / `profile`）= `f727147977e8da1cbde71f23e9d198b51507af69b23d2b213a3cf7c2ca5310e9` | 若 `pfr`/`jsr`/`flame`/`burner_profile` 新增模板，须先冻结对应模板哈希再进入实算 |
| 已登记 17 项组件完整性 | 见下表（摘自 `T12a-v252-read-only.json`） | `protocol._installed` 在 `environment` 与各启动阶段逐文件复核 SHA-256，漂移即报 `installation_changed` |
| `T12a` 探测零副作用基线 | `pychemkin_import_attempts = 0`、`process_creation_attempts = 0` | `chemkin_cli` 全程不得导入 `ansys.chemkin.core` 或回退至 Cantera / PyChemkin |

**`T12a-v252-read-only.json` 已登记的 17 个组件与 SHA-256（9 项必要组件 + 8 项运行库/脚本）**：

| 组件名 | 相对路径（相对于 `reaction/chemkin.win64/`） | SHA-256 | 类别 |
| --- | --- | --- | --- |
| `run_chemkin_env_setup.bat` | `bin/run_chemkin_env_setup.bat` | `7147a28d1954db83b1a15e014eeee4fb488da78cc6a513a4212d9fee2d8d684e` | 公共必要 |
| `chemkindata.dtd` | `data/chemkindata.dtd` | `85dbe9ce4baca012f9fd4bf88b3cd2e1fd35f40e424bddea92300266f7b69e55` | 公共必要 |
| `chem.exe` | `bin/chem.exe` | `5cec82b5b5c2416eaa6494a5b2d17c4f48f0cce0c62a35f1334d55698aaba900` | 公共必要 |
| `GetSolution.exe` | `bin/GetSolution.exe` | `9ff52b341ae9d0b4b301cabb5c398a8572f1b9bb49d793fd68267f0a11f61fa7` | 公共必要 |
| `tran.exe` | `bin/tran.exe` | `52aa8621ce3b1a3db664f74e7e7207d91e036cc6ef93e9ab793d3518f81c844c` | 火焰必要 |
| `CKReactorGenericClosed.exe` | `bin/CKReactorGenericClosed.exe` | `a6c0c19720085b31bdcb38efecee4daa3e076ebc32d5ade6814c479d899358a4` | `ignition`/`profile`/`pfr` |
| `CKReactorGenericPSR.exe` | `bin/CKReactorGenericPSR.exe` | `49e0c6ee1f0e9f1cfd5bc8837981d9f5880e6af6bfe575062c9cb0d4c8417771` | `jsr` |
| `CKReactorFreelyPropagatingFlame.exe` | `bin/CKReactorFreelyPropagatingFlame.exe` | `62be7eed8fd1006d1df505ee72f3eba2549cb42dd3eae5122ee7f4935cfb5f4b` | `flame` |
| `CKReactorBurnerStabilizedFlame.exe` | `bin/CKReactorBurnerStabilizedFlame.exe` | `ca89c9879466adcaa5dd824db677839a22db3bad4cc223abd1f3dec5787cce22` | `burner_profile` |
| `run_chemkin_env_setup_part2.bat` | `bin/run_chemkin_env_setup_part2.bat` | `68fecd35387e67aeab7389dbb50d7bf4db867ea44a46b380375e501a3eae36df` | 环境二段 |
| `auroradll.dll` | `bin/auroradll.dll` | `f814e06878ca6978ae22b1fe62490ff471de562c31276e86cba4c3ef4b7eaf71` | 运行库 |
| `chemdll.dll` | `bin/chemdll.dll` | `63e543378d9f3904a97d42e161ce4dcfd1e179b7bfd22264956ec600ce3515d2` | 运行库 |
| `KINeticsdll.dll` | `bin/KINeticsdll.dll` | `3f7f746db7f758b8c8ba7e328b05e62da011589a6bc0ff4d7a6390c4e9de609a` | 运行库 |
| `xerces-c_3_2.dll` | `bin/xerces-c_3_2.dll` | `85828be7e6507babce104c1f11561a80a4f56546c54829f28e82ccd474e176d7` | 运行库 |
| `trandll.dll` | `bin/trandll.dll` | `e2d82c2322d18e17a127102992fd4cffd541a068c8e5bcfe1344294f73794f20` | 运行库 |
| `premixdll.dll` | `bin/premixdll.dll` | `02f373909dbb8e362bdebf4b4584f297e7f936a87b68460d072737bffdd83c43` | 运行库 |
| `creslafdll.dll` | `bin/creslafdll.dll` | `d0a97fe26cde7da3ba6fd475e38b7efaaf8ef98bc8bf331cd9e997bcd43ff733` | 运行库 |

### 2.2 最小合成与基准算例

仓库 `examples/respecth/` 现有以下示例与小机理（实算前须冻结 SHA-256）：

| 资格格 | 合成 XML 示例（`examples/respecth/`） | 小机理 / 基准说明 |
| --- | --- | --- |
| `T14-1` (`ignition`) | `synthetic-ignition.xml`、`synthetic-ignition-2atm.xml` | 小机理优先 `H2/O2`（`mechanisms/h2o2.yaml` 对应的原生气相 `.inp` + `therm.dat`）；另备 1 组经业主授权的真实或同类基准（如含 `OH*` / 缺失 `OH*` 的 `CH3NH2` 对比案） |
| `T14-2` (`profile`) | `synthetic-time-profile.xml` | 同上原生 `H2/O2` 或 `gri30` 等效原生文件，覆盖多物种共用轨迹（`X` 与浓度） |
| `T14-3` (`pfr`) | `synthetic-pfr.xml` | 等温定压流体微团小机理基准 |
| `T14-4` (`jsr`) | `synthetic-jsr.xml` | 独立初始化等温定压 PSR 小机理基准（可对照官方 v252 PSR 手册示例） |
| `T14-5` (`flame`) | `synthetic-flame.xml` | 需含完整输运数据 `tran.dat` 的原生 `H2/O2` 自由传播火焰算例 |
| `T14-6` (`burner_profile`) | `synthetic-burner-profile.xml` | 需含 `tran.dat` 与给定 `T(z)` 的原生燃烧器稳定火焰算例 |

> **重要约束**：`chemkin_cli` 现盘 `inputs.py` 仅接受原生气相 `.inp`、`therm.dat` 与可选 `tran.dat`。若从 `examples/respecth/mechanisms/h2o2.yaml` 或 `gri30.yaml` 派生原生输入，须在隔离目录单独执行并核验物种、反应、第三体、重复反应、压力依赖、热力学与必要输运等价性，**严禁**以 Cantera 往返转换结果静默替代原生原文。

### 2.2b 既有项目求解器默认参数与缺失 `OH*` 回退基准

以下参数全部只读提取自 **`pyteck-respecth-release`**（检索范围：`src/pyteck/respecth/{models,cases,solvers,profile_inputs,reader}.py`），作为 `T14` 实算对照与后续模板适配的唯一默认参数基线。未显式配置的参数如实标注，严禁臆造。

| 参数 / 规则 | 适用模型 | 默认值 / 行为 | `pyteck-respecth-release` 精确出处 |
| --- | --- | --- | --- |
| `rtol`（相对积分容差） | 全部 | `1e-9`（收敛验证时自动收紧为 `rtol / 10`） | `src/pyteck/respecth/models.py:209`；`src/pyteck/respecth/solvers.py:166,464` |
| `atol`（绝对积分容差） | 全部 | `1e-15`（收敛验证时自动收紧为 `atol / 10`） | `src/pyteck/respecth/models.py:209`；`src/pyteck/respecth/solvers.py:166,464` |
| `verify`（自动加密复核开关） | 全部 | `True`（`T14` 资格加严复核独立执行） | `src/pyteck/respecth/models.py:209`；`src/pyteck/respecth/solvers.py:456-475` |
| `validation_relative` / `validation_absolute` | 全部 | `0.01`（1%） / `1e-10` | `src/pyteck/respecth/models.py:210` |
| `time_end`（终止时间） | `ignition` | `max(10 * max(delays, default=0), 0.01)` s | `src/pyteck/respecth/cases.py:98` |
| `ignition_min_intervals`（对应 `DTSV = time_end / N`） | `ignition` | `1000` 步（验证时加倍为 `2000`）；**原项目未显式命名 `DTSV` 键**，在 `chemkin_cli` 中由 `protocol._parameters` 换算为 `sample_interval_s = end_time_s / intervals` | `src/pyteck/respecth/solvers.py:258,466`（及 `pyteck-respecth` 的 `protocol.py:94-105`） |
| `ignition_absolute_signal` / `ignition_relative_signal` | `ignition` | `1e-12` / `1e-6`（无显著信号变化报 `NoIgnition`） | `src/pyteck/respecth/solvers.py:87-88` |
| `history_min_intervals`（对应 `DTSV` / 输出采样数） | `profile` / `pfr` | `100` 步（`net.max_time_step = end / 100`） | `src/pyteck/respecth/solvers.py:198,204,297,301` |
| `energy`（能量方程默认） | 通用 / `pfr` / `jsr` / `profile` | 通用字典默认 `"off"`（`pfr`/`jsr` 等温）；`ignition` 与 `profile` 强制 `"on"`（绝热定容） | `src/pyteck/respecth/models.py:214`；`src/pyteck/respecth/solvers.py:195,217,255,288`；`src/pyteck/respecth/profile_inputs.py:14` |
| `initialization` / `steady_threshold` / `steady_floor` | `jsr` | `"independent"` / `1e-6` / `1e-8`；连续 **3** 次检查同时满足残差与压力误差 `< steady_threshold` 判稳态 | `src/pyteck/respecth/models.py:211-212`；`src/pyteck/respecth/solvers.py:227-244` |
| `max_time` / `pressure_K` | `jsr` | `max(100 * tau, 10.0)` s / `1e-5` | `src/pyteck/respecth/solvers.py:220,231` |
| `transport_model` / `soret` / `width` / `flame_max_rounds` | `flame` / `burner_profile` | `"mixture-averaged"` / `False` / `0.03` m / `3` 轮 | `src/pyteck/respecth/models.py:212-213` |
| 火焰网格加密判据 `ratio / slope / curve` | `flame` | 初算 `3 / 0.06 / 0.1`；复核 `2 / 0.03·2^-i / 0.05·2^-i`，域宽每次 ×2 | `src/pyteck/respecth/solvers.py:390,398,402,407` |
| 火焰网格加密判据 `ratio / slope / curve` | `burner_profile` | 初算 `3 / 0.1 / 0.15`；复核 `2 / 0.05·2^-i / 0.075·2^-i`（不扩域、不外推 `T(z)`） | `src/pyteck/respecth/solvers.py:350,357`；`src/pyteck/respecth/profile_inputs.py:76-81` |
| **`DTSV`（原生 Chemkin 键名）** | 全部 | 原项目（Cantera 路线）未显式配置 `DTSV`；仅在 `chemkin_cli` 模板中由 `sample_interval_s` 映射为 `DTSV` | 检索 `pyteck-respecth-release/src/pyteck/respecth/` 无 `dtsv` 匹配 |
| **缺失 `OH*` 点火回退规则** | `ignition` | 默认 `ignition_fallback: 'temperature_gradient'`。仅当文献定义不受支持或指定目标物种（如 `OH*`）**不在当前机理物种表中**时，自动回退为 `{'target': 'temperature', 'type': 'd/dt max'}`，并写入 `ignition_substitution`（含 `original`、`effective`、`reason`）与告警；**绝不**用于替代“未点火 (`NoIgnition`)”或窗口边界峰值 | `src/pyteck/respecth/profile_inputs.py:91-106`（逻辑定义）、`111-123`（Streamlit 控件默认开启）；`src/pyteck/respecth/cases.py:208-209`（警告）；`src/pyteck/respecth/reader.py:237`（设为 `none` 时禁用）；`src/pyteck/respecth/reporting.py:139` & `evaluation.py:88`（导出标注） |

### 2.2c 业主授权真实机理与 `exp*` 实验库只读盘点

> **只读声明**：以下盘点仅通过有界只读扫描完成（跳过 `pyteck-respecth`、`pyteck-respecth-release` 两个仓库及缓存目录）。所有原始目录**严格只读**；后续 `T14` 实算必须先把业主确认选用的输入**复制到 `E:\ptwork\runs\t14-*` 隔离副本**后再运行。

**真实机理文件（`D:\BaiduSyncdisk\Works\CH3NH2\机理优化\mech\` 与 `inputs\`）**：

| 文件相对路径 | 大小 (Bytes) | 伴随文件 | 物种数（`SPECIES` 块实测） | 含 `OH*` / 相关 OH 物种 |
| --- | ---: | --- | ---: | --- |
| `mech\N_CHO_mechanism_2406_revised_240725.inp` | 296,453 | `mech\N_CHO_therm_2406.dat` (193,516 B)；同目录有 `trans.dat` (43,273 B) | **176** | **否**（`[OH]`） |
| `mech\Mech25_47_v1_NH3_CH4_260324_MECH.inp` | 406,101 | `Mech25_47_v1_NH3_CH4_260324_THERM.dat` (63,869 B)、`_TRAN.dat` (16,290 B) | **194** | 另含 `OHV`（`[OH, OHV]`，无 `OH*`） |
| `mech\26092002_clear.inp` | 541,679 | 同目录共用热力学/输运须人工确认配对 | **199** | **是**（`[OH, OH*]`） |
| `mech\mech.inp` | 486,811 | 同目录共用热力学/输运须人工确认配对 | **248** | **是**（`[OH, OH*]`） |
| `mech\26092003.yaml` | 701,437 | YAML 格式（不可直接喂入当前 `chemkin_cli` 原生接口） | 未解析 | 文本检索命中 `OH*` 提示 |
| `inputs\prepared-mechanisms\ff2012c3...yaml` | 621,427 | 预处理缓存 YAML（非原生 `.inp`） | 未解析 | 文本检索命中 `OH*` 提示 |

**`exp*` XML 实验库盘点（共 9 个目录、37 个 XML 文件）**：

| 目录 | XML 数量 | 实验类型 (`<experimentType>`) | 装置 (`<apparatus><kind>`) | 代表文件 / 大小 / 点火定义备注 |
| --- | ---: | --- | --- | --- |
| `exp1` | 7 | `outlet concentration measurement` | `flow reactor` | `Marrodan_2024_Set1..7.xml` (8.3–12.7 KB) |
| `exp2` | 3 | `jet stirred reactor measurement` | `stirred reactor` | `Niu_2025_Phi0p2/0p9/1p4.xml` (6.1–6.2 KB) |
| `exp3` | 6 | `jet stirred reactor measurement` | `stirred reactor` | `Li_2026_Condition01..06.xml` (6.7–14.8 KB) |
| `exp4` | 6 | **`ignition delay measurement`** | `shock tube` | `Shin_Yoo_2004_MIX1..6.xml` (**3.4–3.7 KB**)，`ignitionType: target="p" type="d/dt max"` |
| `exp5` | 2 | `outlet concentration measurement` | `flow reactor` | `Hjuler_1995_Set13..14.xml` (6.9–12.9 KB) |
| `exp6` | 3 | `outlet concentration measurement` | `flow reactor` | `Duo_Wenli_1991_Condition01..03.xml` (4.9–10.9 KB) |
| `exp7` | 6 | `outlet concentration measurement` | `flow reactor` | `Alzueta_2024_Set1..6.xml` (5.9–11.0 KB) |
| `exp8` | 1 | **`laminar burning velocity measurement`** | `flame` | `Takizawa_2008_LBV.xml` (**4.1 KB**) |
| `exp_pw` | 3 | `jet stirred reactor measurement` | `stirred reactor` | `Du_Wang_2026_Phi0p5/1/2.xml` (6.6 KB) |

**推荐供后续 `T14` 参考的 2 组小型真实候选基准（须业主在 §4 第 2 项显式放行后方可复制使用）**：
1. **`T14-1` (`ignition`) 首选真实候选**：`exp4\Shin_Yoo_2004_MIX1.xml`（仅 `3,670 B`，激波管点火，判据 `target="p" type="d/dt max"`，无 `OH*` 物种映射争议）搭配**配对完整且物种数最小**的原生机理 `mech\N_CHO_mechanism_2406_revised_240725.inp`（176 物种，无 `OH*`）+ `mech\N_CHO_therm_2406.dat`（如需同时验证含 `OH*` vs 缺 `OH*` 回退对比，可另选 `mech\26092002_clear.inp`（199 物种，含 `OH*`，配对 `therm.dat` 须先由业主确认））。
2. **`T14-4` (`jsr`) / `T14-5` (`flame`) 后续候选**：
   - `jsr`：`exp2\Niu_2025_Phi0p9.xml`（`6,142 B`，单当量比独立 PSR）；
   - `flame`：`exp8\Takizawa_2008_LBV.xml`（`4,068 B`）搭配唯一自带完整输运文件的 `mech\Mech25_47_v1_NH3_CH4_260324_{MECH.inp,THERM.dat,TRAN.dat}`（194 物种）。

> 现存 `exp*` 中未见 `time profile` 与 `burner_profile` 类型 XML；`T14-2`（`profile`）与 `T14-6`（`burner_profile`）仍优先采用仓库 `examples/respecth/synthetic-time-profile.xml` 与 `synthetic-burner-profile.xml`。

### 2.3 同版手工 Chemkin v252 对照流程

1. 使用**同一版本 v252**（GUI 导出或官方参考输入）准备基准项目，在独立对照目录手工依次执行：`run_chemkin_env_setup.bat` → `chem.exe`（及火焰所需 `tran.exe`）→ 对应反应器程序 → `GetSolution.exe`（`-nosen -norop -all` 与 `-mass`）。
2. 将手工生成的 `reactor.inp` 与 `chemkin_cli` 自动生成的 `reactor.inp` **逐字段比对**（关键词、SI 值、写入单位、有效数字 `.17g`、配气求和、容差 `RTOL`/`ATOL`、采样间隔 `DTSV`）。
3. 核验 `chem.out` 物种表/反应计数与完成标记（`NO ERRORS FOUND`）、反应器日志完成标记（封闭批次 `THE SPECIFIED END TIME HAS BEEN REACHED`，PSR/火焰须在对应子卡单独核实真实 v252 结束标记）。
4. 比较手工导出 `CKSoln.ckcsv` / `mass.ckcsv` 与 `parse_solution` 解析后的 SI 轨迹与目标预测值：同数据解析误差**只允许末位舍入误差**。

### 2.4 数值对照容差与判据

> **概念区分（必读）**：
> - **跨后端 Cantera 初筛容差（非火焰 `2%` / 火焰 `5%`，浓度绝对 `1e-6 mol/m³`、其余 `1e-8 SI`）**：是 `T14` 验证阶段的**结果比对及格线**——用来判断 `chemkin_cli` v252 与 Cantera 算出的最终物理预测值是否足够接近；**它不是求解器内部的积分容差**。
> - **求解器内部数值积分参数（`RTOL / ATOL / DTSV` 等）**：控制单个反应器积分器自身的求解精度，默认值见 `§2.2b`（例如 `rtol = 1e-9`、`atol = 1e-15`、`ignition_min_intervals = 1000`）。

先证明两侧的**科学模型、单位、机理、边界条件、初始配气和观测判据完全相同**，再逐目标计算误差：

$$\left|y_{\text{cli}} - y_{\text{ref}}\right| \le \max\!\left(\text{atol},\; \text{rtol} \times \left|y_{\text{ref}}\right|\right)$$

| 对照类别 | 相对阈值 (`rtol`) | 绝对阈值 (`atol`) | 说明 |
| --- | ---: | --- | --- |
| **跨后端 Cantera 初筛 · 非火焰**（`ignition`/`profile`/`pfr`/`jsr`） | **2%** (`0.02`) | 浓度：`1e-6 mol/m³`<br>其余：`1e-8` 对应 SI 单位 | 沿用 `tests/test_chemkin_integration.py` 与 `CHEMKIN_CLI.md §6` |
| **跨后端 Cantera 初筛 · 火焰**（`flame`/`burner_profile`） | **5%** (`0.05`) | 浓度：`1e-6 mol/m³`<br>其余：`1e-8` 对应 SI 单位 | 沿用 `tests/test_chemkin_integration.py` 与 `CHEMKIN_CLI.md §6` |
| **同版本、同输入手工 v252 对照** | **预先锁定更严界限** | 按导出有效位数预先锁定 | **禁止**套用 2%/5% 跨后端初筛线，亦禁止事后放宽阈值 |
| **同数据解析（`CKCSV` → `trajectory.h5`）** | 末位舍入误差 | 末位舍入误差 | 验证单位换算、插值与 `extract_ignition` 无偏差 |

### 2.5 收敛性复核规程

> **执行边界**：以下加严复核**仅在 `T14` 资格验证与显式用户请求时执行**，不得改变日常生产单次求解策略。

| 模型 | 复核动作 | 通过判据 |
| --- | --- | --- |
| `ignition` / `profile` | 将输出采样间隔 `sample_interval_s`（`DTSV`）**减半**复算（至少 1 组基线 + 1 组加密） | 目标 IDT / 剖面值变化受控并记录敏感性偏差，不出现内部峰漏检或截断 |
| `pfr` | 停留时间输出间隔减半复算；核验定压恒温约束全程满足 | 目标物种/转化率收敛，压力/温度漂移在预设界限内 |
| `jsr` | 独立检查稳态分支、压力、实际体积/停留时间定义及关键物种分项误差 | 稳态残差收敛，无未声明多分支混淆 |
| `flame` / `burner_profile` | 网格加密与域宽加宽复核（`flame` 另核 Soret 与输运选项） | 燃速 `Su` / 火焰剖面关键物种对网格与域宽变化收敛 |

### 2.6 判据保全（严禁隐去异常或替代）

- **无点火 (`no_ignition`)**：无内部峰或未点火的工况必须如实记录 `no_ignition`，严禁通过放宽判据或修改 `end_time_s` 后覆盖原失败证据。
- **缺发光物种（如 `OH*`）与替代判据（业主已确认规则）**：
  - 缺失 `OH*`（或文献点火定义不受支持）的点火工况，默认回退采用 **`max(dT/dt)`**（与 Streamlit 版 `pyteck-respecth-release/src/pyteck/respecth/profile_inputs.py:91-106,111-123` 一致；通过配置 `ignition_fallback: 'none'` 可禁用）。
  - **强制显式标注与隔离**：每次替代必须在回执 `ignition_definition_used`、`ignition_substitution` 与报告正文中显式标注原定义、有效定义及原因，**严禁隐去缺 `OH*` 事实，也不得将 `max(dT/dt)` 替代工况与真实含 `OH*` 的工况混排于同一正式榜**。
  - **仅限定义不可实现时触发**：绝不得以 `max(dT/dt)` 掩盖真实的未点火 (`no_ignition`) 或峰值落在时间窗边界的失败工况。
- **退出码 0 但内容失败**：日志缺少完成标记、包含报错/许可拒绝关键词、ZIP 截断、CKCSV 缺列或单位未知时，一律判为对应错误码（`preprocess_failed` / `not_converged` / `export_failed` / `output_incomplete` / `unit_unknown`），严禁误报成功。

### 2.7 许可签出与归还证据要求

> **硬性规则**：**严禁仅凭反应器/导出进程消失推断许可证已释放。**

每张 `T14-k` 实算子卡必须记录以下许可闭环证据（脱敏，不写入服务器凭据、私钥或用户名）：

1. **运行前基线**：记录本机许可工具查询快照（或在回执注明许可状态来源与时间），此时 `license_status` 由 `unknown` 进入待验证态。
2. **运行期间观测**：保留 `chem.exe` / 反应器 / `GetSolution.exe` 的阶段日志摘要及脱敏许可诊断；如遇签出失败，记录 `license_error` 并置 `license_status = "unavailable"`，**立即停算，禁止无限重试**。
3. **运行后归还核验**：
   - 在 Job 对象层面核验 `members_after == 0` 且 `handles_after == 0`（证明无孤儿进程与泄漏句柄）；
   - 通过独立许可状态复查（或业主指定的许可监控手段）确认对应 feature 槽位已归还/释放，附**前后对照时间戳与摘要**；
   - 若本机无法直接查询许可池归还状态，必须将许可归还项标注为 `HOLD / license_release_unverified`，报业主人工确认后方可推进下一并发或翻转资格。

### 2.8 单格翻转 `production_enabled: false → true` 的精确门禁与回退

**翻转门禁（全部满足方可申请将该单格由 `false` 改为 `true`）**：
1. 对应 `T14-k` 子卡在隔离目录 `E:\ptwork\runs\t14-k-*` 实算完成，且原始输入、`chem.asc`、`solution.zip`、导出的 `CKSoln.ckcsv`/`mass.ckcsv`、`trajectory.h5`、`case.json`、`receipt.json` 及 SHA-256 清单齐全；
2. 同版手工 v252 逐字段输入对照、跨后端 Cantera 初筛容差（非火焰 2% / 火焰 5%）、同输入更严界限及收敛性复核全部 **PASS**；
3. 异常反例核验未破坏判据保全（无点火、退出 0 内容失败、单位未知、旧输出拒绝均正确拦截）；
4. 许可签出与归还证据闭环（含 `members_after == 0`、`handles_after == 0` 且非仅凭进程消失推断）；
5. 经 **Astra** 独立审阅签发 PASS，仅修改该单格对应的 `capabilities.py` / 已验收版本适配表条目，**不得**连带翻转其他未验收格；`runtime_observed` 与对应模板/程序/运行库 SHA-256 绑定冻结，日后任一指纹漂移即自动失效并回到 `HOLD`。

**回退机制**：
- 任一生产回归、指纹漂移（`version_mismatch` / `installation_changed`）、许可异常或数值失配出现时，立即将该单格 `production_enabled` 置回 `false`、`qualified` 置回 `false`，原因恢复为 `t14_qualification_missing` 或具体故障码；
- 回退仅影响该单格，已验证通过的其他格与离线结果读取（`can_view` / `can_score` / `can_plot`）保持不受影响；
- 保留原 `receipt.json` 与故障日志用于复现，不得删除既有验证归档。

---

## 3. 即插即用 Sol 子卡模板（`T14-1: v252 ignition` 范例）

以下模板可直接复制派发给 **`gpt-6.2-sol`**（全新上下文 `fork_turns="none"`），前置条件为第 4 节业主许可授权确认清单已签发。

```markdown
# 任务卡：T14-1 · Windows v252 `ignition` 商业实算资格验证

> 显式指定模型：`gpt-6.2-sol`（全新上下文 `fork_turns="none"`）。
> 先读 `docs/guides/project-vnext/{FINAL_ARCHITECTURE_DECISION,SPEC,REVIEW,TASKS,CHEMKIN_CLI,T14_QUALIFICATION_PLAN}.md` 及 `T12a`/`T13` 交接报告。
> 严禁修改 `E:\gaseq-rust\gaseq-rs`、真实用户项目/归档/原始实验或系统 `PATH`/许可证配置。
> 严禁 `git commit` / `git push`，严禁自行转派或改用其他模型。
> **若本卡启动前未收到业主签署的 T14 许可授权回执（槽数上限、允许目录、单案超时、失败即停阈值），立即停机并报告 `BLOCKED: owner_authorization_missing`。**

## 目标与范围
- 仅验证单格：`Windows v252 × ignition × 原生气相封闭批次 (CKReactorGenericClosed.exe)`。
- 代码写集：原则上**只读**运行既有 `chemkin_cli` 协议（`_run_validation`）。仅在实机日志格式/结束标记/导出标签与 `T13` 替身假设不符时，做**最小** `src/pyteck/respecth/backends/chemkin_cli/` 与对应测试修复（先保留失败证据再修），并报告 Astra。
- 本卡**不得**自行翻转 `production_enabled` 为 `true`（由 Astra 验收通过后单独立变更放行）。

## 目录隔离（强约束）
- 计算暂存根（`scratch_root`，短 ASCII、私有本地）：`E:\ptwork\runs\t14-1-<id>\scratch`（完整根长度 ≤ 64 字符）
- 验证归档根（`archive_root`，与 scratch 互斥）：`E:\ptwork\runs\t14-1-<id>\archive`
- 同版手工对照目录：`E:\ptwork\runs\t14-1-<id>\manual_v252`
- 确认以上目录均位于活动工作区外且不含 `.pyteck/`；`protected_roots` 必须传入主仓库与真实用户目录。

## 输入冻结与核验
1. 核对 `AWP_ROOT252` 对应 17 项组件 SHA-256 与 `T12a-v252-read-only.json` 一致，记录 `build_id`。
2. 冻结 `templates.py` `_TEMPLATE_HASH = f727147977e8da1cbde71f23e9d198b51507af69b23d2b213a3cf7c2ca5310e9`。
3. 冻结最小算例（业主授权范围内的原生 `H2/O2` `.inp` + `therm.dat` + 合成 XML / 经授权基准）及反应数 `reaction_count`，记录输入文件 SHA-256。
4. 显式设置 `retain_raw = 'all'`，`max_workers = 1`（或业主授权上限，默认 1）。

## 执行步骤
1. **手工对照**：在 `manual_v252` 用同版 v252 运行一次基准算例，留存手工 `reactor.inp`、`chem.out`、`reactor.out`、`CKSoln.ckcsv`、`mass.ckcsv`。
2. **协议实算**：调用 `protocol._run_validation` 执行基线算例，逐字段核对自动与手工 `reactor.inp`，以及 `chem.out`/`reactor.out` 完成标记。
3. **Cantera 初筛与收敛复核**：执行同模型/同机理/同判据 Cantera 对照（2% / `1e-8` SI）；将 `DTSV` 减半复算一次核验 IDT 收敛性。
4. **反例与判据保全**：至少覆盖 1 例无点火或截断工况（核验返回 `no_ignition` / `output_incomplete`，严禁隐去）。
5. **超时 / 取消与清理核验**：按业主授权上限设置 `timeout_seconds`（取配置与全局较短者）。在每个阶段结束及清理后确认：
   - Job 对象 `members_after == 0`、`handles_after == 0`；
   - `scratch_cleaned == true`（若未排空则为 `quarantined` 并停机报告）；
   - 独立许可状态核验（禁止仅凭进程消失推断许可已归还）。

## 交付物格式（落盘至 `archive` 与本工单目录）
- `T14-1-handoff.md`：结论（`PASS / FAIL / HOLD`）、环境与组件核对、逐目标数值表（参考/实测/绝对误差/相对误差/阈值/判据）、收敛性偏差、异常与替代判据说明、许可签出与归还证据。
- `T14-1-validation.json`：结构化回执，含每案 `attempt_id`、`case.json`、`receipt.json`、`trajectory.h5`、`preprocess`/`solve`/`export` 耗时与退出码、SHA-256 校验表、Job 清理字段与许可核验时间戳。
- 脱敏说明：确认全部交付文件不含许可服务器凭据、私钥、token 或未授权用户信息。
- 若有源码最小修复：附修改清单、红绿测试日志、回退方法及 `sha256` 前后对照 CSV。
```

---

## 4. 业主许可授权确认清单（启动真实 v252 实算前一次性确认）

在派发 `T14-1`（或任何真实商业 Chemkin 实算子卡）前，请业主一次性确认并签署以下 5 项边界：

| 序号 | 确认项 | 建议默认值 | 业主确认 / 填报值 | 约束作用 |
| ---: | --- | --- | --- | --- |
| 1 | **许可槽数上限** | `max_workers = 1`（单槽串行，同时仅签出 1 份商业求解许可） | `[待业主确认]` | 防止抢占团队/业主许可池，严格限制并发签出 |
| 2 | **允许的算例 / 机理目录** | 仅限仓库 `examples/respecth/` 派生测试副本，以及 `§2.2c` 只读盘点中经业主点名放行的真实基准（推荐首选：`D:\BaiduSyncdisk\Works\CH3NH2\机理优化\exp4\Shin_Yoo_2004_MIX1.xml` 与 `mech\N_CHO_mechanism_2406_revised_240725.inp` + `mech\N_CHO_therm_2406.dat`；后续候选：`exp2\Niu_2025_Phi0p9.xml`、`exp8\Takizawa_2008_LBV.xml`、`mech\Mech25_47_v1_NH3_CH4_260324_*`）。所有原始目录**严格只读**，须先复制到 `E:\ptwork\runs\t14-*` 副本后实算；如另用 `mech\26092002_clear.inp`（含 `OH*`），须同时明确其配对 `therm.dat` | `[待业主确认]` | 防止未经授权触达或外泄真实实验与机理数据 |
| 3 | **最大单案超时 (`timeout_seconds`)** | 非火焰 **300 s**（5 分钟，硬上限 ≤ 1800 s）；火焰子卡后续另核 | `[待业主确认]` | 控制卡死/慢收敛算例占用许可的最长时间 |
| 4 | **失败即停阈值** | 遇到任一 `license_error` → **立即全卡停机（阈值 = 1）**；非许可类失败（`not_converged` / `preprocess_failed` / `timeout`）→ 最多连续 **2 次**即停机并保留现场 | `[待业主确认]` | 禁止无限重试耗尽许可或掩盖安装/模板问题 |
| 5 | **许可归还核验与原始留档策略** | 允许的许可池只读查询命令/人工复核联系人；`retain_raw = 'all'`（仅验证卡保留 `chem.asc`、`solution.zip`、CKCSV，确认脱敏后入档） | `[待业主确认]` | 满足 §2.7“禁止仅凭进程消失推断许可已释放”的审计闭环 |

---

## 5. 本规划文件核验声明

- 本文件仅为 `T14-PREP` 纯文档规划产物，创建时未修改 `src/`、`tests/`、`desktop/`、既有 `docs/guides/project-vnext/*.md`、`pyproject.toml`、`E:\gaseq-rust\gaseq-rs` 或任何真实用户数据。
- 创建过程**零启动**任何真实商业 Chemkin 求解器、环境脚本或 `ansys.chemkin.core`。
- 所有 6 格当前状态保持 `HOLD / production_enabled=false`。
