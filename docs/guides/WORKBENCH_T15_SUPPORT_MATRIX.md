# ReSpecTh T15 支持矩阵

本表以 `main@b04eace86e10087bb251bc5170e524d603d0d89a` 的科学与业务路径为准。T15 实测证据与发布时间点以工单验证回执为准。

| 功能 | 当前范围 |
| --- | --- |
| Windows 安装 | x64，当前用户 NSIS，受管 CPython 3.13.3，Evergreen 已有时复用，缺失时可调用微软签名的离线包 |
| Windows 11 外观 | 支持系统明暗与高对比判断。Mica 由原生条件和 DWM 决定。正式呈现分布各层独立验收 |
| Cantera | 开源默认后端。使用随包运行库和数据。适用模型、物理配置和输入限制由计划检查及后端矩阵决定 |
| PyChemkin | 后端 `chemkin`。包、安装、版本及许可分开显示。正常离线读取兼容既有已保存来源 |
| 本地 CLI | 后端 `chemkin_cli`。环境检查和有限输入预览可用。全部生产格关闭。首版 CLI ROP、敏感性关闭 |
| 数据和路径 | 本地工作区支持中文及空格。源和归档可用长路径。计算 scratch 按 ASCII/长度/卷/权限单独准入 |
| 原结果回读 | 旧版按格式只读。离线结果可评分、重绘与比较。正常重绘新增探测、求解和源改写应为 0 |
| 期刊输出 | 软件导出有独立预设。字体与 TIFF 实物印刷资格由独立签核确认 |

## T14 逐格状态

以下为 Windows v252 的六个原生/气相模型。环境可发现、输入预览可渲染及替身协议通过均为独立工程状态。

| T14 | 模型 | 适配与最远已知状态 | qualified | production_enabled | 资格 |
| --- | --- | --- | --- | --- | --- |
| T14-1 | ignition | 有封闭批次模板。R1 手工预处理后的清理遇 WinError 32，现场隔离，退出和 Job 原字段未持久化。R2 首案完成环境初始化，预处理退出 0，报告通过 10 物种与 29 反应复核。Job 退役发现 3 个非归属成员并强制回收，触发 process_leak。反应器、导出器未启动，许可归还未验证 | false | false | HOLD |
| T14-2 | profile | 有封闭批次模板，已有替身工程证据，真实逐目标资格待跑 | false | false | HOLD |
| T14-3 | pfr | 原生预览未适配。目标为等温定压流体微团 | false | false | HOLD |
| T14-4 | jsr | 原生预览未适配。目标为独立初始化等温定压 PSR | false | false | HOLD |
| T14-5 | flame | 原生预览未适配。待原生输运和火焰对照 | false | false | HOLD |
| T14-6 | burner_profile | 原生预览未适配。待给定温度剖面及输运对照 | false | false | HOLD |

R2 已入基线的离线收紧包含重复版本键、原生编号报告、新鲜度与完成行、独立短 `runtime_tmp`、初始化前后环境及许可路由核对、许可诊断优先、Job 退役检查、阶段回执、验哈后清理和次级诊断保留。R1/R2 原始现场隔离。T15 不执行商业求解、许可初始化或 PyChemkin 运行库导入。

## 外部与正式测量门槛

| 条目 | 状态 |
| --- | --- |
| 桶 B1，Win11 150% 与 Win10 22H2 的 100%/150%，51 格 | HOLD / external_env_required |
| 桶 B2，物理重启或独立干净镜像的 20 次冷启和干净环境首装，2 格 | HOLD / external_env_required |
| 桶 B3，实体多屏混缩 DPI | HOLD / external_env_required |
| 桶 B4，无开发环境无商业软件的断网 VM，以及 WebView2 缺失补齐 | HOLD / external_env_required |
| 桶 B5，3 名操作者交叉对照 | HOLD / external_env_required |
| 桶 B6，期刊物理字体、物理栏宽与 TIFF 实物签核 | HOLD / external_env_required |
| 管理员 ETW 合成帧 P50/P95、全套发布压测 | HOLD / external_env_required |

开发机的真机窗口、已安装 Evergreen、双 HDF5 和安装耗时属于各自本地证据。S0-A2 接受 T08.5 并解锁生产桌面开发，剩余项目继续接受独立验收。
