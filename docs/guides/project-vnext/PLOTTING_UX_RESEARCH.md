# R-GUI-PLOT · 科研绘图交互与反应动力学出版图调研

核实日期：2026-12-27（Asia/Shanghai）。用途：供总架构师与业主审核，由 6.3 Astra 裁决桌面 GUI 规范与第二轮预览。软件行为依据公开说明书，未进行商业软件实机测试。文中「未核实」表示所引资料未证实该能力。期刊条款、论文实例与本项目设计候选分别标明。

## 1. 主流科研与燃烧动力学软件交互范式对标

| 软件 | 整组选择、同图追加与防误混 | 筛选 | 独占或多视图 | 图例 | 模板、导出与取舍 |
|---|---|---|---|---|---|
| OriginPro [S01–S05] | Plot Setup 在可用数据、列职责、目标图层间配置；Layer Contents 多选数据集直接加到当前层，可分组/重排；也可复制曲线到另一图层。X 列可随 Y 带入，缺 X 可回退默认坐标，科学可比性依赖操作者。 | 按工作表/数据集选取；未见按点火判据和条件族自动守门。 | 独立图窗口、图层与多图合并；独占子图快捷键未核实。 | Legend Update 可取工作表名等元数据并编辑；物理语义需有对应输入字段。 | Theme 给已有图应用样式；Template 创建新图，Cloneable 要求新数据结构匹配。支持精确尺寸、分辨率和矢量导出。最适合借用「可用系列／当前层」与「样式／图结构」两种分离。 |
| Ansys Chemkin-Pro Visualizer [S06] | Line Plot 从 Plot Set 选 X/Y；Include Variables from Other Plot Sets 仅列维度兼容、项目数相同的集合，随后可多选。维度/长度只是工具的结构门槛，不能证明 IDT 定义一致。 | 第三变量可按范围分组，适合参数扫描。 | Control Panel、图窗、Line/Contour/Export 页；手册节选未核实单图客户区独占。 | Plot Style 控制线、轴、标签；未证实按 XML 和 P/φ 自动生成无歧义图例。 | 保存绘图样式并复用，导出变量/文件。优点是候选约束紧贴数据入口；本设计须容纳采样网格不同但物理量相同的系列。 |
| Ansys Reaction Workbench [S07] | 经 Chemkin 或独立入口启动的机理工作流，覆盖机理处理、缩减等。 | 机理或工作流参数入口；条件族叠图与防误混未核实。 | 独立启动获证，子图放大未核实。 | 未核实。 | 许可和流程不同于 Visualizer；勿把后处理手册的能力归给 Workbench。 |
| ReSpecTh [S08] | RKD 数据集与结构化实验、条件、观测身份适合实体级分组；数据库能力本身不证明同图追加。 | 可利用格式中的实验/物理元数据；自动兼容候选未核实。 | 未核实。 | 未核实。 | XML 可交换并保留来源；项目另有分析工具，期刊绘图预设未核实。 |
| Optima++ [S08] | 工作流面向 RKD 数据及机理分析/优化；其文本转 RKD 工具检查物理条件的完整性和冲突。 | 输入校验可借鉴；未见图上芯片或候选筛选证据。 | 未核实。 | 未核实。 | XML 规范化可借鉴；版式模板与独占绘图未核实。 |
| PyTeCK 上游 [S09] | 按实验 YAML 批量评估 Cantera 的机理表现，氢激波管示例是批处理入口。 | 按输入配置；物理兼容叠图的 GUI 未核实。 | 未核实。 | 未核实。 | 输入和计算可复现；本仓库现有码另见 §3，勿用上游文档推断本地功能。 |
| Cantera [S10] | 官方激波管示例在脚本中比较真实气体与理想气体，按温度批量计算；模型差异可显式展示。 | 由脚本控制循环、取样和诊断。 | 示例由外部绘图库呈现。 | 条目由脚本定义。 | 可复用计算和绘图脚本；应用仍须持有图选择、兼容语义与出版预设。 |
| RMG [S11] | diffModels 对比两个机理中的物种/反应，区分共同与独有内容。 | 机理实体匹配适合借鉴；实验工况筛选未核实。 | HTML 对比报告；图窗口独占未核实。 | 机理/实体报告，实验图例未核实。 | 对齐机理实体优于按反应序号跨机理拼接；绘图样式预设未核实。 |
| CloudFlame [S12] | KAUST 说明可访问 IDT、火焰速度、PFR/搅拌反应器模拟模块与数据仓库。 | 模块输入获证；智能叠图、批选和防误混未核实。 | 公开页面把云端可视化描述为开发中。 | 未核实。 | 协作和计算组织可参考；没有经核实的现行期刊导出交互。 |
| Igor Pro [S13] | AppendToGraph 可一次追加多个 waves，默认左/下轴；分类轴有 X wave 一致性规则。 | 对象选择与脚本可批处理；未证实化学条件过滤。 | 独立 Graph 与 Page Layout；局部独占未核实。 | 默认图例随 trace 增删、重名更新；可编辑文字、符号及上下标。 | Graph Style Macro 把轴、线、标签样式复用到新图；特定语义由操作者管理。 |
| Veusz [S14] | 图、轴、XY、Key、Grid 作为组件，可同轴添加多个 XY，数据输入可链接。 | 数据过滤/表达式在数据层，化学相容性由用户定义。 | 多页面与网格，可审阅分面；局部独占快捷键未核实。 | Key 来自曲线键文本，可单独布置。 | 样式设置/脚本可复用，矢量与栅格导出。适合借鉴共轴、多面板和图例组件。 |
| MagicPlot [S15] | 多选曲线、管理同一坐标轴曲线；依赖列和轴的人工配置。 | 手册证实曲线选择和数据点读值；条件族智能过滤未核实。 | Figure 对象；独占或关联多视图未核实。 | 可从 Axes Components 找回/管理图例；物理语义须人工配置。 | 可导出矢量和栅格；样式跨图复用的细粒度边界未核实。 |
| ParaView [S16] | 结果接入同一 Chart，控制来源可见性和系列；筛选与绘图各自可配置，单位及化学判据仍由应用层解释。 | Pipeline filters、Chart Series 选择；可构造参数对照。 | 多视图可分割、移动、最大化与恢复，适合高密度审阅。 | 图表系列名与样式可调整；无需改变源数据。 | 状态和视图导出可复用；依靠数据管线学习成本较高。推荐借用单格最大化/还原。 |
| Tecplot 360 [S17] | XY line mapping 显式指定 zone 和 X/Y 变量，开启多个 mappings 即可叠图。 | 按 zones/mappings 布置；燃烧工况兼容守门未核实。 | Frames 可并排并联动部分设置；本次未验证单图独占。 | Line legend 取 mapping 的显示配置，值得借鉴名称与数据映射独立。 | STY 保存样式，LAY 保存布局及数据引用；多格式图像导出。对工况批次可借用 mapping 与样式分离。 |

