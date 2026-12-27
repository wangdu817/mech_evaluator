# Chemkin ROP 与原生敏感性分析实施计划（修订版）

修订日期：2026-11-10。状态：供实施评审；本轮仅审查现有代码、官方文档和本机安装文件，未修改功能代码，未执行新的原生求解。

## 1. 修订结论与范围

本版替代 2026-11-09 计划，并按用户要求明确：

- Chemkin 原生敏感性和原生 ROP 为生产计算主路径；删除中心差分优先、生产差分步长及 1+4N 扰动重算方案。不自动回退扰动法或 Cantera。
- 点火敏感性只保留现有 Cantera 同定义的固定时刻温度目标 `temperature_at_fixed_time`，删除点火延迟导数及对应 UI/CLI/验收需求。
- 优先解决“开启原生计算 → 完整输出 → 提取 → 数学定义对齐”的闭环。没有 Python 数组 getter 不代表没有原生分析能力；官方 XML Solution/GetSolution 是可采用的结果读取路径。
- 少量有限差分仅可用于测试阶段独立校验原生导数，不是生产方法或功能完成的替代证据。

本计划仅替代旧后端 SPEC 中禁止 Chemkin ROP/敏感性的条款。当前项目库、保存修订、会话管理、只读输入与旧结果、SI 单位、隔离进程等要求继续有效。不修改 Cantera 算法，不修复 JSR 原生崩溃，不新增反应路径、机理优化、表面/多相/真实气体分析。

## 2. 现有实现审查

### 2.1 Cantera 敏感性

| 当前路径 | 实际算法与目标 | 应对齐的行为 |
| --- | --- | --- |
| `analysis.compute_sensitivity` → `native_analysis.native_reactor` | `add_sensitivity_reaction` + ReactorNet 前向敏感性方程；PFR 出口、profile 指定时刻组分/浓度、独立 JSR 稳态 | 一次积分处理选定反应；保存同一分析状态的全部物种矩阵，切换展示物种不重算 |
| `observable_derivatives` / `save_species_sensitivities` | Cantera 归一化 Y 敏感性先转 dY，再由精确链式法则转 dX、dC；浓度包含总摩尔密度变化 | 不把 Y 系数当 X 系数；不假设定容时总摩尔浓度不变 |
| `_native_temperature` / `compute_temperature_sensitivity` | 同一初态积分到固定 t*，读取 `net.sensitivity('temperature', j)` | 温度敏感性代理，不是点火延迟导数；默认 t* 为原工况模拟点火时刻，可显式修改 |
| `native_analysis.native_flame` | `FreeFlame.get_flame_speed_reaction_sensitivities()` 原生伴随燃速敏感性 | 不用某位置温度或网格速度敏感性冒充燃速导数 |

审查发现：

- 正常敏感性入口已走原生方法；`delta` 只为兼容保留，未参与现行计算。`_solve_observable`、`sensitivity_coefficients` 是残留/辅助扰动代码，不代表现行默认算法。
- 状态敏感性当前采用 Cantera 默认状态/敏感性容差，明确报告 `tolerance_verification=False`。原工况预测验证不等于敏感性加严验证。
- JSR 除状态稳态还检查导数连续三个窗口稳定；continuation 分支敏感性暂不支持。当前 burner_profile 不支持敏感性。
- 点火温度入口虽可附带保存全物种矩阵，但用户分析目标只有温度，Chemkin 不必因此强制计算所有物种敏感性。
- `species_sensitivity_view` 目前写死 Cantera 方法标签，接入 Chemkin 时必须从矩阵元数据提供真实后端/方法。

### 2.2 Cantera ROP

`analysis.reaction_contributions` 在保存状态 T/P/Y 上调用 Cantera 原生正逆反应进度速率和物种净源项，再按计量组装；没有逐反应扰动求解。

```text
F_ir = ν_products,ir qf_r + ν_reactants,ir qr_r
D_ir = ν_reactants,ir qf_r + ν_products,ir qr_r
N_ir = F_ir - D_ir
```

