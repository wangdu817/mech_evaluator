# 新后端 chemkin_cli 的实施与验收

[主规格](SPEC.md) · [审阅证据](REVIEW.md) · [任务单](TASKS.md)

## 1. 可行性与边界

**可实施。** Ansys 提供独立的预处理器、反应器程序和结果转换工具。Windows 子进程初始化对应版本环境后，可以由应用生成输入文件、启动程序、采集输出并转换成当前结果结构。商业安装和有效许可仍然是实际求解条件。直接调用可绕开 PyChemkin 包和其原生接口版本要求。各版本的命令、关键词和输出格式仍要逐个验收。

| 界面名称 | 后端 ID | 发现与运行 | 兼容约束 |
|---|---|---|---|
| Cantera | `cantera` | 现有默认 | 不探测 Ansys |
| Ansys Chemkin · PyChemkin | `chemkin` | 保留现有 `solver.chemkin`、`doctor chemkin` 和原生子进程 | 旧 YAML、旧批次、原分析及版本限制原样识别 |
| Ansys Chemkin · 本地命令行 | `chemkin_cli` | 独立 `solver.chemkin_cli`、`doctor chemkin_cli` 和文件适配器 | 不导入 `ansys.chemkin.core`，不调用 PyChemkin 的 doctor、预处理和分析，不自动回退 |

本机只读发现 `AWP_ROOT252` 指向 `E:\Program Files\ANSYS Inc\v252`，其下 `reaction\chemkin.win64\bin` 存在环境脚本、`chem.exe`、`tran.exe`、`CKReactorGenericClosed.exe`、`CKReactorGenericPSR.exe`、两类火焰程序及 `GetSolution.exe`。环境脚本声明 25.2。本轮没有启动商业求解、探测许可或建立兼容性结论。首次验证对象为 Windows v252。旧版本可列为候选，不能仅凭文件存在就显示支持。

## 2. 用户入口和配置

任务设置提供单选后端。选择本地命令行后显示“自动发现 / 浏览本机目录或求解器文件”“检测环境”“生成并查看输入”“运行最小验证算例”。前三者默认不提交生产求解，生成输入只写隔离目录。最小验证明确提示需调用许可。每个模型分别显示文件齐备、环境可初始化、许可状态、实算验收状态与失败原因。

下表为拟新增配置字段，默认值属于提案。沿用全局后端约束，单个模拟只有一种后端。使用同一输入做跨后端比较时复制模拟。

| 字段 | 缺省 | 语义 |
|---|---|---|
| `solver.backend` | `cantera` | 直接调用显式选 `chemkin_cli` |
| `solver.chemkin_cli.location` | 自动 | 本机选定位置，允许版本根、reaction、chemkin.win64、bin 或认可的反应器 exe。统一解析为安装根和 bin |
| `solver.chemkin_cli.version` | 自动 | 期望的发行版数字字符串，如 `"252"`。指定时实际版本必须吻合 |
| `solver.chemkin_cli.max_workers` | 1 | 正整数。不得超过全局 workers、火焰并发及本机许可设置的最小适用上限 |
| `solver.chemkin_cli.timeout_seconds` | 1800 | 自准备本工况至解析结束的正有限秒数，同时遵守全局单任务时限，取较短者 |
| `solver.chemkin_cli.retain_raw` | `failed` | `none / failed / all`，控制体积大的原生解。输入、指纹、有效设置、状态和脱敏诊断始终保存 |

位置解析按显式指定 → 本机已选择版本的绑定 → `AWP_ROOT###` 与 `ANSYS###_DIR` 的版本根 → `%ProgramFiles%\ANSYS Inc\v*\reaction\chemkin.win64` 进行。只查候选，不遍历全盘。显式无效路径立即展示缺失项，不自动切换安装。自动模式先筛模型和版本，再按版本倒序列出通过验收的完整安装。若只有未验收安装，允许探测、生成输入和验证，正常生产默认禁用。多版本显示解析来源并写入计划，复现旧运行时不得自动升级版本。