由已查证交互可组合出四项诉求的落地边界。① 同层追加可参考 OriginPro 与 Chemkin，但科研版的单位/判据门槛需由本项目定义。② 面板独占有 ParaView 的文档实例。③ 家族批选可结合 Chemkin 第三变量分组与 Origin 多选，样式用独立预设复用。④ 出版交付应从固定尺寸、字体与可编辑性预检开始，刊别参数见 §2、§4。

## 2. 反应动力学期刊图型及排版

### 2.1 官方投稿要求与核实强度

| 期刊 | 从官方页面核得的要求 | 对预设的影响 |
|---|---|---|
| Combustion and Flame（Elsevier）[J01–J02] | 指南优先 TIFF 或 EPS；矢量段另列 EPS/PDF 并要求嵌字体或把文字存成图形；照片 300 dpi、黑白位图线稿 1000 dpi、线条与半色调组合 500 dpi。Elsevier 通用尺寸表单栏 90 mm、通栏 190 mm。 | 使用独立刊别预设；首选 EPS 或对应类型 TIFF，PDF 为可编辑工作母版并依提交条款选择。190 mm 是出版社通用表的目标宽度，项目 180 mm 通栏不能直接宣称为本刊硬值。 |
| Proceedings of the Combustion Institute（PROCI）[J03–J06] | Institute 页面列出第 43 卷投稿说明、模板和指南。ScienceDirect 指南及两份该卷 PDF 的本次正文访问失败。旧版 Institute PDF 可读，列 67 mm 单栏、最大 144 mm 双栏、正文 7 pt、上下标 ≥6 pt。 | 旧值只作历史证据。第 43 卷预设标待确认，实际提交须用所投卷模板验物理宽度及格式；禁止把 90/180 mm 写成 PROCI 最新规定。 |
| Energy & Fuels（ACS）[J07] | 主文图形按类型列黑白线稿 1200、灰阶 600、彩图 300 dpi。单栏宽最多 240 pt（3.33 in），双栏宽 300–504 pt（4.167–7 in）；最终文字 ≥4.5 pt，线宽 ≥0.5 pt。颜色指南强调读者可辨性。封面尺寸和格式单列。 | 出版预检按图形类别动态判定。ACS 单栏用 240 pt（约 84.67 mm）以内，双栏可选 177.8 mm；项目单栏 3.5 in 超出该刊上限。封面参数不继承给主文图。 |
| International Journal of Chemical Kinetics（IJCK，Wiley）[J08] | 期刊页面建议独立平面 TIFF/EPS，并明确 PDF/JPEG 等作图稿会退回；线稿 600–1200 dpi，灰阶/彩图 300 dpi。 | 对该刊公开预设直接给 EPS 或 TIFF；SVG/PDF 保留为编辑/审阅母版。 |