F、D 是含正逆通量的总生成/总消耗，按 F+D 排名；检查 ΣN 与原生物种净源项一致。Cantera 的 kmol/(m³·s) 乘 1000 转 mol/(m³·s)。

- PFR 对完整停留时间域的每个保存状态做梯形积分，输出 mol/m³；另保留局部曲线和体积加权检查，不能把该积分直接解释为出口浓度差。
- 其他类型采用指定局部状态，单位 mol/(m³·s)；JSR 仅计化学源项，不含进出口输运。
- Top-N 和曲线抽样只影响显示；全反应守恒和 PFR 积分不按 Top-N 截断。
- `analysis_reconstruction.full_trajectory` 对压缩历史按需重建、核对原预测。ROP 记录请求与实际坐标，不域外外推。

### 2.3 Chemkin 当前缺口

`analysis_support.py` 及 UI/CLI/job/cache/reconstruction 目前全面拦截 Chemkin。`native.py` 只读取状态与燃速，未启用原生分析关键字、解析 SEN/ROP 输出。`process.py` 目前只保留 log/out/sum 和状态 HDF5，未回传的 XML ZIP、ckcsv 会随临时目录删除，实施时必须补齐产物管理。

此前 v252 只验证了 PFR、ignition、profile、flame 的普通求解，不能据此声称新增原生分析已可用。v252 JSR 的原生访问错误、burner_profile 温度曲线接口要求 v261 以上的限制继续保留。

## 3. 已核实的原生入口与文档

通过 Context7、已安装 PyChemkin 0.2.0 源码及 Ansys v252 官方手册核对：

| 功能 | 入口 | 事实与待验证边界 |
| --- | --- | --- |
| 敏感性开关 | `ReactorModel.setsensitivityanalysis` | 生成 ASEN、ATLS/RTLS、EPST/EPSS；开启计算不等于成功读取系数 |
| 敏感性变量 | `ASEN TEMP`、`ASEN ALL`、自由火焰 `ASEN FLRT` | helper 默认无变量列表；应经合法 keyword 接口设置，不能把字符串传入 bool 参数 |
| ROP 开关 | `set_rop_analysis` → AROP/EPSR | 模型适用性、输出内容需逐项确认；不能对所有火焰模型盲目套用 AROP |
| 正逆速率/物种源项 | `Mixture.reaction_rates` / `KINGetGasReactionRates`、`Mixture.rop()` / `KINGetGasROP` | 原生 qf/qr 和总净源项，单位 mol/(cm³·s)，转 SI 乘 10⁶ |
| 敏感性文件读取 | XML Solution → `GetSolution.exe` → `.ckcsv` | 本机 bin 已有 GetSolution.exe、GetSolutionData.exe、GetSolutionCheck.exe、CKSolnTranspose.exe；仅核实存在，未执行新求解 |
| 结果选择 | `CKSolnList.txt` 与 GetSolution 选项 | 支持选择 SEN/ROP/变量；提取应保留完整所需反应及零值，不能把 Top-N 当计算范围 |

官方说明敏感性写入 XML Solution；瞬态原生累计敏感性不能用 `SSTT` 的局部敏感性替代。已检查的 wrapper 未发现公开敏感性矩阵 getter，故官方文件输出是明确实施路径，不因此判定只能扰动重算。

资料：