本机选择是用户偏好。可移植包只带后端、期望版本、模型、已解析运行身份和来源说明。普通用户指定的独立 CLI 配置可含本机路径，相对路径按配置所在目录解析。外部导入的安装提示不能自动触发脚本执行。选择一个 exe 仅用于定位和核对安装，不接受自定义命令模板或命令字符串。

## 3. 适配层拆分

| 模块或调用点 | 改动 |
|---|---|
| `backends/config.py`、`ui_backend.py`、`cli.py` | 新枚举、字段校验、探测命令、三种标签。分离后端各自的设置，切换不会销毁另一后端的本机绑定 |
| `runner.prepare_run`、`cases.prepare_mechanism` | 先按后端路由输入准备，拆开源文件快照、机理转换与后端预处理。原始 CHEMKIN 输入不依赖 PyChemkin，不能强制以 Cantera 往返转换结果代替原文 |
| 建议 `backends/chemkin_cli/` | 分为 discovery、environment、inputs、templates、process、parse、capabilities。版本差异限于已验证适配表，不散落在 GUI |
| `runner._run`、`task_executor.py`、`solvers.simulate_case` | 共用已确认计划、取消与超时。显式分派第三后端。每次尝试独占目录和输出，不能重复发单 |
| `backend_identity.py`、`case_reuse.py`、`workload.py` | 同一身份算法校验直接命中、宽松复用和历史比较。旧档缺适配器证据时不做宽松匹配 |
| `analysis_support.py`、`analysis_reconstruction.py`、`saved_runs.py`、`project_repository.py` | 已有结果支持离线读取。首版 CLI 的 ROP 和敏感性计算显式不支持。按清单保留原始解及依赖 |

现有 `backends/native_diagnostics.py:84–145` 已用 GenericClosed 与 GetSolution 做过敏感性处理，但先通过 PyChemkin 创建化学集及链接文件。可提取输入编排、输出检查经验。现有 `backends/diagnostic_io.py:40–78` 可复用为一维 CKCSV 结构读取器。不要把其通过当成模型、单位和完整度均已核验。现有 `backends/process.py` 的原生子进程入口导入 PyChemkin 路径，只提取通用的进程生命周期管理。

## 4. 文件与进程协议