### 2.2 四类科学图及论文实例

| 图型 | 实例观察 | 建议落实为选项与数据约束 |
|---|---|---|
| 点火延时 IDT | Cantera 激波管算例展示不同热力学模型的倒温比较；Combustion and Flame 262:113364 的图 1 展示不同信号得出的 IDT 差异，并注明部分条件无点火、区域留空。IJCK 的 Hashemi 等为独立的高压点火分析例。 [S10, A01, A04] | x 轴采用 `1000/T`（约定单位及刻度），可选顶部 `T (K)`，以 `T=1000/x` 计算并联动范围，温度顺序随倒温反向。纵轴二选一：默认原始 `τ (µs)` 的 log10 刻度，或线性轴上的无量纲 `log₁₀(τ/1 µs)`；禁止重复取 log，变换优先作用于误差端点。多 P、φ、稀释条件和机理同图时按 §2.3 编码；仅有上限/最短观测窗口时在已知窗口上画右删失语义标记（y 方向下界用向上箭头），`τ>t_end` 单列。纯失败/缺数据在状态条或轴边编码并断线；不给任意延时。误差区间跨零时明确标注无法显示的下限。 |
| 层流火焰速度 LFS | PROCI Goswami 等图 5 给出 H₂–CO 条件的层流燃烧速度对照；Energy & Fuels 醇/空气图 15 用实验符号和模型曲线展示多条件。PROCI 误差方法论文页面正文未能展开，此处不把其误差呈现当作图例实证。 [A02, A03, A05] | `S_L (cm/s)`–`φ`，压力和初温为可叠加分组维度。注明未拉伸层流燃烧速度及测量/外推法，速度与传播面速度要区分。实测散点配真实误差棒并标 SD/CI/来源，模型线按同一条件族编排。跨压跨初温过多时按压力分面、同色谱比较初温。 |
| 物种 JSR、PFR、Shock Tube | Energy & Fuels 醇氧化图 4 在固定 φ、p、停留时间下比较多物种/燃料曲线，散点与预测同面板。 [A03] | 同一物理横轴才共享：JSR 常见 T 或停留时间，PFR 可用长度或停留时间，激波管常用触发事件后的时间。节约空间可用 2×3/3×3 网格，底行显示 x 轴，按物种量级独立 y，统一列宽、轴基线与全图图例；PFR 距离与激波管时间不隐式换算。明确 X/Y、摩尔分数 ppm 与绝对浓度；未知换算条件禁合并，物种歧义保留规范名。 |
| 敏感性与 ROP | IJCK Hashemi 等图 16 使用 IDT 对速率系数的水平敏感性条；Energy & Fuels 醇氧化图 5/8 为 ROP 反应通路例，佐证局地状态和阈值必标。两类都不能据单篇推广为期刊强制形式。 [A03–A04] | 灵敏度水平发散条/龙卷风图在零线两侧显示，标题或轴标 `∂ln(y)/∂ln(k)` 或有单位导数，注明符号、目标、基线、位置/时刻及方法；温度代理另成图。ROP 标物种、净/生成/消耗/贡献百分比、归一分母、局地/域积分和单位；负侧示消耗时在轴或图例声明。用位置＋配色/纹理区分正负，缺值用独立符号。可逆反应显示 ⇌、单向 →；化学式用正体元素与下标（CH₃NH₂）、电荷用上标、激发态 OH* 单列；保留第三体/压力相关注记、机理身份与反应原编号。 |

### 2.3 多维图例与成图尺寸