- [PyChemkin ReactorModel](https://chemkin.docs.pyansys.com/version/dev/api/ansys/chemkin/core/reactormodel/ReactorModel.html)
- [Ansys v252 ASEN/AROP/阈值](https://ansyshelp.ansys.com/public/Views/Secured/corp/v252/en/chemkin_in/i23058843576645751420.html)
- [敏感性归一化与物种变量](https://ansyshelp.ansys.com/public/Views/Secured/corp/v252/en/chemkin_th/i98356.html)
- [原生 ROP 定义](https://ansyshelp.ansys.com/public/Views/Secured/corp/v252/en/chemkin_th/pgfId-1063422a.html)
- [GetSolution 导出](https://ansyshelp.ansys.com/public/Views/Secured/corp/v252/en/chemkin_viz/i35613.html)
- [CKSolnList 数据选择](https://ansyshelp.ansys.com/public/Views/Secured/corp/v252/en/chemkin_viz/i28897.html)

## 4. 统一数学定义与输出契约

### 4.1 敏感性归一化

- 公开量为 `D_j=∂y/∂ln(parameter_j)`、`S_j=D_j/y`。记录 Chemkin 原生 A-factor/rate-constant 参数定义，未经验证不声称等价于 Cantera 双向反应倍率，尤其是 falloff/PLOG/REV/duplicate。
- 生产路径不再依赖 `set_reaction_afactor` 手工扰动。复杂反应类型由原生 SEN 输出及验证决定，不受单一 A 参数写接口的限制。
- 默认读取局部基准归一化。maximum-over-domain 归一化不与当前系数混用。Chemkin 导出的气相物种系数可已转换为 X，不能重复使用 Cantera Y→X 变换。
- 每个数组记录 Y/X 基底、是否归一化、基准值、坐标和参数编号。读到原始 dY 才做链式变换；读到归一化 SX 则用 dX=X·SX。
- 浓度转换为 `dC_i=C_total·dX_i+C_i(S_P-S_T)`，其中 SP 是压力对参数的对数导数。定压等温 PFR 中 SP=ST=0；定容 profile 中不能把 SP 设零。必要导数不全则该观测不支持，不以 X 系数代替。
- 近零值保留可获得的原始导数，归一化系数为 null；只有归一化/阈值过滤结果时，不能恢复不存在的原始数据或把缺失列补零。HDF5 未提供的 Y/C 量标 unavailable，不伪造数组。

### 4.2 点火温度敏感性（唯一点火目标）

固定 t*=原工况模拟点火时刻，或用户指定的域内正时间。采用同一初态和绝热定容模型，在该时刻读取：

```text
S_T,j(t*) = (1/T(t*)) × ∂T(t*)/∂ln(parameter_j)
D_T,j(t*) = T(t*) × S_T,j(t*)
```

优先 ASEN TEMP；若只能原生输出全变量，提取温度并记录实际计算范围。优先积分/输出到 t*；若必须插值，验证输出步长误差并记录真实坐标，不能无说明地使用最近点。温度基线对照原保存/重建的同一时刻值。目标 key 保持 `temperature_at_fixed_time`，不新增延迟导数、放热峰敏感性或局部 SSTT。

点火页面只选择温度目标；不要求选择物种才能启动敏感性，也不强制持久化全物种导数。已有完整矩阵可附带保存，但不扩充点火目标。

### 4.3 火焰燃速敏感性

ASEN FLRT 为候选原生入口。固定入口 T/P/X、面积和输运边界时，燃速等于质量通量除以入口密度；只有证明入口密度对动力学参数不变，并核对 FLRT 定义/单位后，才将其归一化系数映射为燃速系数，恢复 m/s 导数。不得把局部温度或网格速度系数当燃速；method 记为实际 Chemkin 原生算法，不宣称是 Cantera adjoint。

### 4.4 ROP 的 gross 与 net

Chemkin 原生表/后处理存在按反应净贡献归一化的输出，与项目现有正逆向总生成/总消耗可能不同；即使净源项一致，排名和占比也可能不同。

优先保留原生 AROP/官方后处理结果，记录 `rop_definition`、单位、归一化分母及截断设置。默认与 Cantera 对齐的 gross 口径若缺必要通量，使用 Chemkin 原生 qf/qr 加计量结构按第 2.2 节组装，仍是原生速率计算，无扰动求解。两个口径独立保存、标注和缓存，不互相覆盖。

只有归一化或 Top-N 数据时，不能还原全反应物理速率。跨后端比较必须同口径；PFR 全域积分物理速率，不能积分归一化百分比。

## 5. 实施阶段与验收门槛

### P0：先验证原生分析闭环

1. 按 batch/PFR 等价模型、点火温度、profile、自由火焰建立能力矩阵，分别记录普通求解、关键字接受、SEN 实际计算、文件输出、解析/数值验证。
2. 隔离小机理确认 ASEN/AROP 经 KINAll0D_SetUserKeyword 或相应模型关键字通路实际进入引擎；确认 XML/诊断输出不被 suppress/NO_XMLOUTPUT_WRITE 设置关闭。
3. 读取优先已验证的官方数组 API；无可用 getter 时运行 GetSolution，在隔离任务内转 ckcsv 并解析为统一矩阵。仅开启 ASEN 后读取只含 T/P/Y 的 KINAll0D_GetGasSolnResponse 不算完成。
4. EPST/EPSS/EPSR 可能在写 XML 前过滤系数，使用实际版本允许的零/最小阈值与 ALL 导出，验证弱系数、严格零、负值及完整反应数。GetSolution -all 不能恢复求解时已过滤的数据；过滤不可关闭则报告 sparse/thresholded。
5. PyChemkin CFD API 若未输出所需分析文件，验证同版本官方批处理可执行程序的等价输入与原生分析导出，作为原生备用通路；必须证明模型/机理/基线一致。仍不可读则报告未完成/unsupported，不改用生产扰动法。
6. 建立原生 1-based 反应编号与项目 0-based index 双射，核对方向、计量、可逆性、重复反应和原生输入哈希，不能仅凭反应数或方程排序。

退出条件是实际 SEN/ROP 小样、提取命令和解析契约；不能只凭方法存在/关键字接受宣告本机分析已可用。

### P1：原生敏感性接入

- 优先 PFR 出口、profile 固定时刻组分/可验证浓度、点火温度；一次原生敏感性计算获取请求反应，不按 N 条反应排成 4N 扰动任务。
- 原生可选子集则按用户反应范围计算；只能算全反应时报告 computed/requested 范围，读取后筛选。同一状态/坐标与参数范围的完整矩阵支持多物种显示复用，缺项不能凭缓存推断。
- 原生分析状态容差和 ATLS/RTLS 分别记录请求、有效值及默认来源，不直接把 Cantera 数值默认套给 Chemkin。
- 基线与原保存观测一致；有限矩阵不等于完成容差加严验证。未额外验证时如实 `tolerance_verification=False`，开发验收另外检查状态/敏感性容差、保存步长与网格，记录真实运行次数。
- 自由火焰在 P0 验证 FLRT→燃速及结果读取后接入，保持燃速基线、网格/域宽检查。
- JSR/burner 当前限制不变；未来 JSR 开放需独立验证导数稳态和分支，不用局部 SSTT 或不同稳态模型绕过当前崩溃。

### P2：原生 ROP 接入

- 已有可信局部状态时可通过原生速率直接分析，无需重复积分。缺内部状态/PFR 全域才按原后端重建；需原生分析输出时，在独立诊断任务启用后求解并核对基线。
- 接入原生 net 表和 qf/qr→gross 适配，明确口径；实现物种/反应重排、单位、净源项平衡、全域积分及粗化/加密检查。
- 火焰按模型适用的原生输出或状态速率 API 读取，不因继承 helper 就认定 AROP 对所有模型有效。
- 局部 ROP 与重建/敏感性能力分开；受限模型已有完整历史可单独验证状态速率，但不能启动被阻止的求解。

### P3：公共入口、进程与保存

- 用按操作/模型/目标/输出格式判断的能力表替换全后端拦截；保留 Cantera 底层专属保护，防止通用放行后误入 SOLVERS。
- ROP、敏感性、温度、重建入口按后端分派；history_coordinates 只检查完整性，不加载 DLL/签出许可。
- 建议新增 backends/native_diagnostics.py（设置/执行）和 backends/diagnostic_io.py（XML/ckcsv/SEN/ROP 解析），复用当前调度与报告和纯数学转换。
- process.py 增加受控分析动作和产物清单，XML/ckcsv/矩阵在临时目录删除前安全物化；产物路径必须位于任务目录，不一律把普通 run ZIP 存入长期结果。
- XML 可能跨多个 ZIP 数据块，优先官方 GetSolution 顺序读取；解析器处理重复标签、正负数、科学计数及缺失列，不依赖文本 Top-N。未知格式明确失败。外部命令使用安装绝对路径、参数列表、隐藏窗口和现有取消/超时进程树管理。
- 默认长期保存统一矩阵、参数/映射/阈值、原生来源哈希和日志；原始 ZIP 可选保留。保存项目物化所有被引用依赖，不遗留临时路径、不复制 DLL/许可证。
- 修正 analysis_job 的 re-prepare，不能丢弃 backend_inputs.chemkin 后只用 YAML 分析；保持冻结原生输入与结果来源一致。
- 缓存纳入 backend、运行库/PyChemkin/兼容模式、原生输入、反应映射、参数定义、变量基底/归一化、阈值、坐标、分析源码与设置、解析器和 GetSolution 版本/可执行文件哈希，不继承 Cantera/旧差分证书。
- 矩阵复用以实际覆盖量为限：TEMP-only 无需伪造 all_species_path；全物种矩阵按记录的 X/Y/C 可用性投影。不能盲目扩大当前只对 PFR 允许的跨目标复用范围。
- checkpoint 按原生阶段/数据块/工况，不按反应×倍率；半写矩阵不得成为成功缓存。Chemkin 并发默认 1，受许可、内存和超时限制。

### P4：网页、CLI、导出与回归

- 保留现有页面和 analyze CLI，新增 chemkin_native 方法/能力提示，不增加生产 --delta；显示原生变量/反应规模、输出读取阶段及真实求解次数，不承诺反应增多没有代价。
- 点火只保留固定时刻温度及现有 --temperature-proxy，不要求选择物种；移除前版计划的延迟导数入口。
- 按工况支持 ROP-only、sensitivity-only、组合，多选中某一模型不可用不应过滤整组。
- backend/method/parameter_definition/normalization/完整性/验证状态进入结果和图表；gross/net 口径不可用同一无标签图表。
- CSV/JSON/HDF5 保存项目与原生反应编号、变量/参数定义、导数/系数/单位/状态。离线展示导出已存报告无需 DLL。

## 6. 验收证据

1. 离线测试覆盖原生 SEN 变量基底/归一化、固定温度时刻、X/Y/C 链式法则、截断与零值、反应双射、近零值、产物丢失、路径边界、取消及缓存隔离。
2. 原生一阶/可逆小机理验证解析组分导数与 ROP；绝热体系验证温度。三体/falloff/PLOG/REV/duplicate 验证原生输出及参数定义，不以手改全部 A 参数作为生产前提。
3. 测试环境对少量反应用有限差分独立核对原生导数；不进入生产方法或 fallback。跨后端只比较同参数、同观测、同坐标和同归一化结果。
4. ROP 验证 SI、完整反应净源项平衡、PFR 全域积分；专测可逆近平衡时 gross 大而 net 小的差异。
5. 真实批任务验证普通基线、原生 SEN/ROP、GetSolution、统一矩阵/报告、物种切换复用、压缩历史重建和项目保存/删除源会话后的离线展示。
6. 许可/文件缺失、关键字无效、原生异常、阈值丢数据、基线不一致分别报告；未测 v261 不标可用，普通求解通过不等于分析通过。
7. 产出 docs/validation/chemkin-analysis-validation.json，逐模型记录原生方法、文件来源、读取路径、归一化、完整性和数值验收，未完成项保留限制。

## 7. 子智能体分工与顺序

| 工作包 | 文件/责任范围 | 依赖 |
| --- | --- | --- |
| A：原生分析闭环 | ASEN/AROP/FLRT、真实样本、GetSolution、归一化/参数/反应映射契约 | P0 优先，不开发默认生产扰动法 |
| B：ROP | 原生表、qf/qr gross 适配、守恒与积分 | A 输出/映射契约 |
| C：敏感性 | 原生矩阵、温度 t*、基底/归一化转换、矩阵复用 | A SEN 样本和参数定义 |
| 主 agent：集成 | 公共分派、进程产物、缓存保存、UI/CLI、真实验收 | A 后划分独立文件，B/C 并行，避免同改 analysis.py |

先验证计算与提取闭环，再并行实现两类分析，最后开放界面。阻碍必须落实到模型不支持、输出未生成、读取链未通或定义未验证等具体环节，不把缺少 Python getter 简化为必须采用扰动求解。