1. **发现。** 校验同一安装下的环境脚本、数据模板、预处理器、目标模型和导出器。记录发行版、关键程序与模板哈希、运行库版本、识别依据。发行目录与实际运行版本不符则阻断。发现阶段不调用求解器，许可未知如实显示。
2. **隔离。** 每个 attempt 分配短 ASCII 工作目录，内部只用固定文件名。允许用户的项目路径有中文、空格和长目录。先核对可写、空间、路径长度和版本。使用已选安装自带的 `run_chemkin_env_setup.bat` 在专用子进程初始化，校验初始化状态及实际 bin。环境只给本任务，禁止修改全局 PATH、系统变量或许可证设置。受控启动器仅调用已识别的安装脚本，模型程序用绝对路径和参数列表，避免将用户输入拼入 shell。隐藏后台窗口。
3. **源文件。** 原生 `.inp`、热力学和可选输运保留原字节，记录 sha256、相位、物种映射和转换日志。YAML 机理按当前可支持子集单独转换，核对物种、反应、第三体、重复反应、压力依赖、热力学和必要输运。无法证明等价时按输入类型拒绝，保留原生输入路线。转换缓存必须重新校验摘要。基础应用仍可依赖 Cantera 做机理支持或后处理，CLI 实际求解不得由 Cantera 代跑。
4. **预处理。** v252 气相参考参数为 `chem.exe -i chem.inp -o chem.out -d therm.dat`。检查进程状态、诊断文本、全新且非空的 `chem.asc`、可核对的物种及反应表。需要输运时追加对应版本输运预处理，保留其日志与链接身份。按官方流程准备本次工作目录所需的 `chemkindata.dtd`。仅在完全相同的版本、工具、输入与选项下复用只读预处理产物，每个 attempt 取得独立工作副本。预处理缓存用暂存和原子发布。
5. **编写反应器输入。** 由版本和模型模板渲染运行条件、配气、压力、温度、容积、终止条件、容差、输出采样和传输选项。保存 SI 值与实际写入值、单位和文本摘要。模板应来源于该版本手册及官方算例或本地 GUI 导出的已核对输入。缺参数或未知关键词拒绝生成，不能用未核对的其他版本模板继续。
6. **运行。** 官方 PSR 参考形态为 `CKReactorGenericPSR.exe -i psr__gas.inp -o psr__gas.out`，其默认解为 `XMLdata.zip`。项目已有 GenericClosed 使用 `-i/-o/-x/-c` 的实例。分别验收各自参数和结束标记，禁止将一个模型的成功关键词套给全部模型。保存退出码、用时、输入摘要、stdout、stderr 和求解日志，拒绝空解、旧解、未达终点或未收敛。
7. **导出和解析。** 以当次 XML 解调用同版本 `GetSolution.exe`，按验证后的变量清单导出 `CKSoln.ckcsv`。固定工作目录中不得残留旧 `CKSolnList.txt` 或历史输出。检查预期 solution block、列数、物种名唯一性、单位、轴、完整性、有限性、终点、物理范围和全部目标。转换为 SI 后才提取观测量，缺列不补零，不按列序猜测，不外推。保留原坐标、采样分辨率和转换关系。
8. **提交和取消。** 通过完整性检查后先发布历史文件再发布工况 JSON，最后追加批次回执。未提交文件不能被缓存命中。取消、单项跳过、父 worker 超时、崩溃均只清理本次进程树，确认无孤儿和无占用锁。反应器、预处理和导出阶段均需受控。处理超时与许可错误分开，不进行无限重试。失败保留独立日志与可复现输入，脱敏环境和用户名。
9. **身份。** 记录实际版本、安装构建身份、可执行文件和运行库标识、预处理选项、输入字节、有效模型、数值参数、导出模板、解析器与适配器摘要。路径和并行度仅作运行元数据。每个后端只哈希实际依赖。严禁从当前源码重新推导历史适配器版本后宣称匹配。

最小错误码包括 `installation_missing`、`version_mismatch`、`unsupported_model`、`environment_failed`、`license_error`、`input_invalid`、`preprocess_failed`、`solver_failed`、`not_converged`、`no_ignition`、`export_failed`、`output_incomplete`、`unit_unknown`、`timeout`、`cancelled`。每项映射到主规格的阶段、工况与可重试性。退出码 0 只说明进程报告正常结束。

## 5. 模型适配与放行顺序

| 顺序 | 当前模型 | 直接调用候选 | 验收重点 |
|---|---|---|---|
| 1 | ignition | CKReactorGenericClosed | 绝热定容。T、P、物种质量分数按现有判据重算 IDT。捕获内部峰，验证采样加密，截断或无点火不能报成功 |
| 1 | profile | CKReactorGenericClosed | 反射激波后绝热定容，t=0、原始测点、多个物种共用轨迹，X 和浓度分别核验 |
| 2 | pfr | CKReactorGenericClosed 的定压给温度模式 | 对齐现有等温定压流体微团和停留时间终点。直接改用空间 PlugFlow 会改变模型，须另立模型定义 |
| 3 | jsr | CKReactorGenericPSR | 优先补足本机 PyChemkin 的缺口。核对等温、压力、实际体积、质量流量、停留时间定义与稳态分支。先独立初始化，延续链另验 |
| 4 | flame | CKReactorFreelyPropagatingFlame | 入口温度、输运、Soret、域宽、网格独立性及燃速 SI 转换 |
| 4 | burner_profile | CKReactorBurnerStabilizedFlame | 给定 T(z)、质量通量、轴向坐标和物种基准，不能将观测温度剖面当作独立入口温度 |