- 示例映射。实验固定为 marker 与误差棒，形状按来源（○、□、△），空/实心可按两个压力级，压力多于两级改用形状组合、直接标签或分面；模型用线，机理以颜色＋线型冗余编码。固定判据与公共条件进副标题或图注；凡变化的 P、φ、稀释组成及比例定义、XML 来源、机理/角色均进入分组图例、图注键或面板标签。条件太多时一项一通道，其他条件通过分面/文字补足。失败 ×、加密 ◇ 另列，并固定每种符号一义。
- 去冗余示例。条件键 C1 = 1.0 MPa / φ 1.0 / Ar:O₂ 24 mol/mol / 文献 A·g1，C2 = 2.0 MPa / φ 0.5 / Ar:O₂ 24 mol/mol / 文献 B·g2。实验示出 C1/C2 的 marker，模型条目为 M1·C1、M1·C2、M2·C1 等；刊图中使用共享条件键和模型样式键，并保留实际出现的组合。跨面板沿用 ID 至样式映射。使用 Okabe–Ito 等色盲友好色板，打印灰阶与色觉模拟下仍能辨识线型或符号。 [S18, J07]
- 项目通用版式候选。单栏 85–90 mm（3.5 in 为 88.9 mm），双栏 175–180 mm（7.0 in 为 177.8 mm）。线稿默认矢量 PDF/SVG/EPS；栅格预览及通用 PNG/TIFF 可选 300/600 dpi，投稿按 J01–J08 上调或改格式。88.9 mm 在 300/600 dpi 分别 1050/2100 px，177.8 mm 为 2100/4200 px；以最终版心算像素，勿在缩放后用原文件 DPI 冒充。四边框、内向主次刻度、右侧/顶部默认无重复数字，倒温副轴除外。印刷字体默认同一族，正文/轴名 9 pt、刻度和图例 8 pt、最小主文字 7–8 pt；轴框 0.6–0.8 pt，主/次刻度 0.6/0.45 pt，曲线 0.9–1.3 pt，标记 3.5–5 pt、边缘 0.6–0.85 pt，误差棒 0.7 pt。以上样式为项目建议。期刊官方条款按 §2.1 优先。

## 3. 当前规范、首轮预览及源码的差距

行号以本卡只读核对的本地快照为准。交互动作数按静态源码逐项计数，未运行 HTML 或真实结果。

| 业主问题 | 规范与预览的事实 | 现有 Python 能力 | 摩擦及可验收差距 |
|---|---|---|---|
| 1. 智能筛选、同图叠加及可读图例 | SPEC L48–50 定义 C 图表页、结果差集和可比身份；L544 按模型/判据分榜；L548–552 定义切片及角色符号。HTML L81–89 固定 C/G03、单一 P/φ 和四项静态图例；L100–112 只从两列样例数组出图。 | reporting.py L343–434 为 ignition/flame 建物理 set，保留原行、组成轨迹、点火定义；L437–482 智能模式核查整个已选集合，最多一个变化变量、拒不同点火定义、限制未知条件；free 仅守 kind/scan。L716–747 已有合成同轴渲染，按条件着色、机理线型循环。L260–269、L288–303 以显示字符串去重图例，条件后缀有门控；同标签的不同来源或仪器可被折叠。 | 首轮从图内把第二组加到当前图的操作不可达。Python 保留的数据比显示图例多；应封住 free 入口的语义漏洞、按身份去重并让所有差异在导出图中可解码。 |
| 2. 绘图框客户区独占 | SPEC L550 有轴域缩放及复位；HTML L53–54 的外壳与主区布局、L82 和 L113–115 的 `switchView` 只切换工作区显示与按钮状态，外层树、队列和其余壳层仍在。 | Python 离线成图无窗口状态。 | 首轮可用一次按钮切到「数值预览」，单图独占的动作不可达。验收以客户区占满、可恢复原图域/焦点/滚动及操作条可用为准。 |
| 3. 整组选取与样式复用 | SPEC §5 L492–509 已有 XML→dataGroup→physical→row、三态传播、一笔批量更新和隐藏计数；L517–519 有 Space、Shift 和筛选 Ctrl+A。它们用于模拟范围/表选择；C 图候选叠组无对应契约。HTML L82 筛选为提示文本，L89 `sel` 固定、L90–99 虚拟行只读取数组，复选框未接真实选择。 | 已有 macro 候选及样式 config，例如 L246、L261、L293–303、L724–747。 | 规范中的模拟范围组节点一次勾选；图表候选在现预览为零可执行入口。逐行勾选的对照场景按 N 行计 N 次，作为第二轮预览的假设基线。建议组级添加 1 次，批量可见集为 1 次勾选或 1 次提交，切换样式 1 次，实际点击回归留给第二轮预览。 |
| 4. 直接期刊导出 | SPEC L551 禁止抽稀结果用于导出，L553–554 分清图点 CSV、分析 CSV 与工作副本；首轮 L85 和 L100–112 是 SVG 数值预览，只有左、底轴，纵轴实际线性，图例的 ±σ 来源是固定演示算法，失败叉位移随实验值变化。 | reporting.py L221–238 已支持倒温坐标标签及 log 纵轴，L244–260 自动显示 µs、cm/s、ppm 等并换算误差；L260 对未知误差以 0 占位，L279–295 失败用 NaN 断线，评分/加密预测叠入同曲线。L694、L724 英寸尺寸随网格扩张；L812–826 仅 PNG/PDF/SVG、固定 300 dpi、2500 万像素检查、紧边界裁切。analysis_comparison.py L68–127 已有总子图 ≤8、每子图工况 ≤8 的上限、正负水平条、零线、缺失叉、四边/内刻度；每子图图例 6 pt，L130–145 仅 PNG 300 dpi 加 CSV/JSON。 | 数据真值、失败语义、刻度与出版尺寸都需要独立验收。SPEC 的 reporting 行号短于当前实际定义；当前保存区为 L812–826，应按新的锚点更新设计依据。现有工具没有可核的固定印刷版心、期刊预设验证、TIFF/EPS 及跨面板统一图例。 |

补充交接。 `reporting.py:769–786` 依据旧 `figure_sources.json` 清理过期产物，图的点 CSV（L798–809）只含有限显示坐标，无法回溯不确定度、缺值、实际判据与角色。 `analysis_comparison.py:59–63,79–87,108–124` 已按机理标识、物种、量基准、聚合和 ROP 单位分面，同机理编号方程冲突会报错；代理指标、分析方法、时间基准和份额归一化仍需在候选层显式核对。 `export_results` 的 comparison.csv 与分析 comparison.csv 应在独立目录。HTML 中图和表还使用相互取倒数的方式生成坐标（L96 对 .65… 项再取倒数，L105 直接画 .65…）；表头 T 与图中倒温应统一来源、数量级和行引用再验。

## 4. 供 6.3 Astra 裁决的候选设计输入

### P0 · 科学语义、添加动作、单图独占与可验收导出

- **轴契约与数据身份**。锚点为选中的图和一个物理条件族。硬门先核对图型、物理量及定义、物种/参考基准、X/Y 单位及可逆换算、扫描变量及事件原点、全图变换、角色规则。量纲可比后统一到规范单位再应用图变换；观测网格、误差有无与采样点数可不同。保留 `C.result_id/generation`、XML 摘要、原 dataGroup/行/series、仪器、模型实例和判据的稳定引用；同名文件或相同坐标不构成同一来源。观察/预测/加密/失败为受控角色，预览只改图的选择，B 模拟范围、A 批次和评分分母继续绑定各自对象。
- **三态兼容与完整队列校验**。可直接加＝轴及判据一致，默认 Smart 仅一个有意义的变化条件（同一物理族的 P、φ、稀释量等）；多维但物理量相同＝显示差异摘要，可选“确认加入”或“拆为分面”，同一批需检验整个并集，再一次提交。不可加＝OH* 峰值与 dT/dt 峰值、未拉伸速度与火焰面传播速度、X/Y/绝对浓度无可靠换算、JSR 稳态与不同事件零时的瞬态混同、温度代理与 IDT 灵敏度、局地与积分 ROP。不同热力学/反应器/输运模型默认不得静默混排，只有明确「模型对照」语境、语义一致且图例列明每一模型时才允许，判据改变仍仅分面。未知元数据原因可见、图内追加禁用，仍可单独审阅原资料。重复同曲线按身份幂等，重复点和独立仪器须保留。批选失败不静默截取子集，应列无法加入的组与原因。
- **两种交互流**。A（默认候选）在 C 的“图表”选主组后，邻近工具条显示“兼容 n / 待确认 m / 不兼容 k”，可点 P/φ/稀释/来源芯片以及每组的「＋ 加入当前图」。B（大批审阅）打开「可加入／当前图」双栏，支持整组勾选、仅选可见、逐条解释；提交前显示增量组/曲线数和隐藏数。采用 §5 三态与隐藏计数习惯，图选独立于模拟选；候选刷新后丢弃旧代响应，空结果给具体排除原因。验收：锚组已选时单兼容组一次添加，条件族一键整组选择，撤销恢复上一版本且样式不重排。
- **图例**。区分身份折叠与显示精简。每个实际可见系列可还原 `{P, φ, dilution_definition, dilution_value, source_reference, mechanism_revision, model, role, criterion}`；公共字段只在图注出现一次。用户可改显示名、调位置，语义键与映射随图记录，重名提示并自动加来源短号。截断名提供可展开全名，导出版检查裁切、对比度与颜色/线型冲突。超过色板/形状容量时优先按条件分面，不循环颜色造成碰撞。
- **全客户区 Maximize Plot**。图框标题右侧常驻「最大化绘图」按钮，可试 F11 仅在图区域/图表页有效，避免占用系统原生全屏时则走按钮或另设快捷键。展开占满客户区，任务继续运行；顶部只留图标题、紧凑智能候选/条件芯片、图例开关、范围复位、出版预设与退出。Esc 先关闭打开的菜单/对话框，再退出绘图独占；还原布局、焦点、滚动、选择、图例开关和缩放窗。叠加后仍维持当前图的范围，另提供显式适合全部。键盘及读屏验收覆盖只读 C、窄窗及正在编辑状态。
- **统一可重放的出版导出**。Python 在 C 的合法工作副本用冻结 Plot Definition 和完整系列作图，不走 SVG 演示图或抽稀缓存。先出固定版心的 PDF/SVG 和适合项目的 PNG，能选出版期刊时应同步具备该刊需要的 TIFF/EPS 格式并验文件；缺支持则标预设未就绪。采用单独输出目录，避免旧图清理或同名 comparison.csv 覆盖。导出检查文字/刻度/图例是否裁切、实际页宽与 DPI、字体子集/可编辑性、单位与判据、缺口、误差、删失以及图点完整性。导出清单绑定 C 代次和样式版本，提供图点、状态、误差和来源旁表。
- **一组预览验收场景**。构造 IDT 主组与两个同判据候选，分别只变 P 或 φ；同一批形成两变化维度时需显式确认或分面。同名不同 XML、同源重复添加、OH* 对 dT/dt、缺不确定度、未点火/数值失败、预览抽稀与全点导出的结果应可辨。第二张 LFS/JSR 示例验证模板复用和全图图例；条形示例核灵敏度定义和缺值叉号。以脑图式操作说明、实际客户区放大及回缩、最终尺寸预检作为三组独立验收证据。