所有组合初始为未验收。建议在第 1 组通过后并行准备 JSR 对照资料，优先暴露 v252 版本差异。某一类受阻不阻止已通过的类。单模型真实通过不授予其他模型能力。两条 Chemkin 路线各自维护矩阵。

## 6. 真实验收

- **无商业环境。** 在未安装 PyChemkin 的环境使用受控替身验证路径选择、多版本、参数、工作目录并发、旧文件拒绝、退出 0 但文本失败、缺列、超时、取消、崩溃、权限与脱敏。禁用 PyChemkin 导入后运行整条 CLI 路径。已有两后端的回归必须单独通过。
- **商业环境。** 每个拟支持的版本与模型先保留官方或 GUI 参考例，再用项目 `examples/respecth/synthetic-*.xml` 和一组可用的实际数据或经确认的同类基准。手工参考与自动输入逐字段比较。预处理、反应器、导出器、CKCSV、归一化结果和对比报告均须可追溯。没有对应实机证据时列为 HOLD。
- **误差判定。** 先核对科学模型、单位、机理和判据相同，再逐目标比较。建议沿用 `tests/test_chemkin_integration.py` 的跨后端初筛线，非火焰相对 2%，火焰相对 5%，浓度绝对 1e−6 mol/m³，其余绝对 1e−8 对应 SI 单位，按 `|差| ≤ max(绝对阈值, 相对阈值 × |参考|)`。这不是同一程序导出一致性的容差。相同版本、相同输入对照须按导出有效位数和可重复性预先锁定更严格界限。原生导出与程序解析同一数据应在末位舍入误差内一致。禁止事后调整阈值求通过。
- **敏感问题。** IDT、剖面用输出间隔减半复核，火焰做网格与域宽检查，JSR 比较稳态、压力与目标物种。资格测试的加严计算与日常运行分开记录，不改变现有单次求解策略。检查实际 CH₃NH₂ 机理中的缺失发光物种、映射和点火替代。任何关键目标不合格须给出偏差和复现实例。
- **离线。** 移除安装绑定后，三个后端的结果包都能开启，普通评分和重绘零子求解进程。同名机理跨后端能分列比较，缓存互不命中。许可不可用时正常显示已有结果，重算阻止并定位到环境。

## 7. 资料与适用范围

- [Ansys Chemkin Getting Started Guide 2025 R2，第 4 章](https://ansyshelp.ansys.com/public/Views/Secured/corp/v252/en/pdf/Ansys_Chemkin_Getting_Started_Guide.pdf#page=119) 说明 Windows 环境初始化。[同册 PSR 示例](https://ansyshelp.ansys.com/public/Views/Secured/corp/v252/en/pdf/Ansys_Chemkin_Getting_Started_Guide.pdf#page=125) 给出预处理、链接文件、模板与求解程序顺序。
- [Chemkin Visualization Manual 2025 R2，§3.2](https://ansyshelp.ansys.com/public/Views/Secured/corp/v252/en/pdf/Ansys_Chemkin_Visualization_Manual.pdf) 给出 GetSolution 参数及 CKCSV 格式。
- [PyChemkin 官方安装前提](https://chemkin.docs.pyansys.com/version/stable/getting-started.html) 与 [运行 Chemkin 程序示例](https://chemkin.docs.pyansys.com/version/stable/examples/advanced/run_chemkin_applications.html) 用于区分包依赖、底层程序和环境。现有项目 `backends/environment.py:16–41` 还限制 PyChemkin 为 0.2 系列。
- [已有 PyChemkin 后端规范](../PYCHEMKIN_BACKEND_SPEC.md)、[历史模拟验证](../../validation/chemkin-backend-validation.json) 与 [历史分析验证](../../validation/chemkin-analysis-validation.json) 属于旧路线。不能据此填报新 CLI 后端通过。