### P1 · 可维护的样式和多面板

- 把样式预设与图结构模板分开。StylePreset 复用字体、尺寸、刻度和配色；PlotTemplate 复用轴契约、分面、图例策略和超限行为。保存为图的呈现设置，不写入仿真条件。应用结构模板先显示匹配条件、缺列及将被替换的映射，模板版本随孔位与导出清单保存。共享轴仅在量、单位、变换一致时启用，可独立选择同步缩放。
- 期刊预设候选字段仅为设计输入。 `preset_id, preset_version, journal, source_url, checked_on, verification_state, art_class, width_mm, height_mm, format, raster_dpi, font_family, axis_label_pt, ticks_pt, legend_pt, min_print_pt, line_pt, marker_pt, marker_edge_pt, tick_direction, tick_sides, minor_ticks, secondary_x_axis, legend_mode, color_palette, missing_policy, layout, margins_mm, vector_text_mode, page_bbox, max_pixels`。保留当前 figsize/units 等输入的语义；出版预设内部明确单位和优先级。
- 落地校验。精确宽高以毫米转英寸，并固定画布/页框，避免 `bbox_inches="tight"` 缩放最终版心。矢量母版保留文字内容并验证字体可嵌入与编辑，另可按期刊要求输出轮廓化副本。PDF 看 MediaBox，SVG 看 width/height/viewBox，EPS 看 BoundingBox 与字体，TIFF/PNG 看标签、像素与实际印刷尺寸。按真实分辨率检查像素上限；超预算可换矢量、分面拆页或让用户显式另选预设，不静默降低投稿 DPI。 [S19]

### P2 · 多窗协作与扩展

- 评估可 Detach 到第二显示器的只读图窗，明确同一视图 ID 共享选图/图例还是独立视域，保留 DPI、键盘焦点和断开重连恢复；先用 P0 单图独占验证高密度流程。
- 可探索相同单位轴的两图同步缩放、模板批量重绘、跨机理反应对齐的专用视图。异机理反应对齐须纳入计量方向、第三体、压力依赖、重复通道和机理修订，默认仍按机理分面。

## 5. 参考来源与出处

下列关键内容为短摘意译。日期为本次通过网页、官方文档公开索引、机构存档或 Context7 核对的日期。论文只作图型证据。

| 编号 | 名称与直接 URL | 关键内容与证据范围 | 核实日期 |
|---|---|---|---|
| S01 | [OriginLab Plot Setup Quick Start](https://docs.originlab.com/origin-help/plot-setup/) | 数据来源、列职责、目标层、Add。 | 2026-12-27 |
| S02 | [OriginLab Layer Contents](https://docs.originlab.com/origin-help/layern-dialog/) | 可用/已绘集合、增删分组与绘制顺序，关联 X 或默认 X。 | 2026-12-27 |
| S03 | [OriginLab Adding a Data Plot](https://docs.originlab.com/tutorials/adding-plot/) | 复制曲线、同层追加、Legend Update 中选择数据来源标签。 | 2026-12-27 |
| S04 | [OriginLab Custom Templates](https://docs.originlab.com/tutorials/plot-user-template/) · [Graph Formats and Themes](https://docs.originlab.com/origin-help/graph-format-theme/) | Cloneable 依赖同构数据；Theme 应用到现有图/对象。 | 2026-12-27 |
| S05 | [OriginLab Publishing and Export](https://docs.originlab.com/user-guide/publishing-and-export/) · [精确尺寸与分辨率](https://docs.originlab.com/quick-help/set-expgraph-size-resolution/) · [可编辑文字](https://docs.originlab.com/quick-help/exp-editable-text-eps/) | 图纸输出和文字保留分别配置。 | 2026-12-27 |
| S06 | [Ansys Chemkin Visualization Manual v252 §2.1.2](https://ansyshelp.ansys.com/public/Views/Secured/corp/v252/en/chemkin_viz/pgfId-1207820.html) · [Getting Started §2.2.10](https://ansyshelp.ansys.com/public/Views/Secured/corp/v252/en/chemkin_gs/i0514576651458425.html) | 多 Plot Set 的结构门槛、Grouping Variable、Plot Style 保存、独立后处理入口。 | 2026-12-27 |
| S07 | [Ansys Reaction Workbench User Guide](https://ansyshelp.ansys.com/public/Views/Secured/corp/v271/en/reaction_util/rdrwb_chuserguide.html) | 工作台启动、机理/模型工具及许可，未证实智能出版制图。 | 2026-12-27 |
| S08 | [ELTE ReSpecTh](https://respecth.elte.hu/) · [ReSpecTh 作者团队的数据库论文](https://pmc.ncbi.nlm.nih.gov/articles/PMC12174324/) | RKD 结构化数据、相关代码及 Optima++ 转码与输入完整性校验。 | 2026-12-27 |
| S09 | [PyTeCK 文档](https://pr-omethe-us.github.io/PyTeCK/) · [氢激波管例](https://pr-omethe-us.github.io/PyTeCK/example.html) | 基于 YAML 的机理评估和算例流程。 | 2026-12-27 |
| S10 | [Cantera v3.2 激波管实例](https://www.cantera.org/stable/examples/python/reactors/non_ideal_shock_tube.html) · [Cantera Python 指南源码](https://github.com/Cantera/cantera/blob/main/doc/sphinx/userguide/python-tutorial.md) | 真实气体/理想气体 IDT 比较，官方算例索引含火焰速度灵敏度；另经 Context7 核对。 | 2026-12-27 |
| S11 | [RMG Model Comparison](https://reactionmechanismgenerator.github.io/RMG-Py/users/rmg/modules/diffModels.html) | 比较机理的共同/独有物种与反应。 | 2026-12-27 |
| S12 | [KAUST CloudFlame Overview](https://cpc.kaust.edu.sa/research/detail/combustion-cyberinfrastructure) | 可用化学动力学计算模块，web 可视化在该说明中仍为开发内容。 | 2026-12-27 |
| S13 | [Igor Graphs](https://docs.wavemetrics.com/igorpro/graphing/graphs) · [AppendToGraph](https://docs.wavemetrics.com/igorpro/commands/appendtograph) · [Legend](https://docs.wavemetrics.com/igorpro/commands/legend) | 追加 waves、复用样式宏、图例自动维护与转义格式。 | 2026-12-27 |
| S14 | [Veusz Features](https://veusz.github.io/features/) · [Reading data](https://veusz.github.io/docs/manual/datasets.html) · [Veusz Manual](https://veusz.github.io/docs/manual.pdf) | 可组合图对象、数据筛选、可脚本化及多格式导出。 | 2026-12-27 |
| S15 | [MagicPlot Curves](https://magicplot.com/wiki/curves) · [Axes Components](https://magicplot.com/wiki/axes_components) · [Legend](https://magicplot.com/wiki/legend) · [Image Export](https://magicplot.com/wiki/image_export) | 曲线选择、轴内对象管理、恢复图例、图像导出。 | 2026-12-27 |
| S16 | [ParaView Displaying Data](https://docs.paraview.org/en/v6.0.0/UsersGuide/displayingData.html) | 多视图布局、比较视图、图表系列和 MaximizeCell。 | 2026-12-27 |
| S17 | [Tecplot XY and Polar Line Plots](https://tecplot.azureedge.net/products/360/current/help/users_manual/polar.html) · [Frame Linking](https://kb.tecplot.com/2009/09/24/linking-with-frames-apply-settings-to-all-frames/) · [STY/LAY/LPK](https://tecplot.com/2016/06/28/saving-your-plot-stylesheets-and-layouts/) · [Export](https://tecplot.com/2021/09/15/exporting-tecplot-images-and-animations/) | Line Mapping、帧联动、样式/布局复用、输出。 | 2026-12-27 |
| S18 | [Okabe–Ito Color Universal Design](https://jfly.uni-koeln.de/color/) | 由颜色、图形和线型共同传递信息，配色可经灰阶/色觉模拟验证。 | 2026-12-27 |
| S19 | [Matplotlib Figure.savefig 源码](https://github.com/matplotlib/matplotlib/blob/main/lib/matplotlib/figure.py) · [Figure 尺寸与裁切说明源码](https://github.com/matplotlib/matplotlib/blob/main/galleries/users_explain/figure/figure_intro.rst) | Context7 核对：`tight` 可改变保存边界，矢量图中的栅格元素仍受 dpi 影响。 | 2026-12-27 |
| J01 | [Combustion and Flame Guide for Authors](https://www.sciencedirect.com/journal/combustion-and-flame/publish/guide-for-authors) | Artwork 和 Figure captions 段，核实推荐格式与 300/500/1000 dpi。 | 2026-12-27 |
| J02 | [Elsevier Artwork sizing](https://www.elsevier.com/en-gb/about/policies-and-standards/author/artwork-and-media-instructions/artwork-sizing) | 单栏 90 mm / 通栏 190 mm，类别对应最低 DPI。 | 2026-12-27 |
| J03 | [The Combustion Institute · PROCI](https://www.combustioninstitute.org/the_proceedings_of_the_combust.php) | 官方入口与第 43 卷投稿模板/说明链接可读。 | 2026-12-27 |
| J04 | [ScienceDirect · PROCI Guide for Authors](https://www.sciencedirect.com/journal/proceedings-of-the-combustion-institute/publish/guide-for-authors) | 搜索索引存在，直接打开失败，正文要求未确认。 | 2026-12-27 |
| J05 | [PROCI Vol. 43 Manuscript Preparation](https://www.combustioninstitute.org/docs/2._Manuscript_Prep_Instructions_to_Authors_PROCI_Vol43.pdf) · [Vol. 43 Guide](https://www.combustioninstitute.org/docs/7._PROCI_Guide_to_Authors_Update-2027_FINAL.pdf) | 均为 J03 所列官方链接，本次未能读取正文。 | 2026-12-27 |
| J06 | [Institute 历史版 Manuscript Preparation，p. 4](https://host10.viethwebhosting.com/~cmbi/docs/AuthorInstructions_ManuscriptPrep.pdf#page=4) | 2017 版旧口径，67/144 mm 与 7/6 pt，禁止代替现投卷要求。 | 2026-12-27 |
| J07 | [ACS Energy & Fuels Author Guidelines](https://researcher-resources.acs.org/publish/author_guidelines?coden=enfuem) | Preparing Graphics 的分辨率、Size、Color，以及与另列封面要求的区别。 | 2026-12-27 |
| J08 | [Wiley IJCK Submission Guidelines](https://onlinelibrary.wiley.com/page/journal/10974601/homepage/kin_author_guidelines.html) | Digital Art 段，TIFF/EPS 与线稿/彩图不同分辨率。 | 2026-12-27 |
| A01 | [Dependence of ignition delay time on its definition](https://www.sciencedirect.com/science/article/pii/S0010218024000749) | 图 1/3，判据、P/φ/稀释与未点火。 | 2026-12-27 |
| A02 | [Goswami et al., PROCI 35, 655–662](https://pure.tue.nl/ws/files/4043526/23253777616985.pdf#page=6) | 图 5 的实验符号与不同模型曲线；例中固定 φ 和 T，图中比较压力。 | 2026-12-27 |
| A03 | [Combustion of n-C3–C6 Linear Alcohols, Part II](https://re.public.polimi.it/bitstream/11311/1168550/6/acs.energyfuels.0c02252_Part2.pdf#page=6) | 图 4 JSR 多物种、图 5/8 ROP、图 15 LFS；ACS 论文机构存档。 | 2026-12-27 |
| A04 | [Hashemi et al., IJCK, DOI 10.1002/kin.21678](https://backend.orbit.dtu.dk/ws/portalfiles/portal/336752113/Int_J_of_Chemical_Kinetics_-_2023_-_Hashemi.pdf#page=17) | 图 16 为 20 atm 当量 n-丁烷/空气的 IDT 反应敏感性。 | 2026-12-27 |
| A05 | [Proper interpretation and overall accuracy of laminar flame speed measurements](https://www.sciencedirect.com/science/article/pii/S1540748920304545) | PROCI 论文索引可定位；正文访问失败，未据此声称具体图的误差棒样式。 | 2026-12-27 |

本地只读依据：`docs/guides/project-vnext/DESKTOP_GUI_IPC_SPEC.md`、`gui_preview/workbench_preview.html`、`src/pyteck/respecth/reporting.py`、`src/pyteck/respecth/analysis_comparison.py`。行号见 §3。首轮 HTML 是静态交互原型，本文依据源码核对原型可达操作。
