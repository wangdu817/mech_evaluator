# ReSpecTh 桌面端与 Rust 重构｜Round 2 架构决议

2026-12-24 · Astra · 定稿待业主签发 · 实施与验收均未开始

[分阶段任务单](TASKS.md) · [产品规格](SPEC.md) · [复现记录](REVIEW.md) · [第三后端细则](CHEMKIN_CLI.md) · [Astra 初评](DESKTOP_ARCHITECTURE_REVIEW.md) · [Neon 互评](NEON_ARCHITECTURE_REVIEW.md)

## 1. 执行裁决与最终路线（Executive Decision）

**采用方案 B 的分期路线，生产桌面化须过 T08.5。** Windows 首选 Tauri 2 / Rust 宿主、React + TypeScript 工作台、WebView2。Python 先统一计划、事务、事件与科学计算。长期按实测瓶颈逐块迁往 Rust，优先评估只读索引。每次迁移都须有输入回放、输出等价、性能收益和可逆切换，禁止双写。保留 Cantera、PyChemkin 与独立 `chemkin_cli` 路线，不借 UI 改造重写物理模型或改变缓存判据。

本决议签发后仅替换 [SPEC §1](SPEC.md) 的界面载体与旧实施顺序，项目树等产品行为、§2–6 数据与科学约束、[CHEMKIN_CLI §1–6](CHEMKIN_CLI.md) 继续有效。后者提及的 `ui_backend.py` 在新 UI 上由 T12b 承接。保留 Streamlit 过渡版与旧格式读取。安全修复和协议接线之外不做第二套工作台。签发前禁止凭评审稿开工。

| 里程碑 | 交付与退出条件 |
|---|---|
| 阶段 0–1 | 签发后 T00、T01、T02 独立起步。T01 + T02 验收后 T03 由一人整合。R01–R04 反例、真实派发与附件重开过关才进 T04。T00 两项科学回归单独结案，最迟在 T08.5 前通过 |
| 阶段 2 | T04 冻结选择和计划，T05a → T05b → T05c 依次交付唯一写入、受控执行、全入口接线，T06 对齐缓存与科学判据。未完成切换前隔离旧版写入，禁止混用工作区 |
| 阶段 3 | T07 → T08 固化项目 v3、短路径和独立结果。T00、T08 及前置链通过，§4.4 一页规范和 §5 预算已签，才开 T08.5。Astra 按原始证据判 PASS 后才开 T09 |
| 阶段 4–5 | T10 在 T04、T05 后独立推进。T12a 在 T06、T07 后可开，T13 等 T12a、T05、T08，T14 逐格验证。以上均不等桌面 Gate。T11 等 Gate、T09、T10，T12b 等 Gate、T09、T12a |
| 阶段 6 | T15 桌面交付等 T00–T13 全卡含 Gate 与拆分项通过、T14 逐格状态齐全。实包复跑、升级回退、支持矩阵一致后才可提请发布。未验收单元禁用，无自动发布 |

**派发纪律**　Astra 负责范围、基线、依赖、逐卡验收和退回。产品编码、测试编写与执行、调试、返工均显式派给 `gpt-6.2-sol`，每卡 `fork_turns="none"`。共享文件单写者，模型不可用则待派。每次交接采用 [TASKS 通用指令与验收表](TASKS.md)，不以截图、退出码或总数替代证据。

## 2. 对 Neon 源码证据与隐藏盲区的独立核查（Audit of Neon's Claims & Missed Pitfalls）

**证据范围**　磁盘 HEAD `381f28a311f31e85015c126ec4192a02f775e634`，含未提交、未跟踪文件。下列行号按这棵工作树，短文件名均链接到 `src/pyteck/respecth/` 下的实际位置。静态审阅未运行 pytest、构建、基准或求解器。[REVIEW §四](REVIEW.md) 的 575 通过、2 失败、25 跳过、8 排除是历史基线。169 = 135 + 34 解释该批次成本，不能反推点击意图。双机理越界与别名复现止于计划层。

### 2.1 五条并发断言

1. **Confirmed · CANCEL 没有尝试身份。** [run_ownership.py:10–25](../../../src/pyteck/respecth/run_ownership.py#L10-L25) 对不可解析锁保守返回 `active=True, unknown=True`。[run_ownership.py:40–44](../../../src/pyteck/respecth/run_ownership.py#L40-L44) 只检查 active，[cli.py:100–104](../../../src/pyteck/respecth/cli.py#L100-L104) 只看路径下锁文件存在，甚至没有 `_safe_output` 的目录边界。[app.py:796–800](../../../src/pyteck/respecth/app.py#L796-L800) 还设置线程 Event。[runner.py:313–322](../../../src/pyteck/respecth/runner.py#L313-L322) 启动中删除旧哨兵，[runner.py:425–427](../../../src/pyteck/respecth/runner.py#L425-L427) 轮询，[runner.py:472–480](../../../src/pyteck/respecth/runner.py#L472-L480) 在 30 秒后强制停止活动项。故早到的取消可能被删，晚到的可能命中新批次。[run_ownership.py:47–77](../../../src/pyteck/respecth/run_ownership.py#L47-L77) 与 [runner.py:406–410](../../../src/pyteck/respecth/runner.py#L406-L410) 对 skip 既校验活动 case 又按创建时间消费并删除请求，但无尝试代次和可靠回执。不能把时间戳当命令授权。

2. **Confirmed · run.lock 存在 PID 复用与检查后删除竞态。** “仅凭 PID”只准确描述部分分支。[runner.py:169–207](../../../src/pyteck/respecth/runner.py#L169-L207) 同进程查活线程，Windows 查 `OpenProcess` 并把拒绝访问当存活，其他系统用信号 0，[run_ownership.py:15–25](../../../src/pyteck/respecth/run_ownership.py#L15-L25) 跨进程用 `pid_exists`。均无进程出生时间。两竞争者读到同一旧锁，甲删旧并独占创建，乙仍可删甲再建。描述符写完即关，甲的 `finally` 还会按路径删乙锁。创建后写入前崩溃可留下无法解析的阻塞文件。更深的写入口在 [runner.py:538–563](../../../src/pyteck/respecth/runner.py#L538-L563)，读取 running 可删锁并调用 [recovery.py:54–93](../../../src/pyteck/respecth/recovery.py#L54-L93)，后者复查存在性但不持锁，备份、写 manifest 和 progress，还把未提交项记 cancelled。将恢复从只读入口彻底拆出。

3. **Confirmed · 项目重名和读删竞态。** [project_repository.py:302–327](../../../src/pyteck/respecth/project_repository.py#L302-L327) 已用 PID + 进程创建时间与独占建文件，仍有先判死后 unlink 的窗口。[project_repository.py:359–368](../../../src/pyteck/respecth/project_repository.py#L359-L368) 新建按名称、更新按路径分锁，[project_repository.py:429–432](../../../src/pyteck/respecth/project_repository.py#L429-L432) 期望修订可缺省。[project_repository.py:646–657](../../../src/pyteck/respecth/project_repository.py#L646-L657) 重名检查在加锁前，改名仅改元数据且不递增内容修订。即使挪进原项目锁，两项目争同名仍会穿过。[project_repository.py:602–624](../../../src/pyteck/respecth/project_repository.py#L602-L624) 校验后只返回路径，[project_repository.py:660–674](../../../src/pyteck/respecth/project_repository.py#L660-L674) 恢复先取源后加锁，[project_repository.py:702–717](../../../src/pyteck/respecth/project_repository.py#L702-L717) 物化校验与复制间也没有保护。[project_repository.py:538–569](../../../src/pyteck/respecth/project_repository.py#L538-L569) 在替换模式下含同指纹分支会清理，[project_repository.py:371–396](../../../src/pyteck/respecth/project_repository.py#L371-L396) 先发指针再删旧目录，清理失败收集 `cleanup_pending`，二次写失败也可能被忽略。须提供目录级唯一性、元数据版本与跨整个读取期的保护。

4. **Nuanced · 租约不等于写权，会话本体已有锁。** [ui_state.py:251–309](../../../src/pyteck/respecth/ui_state.py#L251-L309) 同服务看 Streamlit 私有会话 API，异进程还查 PID，扫描默认 300 秒，写冲突只取 30 秒，[ui_state.py:322–348](../../../src/pyteck/respecth/ui_state.py#L322-L348) 有心跳。[ui_state.py:398–426](../../../src/pyteck/respecth/ui_state.py#L398-L426) 会检查只读冲突，[ui_state.py:506–569](../../../src/pyteck/respecth/ui_state.py#L506-L569) 已在 `_state_write_lock` 下检查可选期望版本并递增，含 PID、创建时间和 mtime 复查，复查与 unlink 仍分离。[ui_state.py:231–242](../../../src/pyteck/respecth/ui_state.py#L231-L242) 在该事务之后另写租约和 `recent-session.json`。[atomic_io.py:17–24](../../../src/pyteck/respecth/atomic_io.py#L17-L24) 仅重试 PermissionError，底层 [solvers.py:28–41](../../../src/pyteck/respecth/solvers.py#L28-L41) 固定共用 `.tmp`，可能互相覆盖临时内容或 replace 时源已消失。最近会话只作偏好，不得据此认领编辑或删除权。

5. **Nuanced · score/redraw 确有覆写路径，目标取决于视图。** [cli.py:142–158](../../../src/pyteck/respecth/cli.py#L142-L158) 写 `accessible_output`。[result_access.py:7–36](../../../src/pyteck/respecth/result_access.py#L7-L36) 遇修订先物化，运行中按 progress 或活跃异常走快照，普通完成目录可直接返回原路径。[live_snapshot.py:20–30](../../../src/pyteck/respecth/live_snapshot.py#L20-L30) 同源同创建时间复用 `view`，[live_snapshot.py:46–84](../../../src/pyteck/respecth/live_snapshot.py#L46-L84) 依赖硬链接并用取消占位。最危险的窗口是 [runner.py:520–535](../../../src/pyteck/respecth/runner.py#L520-L535) 已发布 completed，仍持有 run.lock 做评分绘图，CLI 可同时写同一目录。[reporting.py:75–99](../../../src/pyteck/respecth/reporting.py#L75-L99) 涉及多份 CSV，[reporting.py:769–780](../../../src/pyteck/respecth/reporting.py#L769-L780) 还会删除旧图。单文件原子替换保不了整组。[app.py:863–868](../../../src/pyteck/respecth/app.py#L863-L868) 和 [app.py:977–987](../../../src/pyteck/respecth/app.py#L977-L987) 的评分与绘图也要迁移。

**还须纳入唯一写入者的入口。** [cli.py:75–98](../../../src/pyteck/respecth/cli.py#L75-L98) 的 check 经 [runner.py:53–60](../../../src/pyteck/respecth/runner.py#L53-L60)、[runner.py:75–109](../../../src/pyteck/respecth/runner.py#L75-L109) 可建目录、探测和准备机理，compare 虽在 [saved_runs.py:20–29](../../../src/pyteck/respecth/saved_runs.py#L20-L29) 检查新目的地，仍在 [saved_runs.py:104–107](../../../src/pyteck/respecth/saved_runs.py#L104-L107) 写出。[cli.py:132–139](../../../src/pyteck/respecth/cli.py#L132-L139) 的 analyze 复用身份目录并删除 CANCEL，[analysis_batch_job.py:27–50](../../../src/pyteck/respecth/analysis_batch_job.py#L27-L50) 也转发哨兵。[cache_maintenance.py:125–160](../../../src/pyteck/respecth/cache_maintenance.py#L125-L160)、[session_maintenance.py:125–141](../../../src/pyteck/respecth/session_maintenance.py#L125-L141) 依赖旧锁扫描。另见 [project_repository.py:269–272](../../../src/pyteck/respecth/project_repository.py#L269-L272)，所有项目都更新同一个目录索引代次，按项目加锁无法防止跨项目临时文件冲突。[src/pyteck/respecth/__init__.py:9–14](../../../src/pyteck/respecth/__init__.py#L9-L14) 还公开 `run_project/load_run`，必须提供兼容客户端或拒绝旧写调用，不能只修三个前端。

### 2.2 HDF5 依赖实证

全量检索 `rg --hidden --no-ignore -n -i 'tables|h5py|HDFStore|read_hdf|to_hdf' src -g '!*.pyc'`，再逐项区分 import、调用和文字。89 个 Python 文件中，上游 1 个文件直接导入 `tables`，ReSpecTh 0 个。`h5py` 仅 ReSpecTh 14 个文件、16 处导入。[pyproject.toml:27–44](../../../pyproject.toml#L27-L44) 的 `tables>=3.7` 在 L32，`h5py>=3.10` 在 L36，Neon 的 L29–33 引文漏掉后者。Python ≥3.12，Cantera 3.2 系列，PyChemkin 为可选项。[pyproject.toml:61–69](../../../pyproject.toml#L61-L69) 同一 wheel 暴露两套 CLI。

- [src/pyteck/__init__.py:6](../../../src/pyteck/__init__.py#L6) → [src/pyteck/eval_model.py:15](../../../src/pyteck/eval_model.py#L15) → [src/pyteck/simulation.py:17](../../../src/pyteck/simulation.py#L17) 顶层导入 PyTables。[src/pyteck/simulation.py:559–612](../../../src/pyteck/simulation.py#L559-L612) 以 `Float64Col` 和 `open_file` 写 `simulation` 表，[src/pyteck/simulation.py:616–630](../../../src/pyteck/simulation.py#L616-L630) 读回时间、压力、温度或质量分数求点火延迟。
- 即使延迟加载上述包入口，[src/pyteck/respecth/__init__.py:6](../../../src/pyteck/respecth/__init__.py#L6) → [solvers.py:13](../../../src/pyteck/respecth/solvers.py#L13)、[solvers.py:121](../../../src/pyteck/respecth/solvers.py#L121) 的 `RKDSimulation(BaseSimulation)` 仍引入同一模块。**首版保留两库。** 未来拆分需独立卡，隔离基类与导入副作用、保留上游安装契约，验证两个入口、旧表读写、重启、spawn 与 ReSpecTh 历史回放后才谈精简。

| h5py 直接使用文件及行号 | 实际用途 |
|---|---|
| [solvers.py:10–55](../../../src/pyteck/respecth/solvers.py#L10-L55)、[history_io.py:5–17](../../../src/pyteck/respecth/history_io.py#L5-L17)、[compact_storage.py:4–37](../../../src/pyteck/respecth/compact_storage.py#L4-L37) | 写工况历史、流式写入、压缩为端点 |
| [runner.py:133–134](../../../src/pyteck/respecth/runner.py#L133-L134) 与 [runner.py:580–587](../../../src/pyteck/respecth/runner.py#L580-L587)、[recovery.py:6–44](../../../src/pyteck/respecth/recovery.py#L6-L44) | 读取前驱和已存历史、恢复校验 |
| [analysis.py:15–32](../../../src/pyteck/respecth/analysis.py#L15-L32)、[analysis_cache.py:87–88](../../../src/pyteck/respecth/analysis_cache.py#L87-L88)、[analysis_comparison.py:8–40](../../../src/pyteck/respecth/analysis_comparison.py#L8-L40)、[analysis_reconstruction.py:7–29](../../../src/pyteck/respecth/analysis_reconstruction.py#L7-L29) | 历史分析、矩阵复用与物种、采样识别。重建可能重新求解 |
| [native_analysis.py:9–69](../../../src/pyteck/respecth/native_analysis.py#L9-L69)、[backends/diagnostic_io.py:12](../../../src/pyteck/respecth/backends/diagnostic_io.py#L12) 与 [backends/diagnostic_io.py:131–149](../../../src/pyteck/respecth/backends/diagnostic_io.py#L131-L149) | 分析矩阵读写、敏感性保存 |
| [backends/native.py:470–481](../../../src/pyteck/respecth/backends/native.py#L470-L481)、[backends/native_diagnostics.py:150–151](../../../src/pyteck/respecth/backends/native_diagnostics.py#L150-L151) 与 [backends/native_diagnostics.py:199–209](../../../src/pyteck/respecth/backends/native_diagnostics.py#L199-L209)、[backends/rop.py:9–75](../../../src/pyteck/respecth/backends/rop.py#L9-L75) | 追加后端属性、读取历史并写诊断矩阵、ROP 读取 |

两套绑定并存只构成待测风险。没有 DLL 冲突、400–800 MB 包体或 Python 调度瓶颈的测量。[runner.py:322–327](../../../src/pyteck/respecth/runner.py#L322-L327) 还无条件查询 Streamlit 包版本，桌面裁包前须消除这种隐式依赖或保留对应元数据。[backends/native.py:470–481](../../../src/pyteck/respecth/backends/native.py#L470-L481) 保存后以追加模式写属性，配合 [process_entry.py:4–15](../../../src/pyteck/respecth/process_entry.py#L4-L15) 的压缩，必须在隔离区内全部结束后再认定历史不可变。

### 2.3 四项工程判断的边界

**A · 锁。** 否决“内核即时回收”的承诺。[LockFileEx](https://learn.microsoft.com/en-us/windows/win32/api/fileapi/nf-fileapi-lockfileex) 保护句柄指定的字节区间。不同句柄的共享读锁可重叠，排他锁排斥其他句柄的相交访问，同进程另开也受约束。文件映射不受该字节锁保护。打开共享方式与区域加锁是两件事，锁文件也不自动保护旁边的 JSON。崩溃后释放可能延迟。Windows 支持 SMB 3.0 不代表同步副本共用锁，Linux [flock](https://man7.org/linux/man-pages/man2/flock.2.html) 在本地是协作锁，远程挂载还受内核、协议和挂载参数影响。按 §4.1 限定存储域，Linux CI 不代替 Windows 双进程实测。

**B · 进程。** [tools/launch_ui.py:57–84](../../../tools/launch_ui.py#L57-L84) 查监听者、命令行和健康状态，已有 `ProxyHandler({})`。[tools/launch_ui.py:108–134](../../../tools/launch_ui.py#L108-L134) 先试端口再释放，启动的是 Streamlit，写一个按源码目录共享的 `server.json`。它不能证明工作区同一性。[Windows 创建标志](https://learn.microsoft.com/en-us/windows/win32/procthread/process-creation-flags) 中 `DETACHED_PROCESS` 会使 `CREATE_NO_WINDOW` 被忽略，进程组和控制台标志均不解除父 Job。Tauri [sidecar](https://v2.tauri.app/develop/sidecar/) 可作分发载体，不能据此断言必随窗死或必然续算。受控父 Job 若随宿主关闭，须由独立用户级启动方启动 L2，不能擅自 breakaway，无法证明存活则阻断后台模式。

- [runner.py:383–386](../../../src/pyteck/respecth/runner.py#L383-L386) 使用 spawn。[task_executor.py:44–78](../../../src/pyteck/respecth/task_executor.py#L44-L78) 已是一槽一池，每池一个 worker，累计 8 次后在下次提交前热回收，提交抛 `BrokenProcessPool` 时换池。L40 是线程锁。按 [CPython 3.13 创建路径](https://github.com/python/cpython/blob/3.13/Lib/multiprocessing/popen_spawn_win32.py) 与 [worker 初始化](https://github.com/python/cpython/blob/3.13/Lib/concurrent/futures/process.py)，提交返回后从私有 `_processes` 找 PID 再 Assign 已有空窗。initializer 也晚于解释器启动和模块导入。一池多槽直接杀 worker 会扩大 [BrokenProcessPool](https://docs.python.org/3.13/library/concurrent.futures.html#concurrent.futures.ProcessPoolExecutor) 影响面。
- [task_executor.py:80–105](../../../src/pyteck/respecth/task_executor.py#L80-L105) 回调延后退役，[task_executor.py:108–160](../../../src/pyteck/respecth/task_executor.py#L108-L160) 超时和跳过先置外层 Future 再停池，`_cleanup_retired` 只 shutdown。[memory_control.py:65–91](../../../src/pyteck/respecth/memory_control.py#L65-L91) 先枚举后代再终止父进程，存在漏掉晚生子进程或已失父后代的窗口。[runner.py:390–424](../../../src/pyteck/respecth/runner.py#L390-L424) 内存保护和整池回收也会停池。不能在这些路径各塞一次 CloseHandle。按 §4.2 单点仲裁，保留内存保护与计时口径。
- [Job 官方语义](https://learn.microsoft.com/en-us/windows/win32/procthread/job-objects) 是最后一个句柄关闭才触发 `KILL_ON_JOB_CLOSE`，泄漏副本会阻碍清理。Windows 8 起支持嵌套，[已有 Job、UI 限制及父级约束](https://learn.microsoft.com/en-us/windows/win32/api/jobapi2/nf-jobapi2-assignprocesstojobobject) 仍可能令绑定失败。Job 无法接管外部代理自行启动的非成员，也不决定许可服务器释放时刻。零孤儿、无误杀和许可归还分别取证。

**C · 通信。** 随机端口只解决分配。仅检查回环地址不能防止浏览器向本机发请求，CORS 也不能替代鉴权。按 [HTTP authority](https://www.rfc-editor.org/rfc/rfc9110.html#section-7.2) 与 [OWASP 请求来源校验](https://cheatsheetseries.owasp.org/cheatsheets/Cross-Site_Request_Forgery_Prevention_Cheat_Sheet.html) 拒绝错误 Host、Origin 和简单表单。[EventSource 构造器](https://html.spec.whatwg.org/multipage/server-sent-events.html#the-eventsource-interface) 无任意请求头参数。禁止把 token 塞进 URL。由 Rust 或 Python 客户端接 SSE，WebView 只接类型化 IPC。代理、重定向、旧端口被占和防火墙策略都须测，详见 §4.3。

**D · 桌面。** [app.py:456–468](../../../src/pyteck/respecth/app.py#L456-L468)、[app.py:499–526](../../../src/pyteck/respecth/app.py#L499-L526) 与 [ui_state.py:625–631](../../../src/pyteck/respecth/ui_state.py#L625-L631) 分离输入勾选和已应用列表。[app.py:705–722](../../../src/pyteck/respecth/app.py#L705-L722) 预览复用 prepared_cases，[app.py:771–792](../../../src/pyteck/respecth/app.py#L771-L792) 启动 daemon 线程，[runner.py:273–291](../../../src/pyteck/respecth/runner.py#L273-L291)、[runner.py:313–317](../../../src/pyteck/respecth/runner.py#L313-L317) 再准备并重读 XML。1,270 行、234 行含 `st.session_state` 说明状态耦合，无法证明 Streamlit 在物理上做不到某个布局，也未证明 Web 技术必胜其他 GUI。保留同核心对照，取消重复建设。

- [Tauri 2.13.1 清单](https://github.com/tauri-apps/tauri/blob/tauri-v2.13.1/crates/tauri/Cargo.toml) 声明 `window-vibrancy` 0.8.1 兼容依赖。[同版 Windows 实现](https://github.com/tauri-apps/tauri/blob/tauri-v2.13.1/crates/tauri/src/vibrancy/windows.rs) 选首个支持枚举并丢弃底层调用结果。宿主调用返回不能证明用户看到了效果。两库独立发布，不假定同步兼容或维护期限。先走 Tauri 内置效果，不再叠调第二份 crate。T08.5 锁定实际 Cargo.lock、wry、窗口句柄接口、WebView2 和 OS build，升级逐套回放。上述版本仅为核查样本。
- [Mica](https://learn.microsoft.com/en-us/windows/apps/design/style/mica) 是窗口级不透明动态背景。[公开 DWM 系统背景枚举](https://learn.microsoft.com/en-us/windows/win32/api/dwmapi/ne-dwmapi-dwm_systembackdrop_type) 最低 Win11 build 22621。早期 Win11 与 Windows App SDK 口径分开，首版不依赖未公开属性，不承诺 Mica Alt。WebView 背景不透会遮住材质，全窗透明则有闪白、对比度与命中风险。[窗口配置](https://v2.tauri.app/reference/config/#windowconfig) 和 [非客户区命中](https://learn.microsoft.com/en-us/windows/win32/dwm/customframe) 都需真机检查。Win11 也须探测 [WebView2 Runtime](https://learn.microsoft.com/en-us/microsoft-edge/webview2/concepts/distribution)，企业禁更新或离线须预备安装路径。

## 3. 对 Neon 六个质询点的逐条裁决（Point-by-Point Verdict）

| [Neon §4](NEON_ARCHITECTURE_REVIEW.md) | 裁决 | 执行条款 |
|---|---|---|
| 1 路线裁剪 | **Modify** | 取消 Streamlit T09。T01–T03 仅止血，保留 T05c 必需的旧端接线、维护和同核心对照。T07–T08 先交付真实存储与离线读取，避免在假数据上验 Gate。桌面只接 T09、T11、T12b |
| 2 Rust 职责 | **Agree** | 首版仅宿主、材质、托盘、原生对话框、连接和受限 IPC。计划、写权、事件归 Python。禁止 Rust 再算缓存键、直写清单或调求解器 |
| 3 并发 P0 | **Modify** | 全部安全目标升 P0。工作区排他，读取另有保护。提交强制三字段，保存、取消、只读分别校验各自身份。杜绝无锁覆写与裸哨兵 |
| 4 三层进程 | **Modify** | 接受独立 L2 和逐槽 Job。拒绝拼接 detached 标志、事后绑 PID 和凭句柄关闭宣称许可已释放。采用创建时入 Job 的槽进程，见 §4.2 |
| 5 绘图与打包 | **Agree** | 前端数值预览，Python 出版。受管独立环境和短 ASCII 工作根。双 HDF5 绑定保留，工具链按实包选定。同步目录仅承接受控归档 |
| 6 一页交互规范 | **Agree** | §4.4 即冻结页，无需新增第三份文件。开工前签定，量化条款见 §5。未经再签不得改交互或放宽预算 |

## 4. 冻结技术契约（Frozen Contracts for Implementation）

### 4.1 进程、锁与发布权｜T02、T04、T05a–c、T07–T08

- **L1**　桌面宿主用 [Tauri capabilities](https://v2.tauri.app/security/capabilities/) 按本地窗口、命令和资源收权。React 只持展示和待提交草稿。过渡 Streamlit 的 Python 端与 CLI 是同级客户端。托盘、关闭窗口、退出前端、停止服务、取消尝试分开。活动中服务拒绝普通停止和热更新。退出前端与强杀窗口均不得触发取消。
- **L2**　每个物理工作区只允许一个本机 Python 服务提交。用规范化最终路径、卷与目录身份去别名，工作区 UUID 配合本机绑定识别副本。不同工作区隔离端口、命令、缓存与任务。拒绝嵌套写根和指向同一输出的别名。工作区换址或复制须重新绑定，不能复用旧实例。旧版程序不遵守新锁，先停旧写端、检查旧状态、隔离迁移，旧程序只开原格式只读副本。未完成 T05c 不对外开放混合写入。
- **OS 锁接口**　`acquire(resource, shared|exclusive, deadline) → guard`。本地工作区内固定独立锁文件，不删除、不 rename、不以 JSON 存在性判活。L2 从发现前到停止接单、撤销发现、刷盘和回收后始终独占 workspace guard，每个活动输出另独占 run guard。Windows 非继承句柄，共享打开读写、不共享删除，`LockFileEx` 锁 [0,1) 字节，显式 `UnlockFileEx` 同区间再 CloseHandle。同步非阻塞尝试，有限退避，到期 423。Linux 本地文件用 `flock(LOCK_SH/LOCK_EX | LOCK_NB)` 和 close-on-exec，避免 fork 继承。不得用 PID、超时、删文件抢锁。锁故障停止写入，元数据仅作诊断。
- **读写顺序**　L2 内串行提交。按工作区 → 名称目录 → 按 ID 排序的项目 → 运行 → 修订/结果固定顺序取所需锁，不做原地读升写。名称规范化、创建、重命名、唯一性复查和版本递增同事务。元数据变动也递增项目逻辑版本，作为下一次 `expected_revision` 的比较基准。长读在同一事务取不可变代次与引用，持共享读保护至复制、导出、物化或流式读取结束。清理须零引用并取得该资源排他锁，繁忙仅记待清理。客户端不跨网络持裸目录，断线释放服务端读引用前须结束实际 I/O。目录事务不能等待读者时阻塞事件线程。
- **发布**　同卷唯一暂存名，按清单核验长度、摘要、历史内容、目标及来源，关闭句柄、刷盘、重开，再切当前指针。附件为旧集合加显式新增减确认移除。跨卷先复制到目的卷暂存再验，严禁跨卷直接 rename。发布失败保留旧代、草稿和错误，已发布清理失败仅告警。[project_repository.py:22–31](../../../src/pyteck/respecth/project_repository.py#L22-L31) 是共 8 次尝试、最多 7 次重试，仅捕获 PermissionError，无法证明故障来自百度同步。同步盘只作归档目的或只读来源，活跃状态置本地，导入受控副本。归档使用唯一代次、检出基线冲突检测和重开验证，不承诺异机互斥。SMB、映射网络盘、未认证文件系统拒绝活动写根，可经本地校验副本离线查看。
- **L3**　每槽仅写私有 attempt 暂存，回传文件清单和结构化结果。L2 校验代次后按历史 → case JSON → 批次回执提交。[runner.py:460–466](../../../src/pyteck/respecth/runner.py#L460-L466) 先 submit 后记内存列表，[runner.py:491–518](../../../src/pyteck/respecth/runner.py#L491-L518) 存在延迟检查点，不能拿磁盘 manifest 当完整派发日志。新协议在交付前持久记录唯一派发意图，另存 worker 接收与开始、提交回执。崩溃不明标 `indeterminate` 并对账，禁止自动重送。仅确认重试可另开 attempt。成功缓存必须有完整提交证据。

### 4.2 逐槽执行与控制｜T05b、T08.5、T13

1. L2 是 Job 所有者。Windows 建匿名、不可继承、禁子代 breakaway 的独立 Job，先设 `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`。以 [PROC_THREAD_ATTRIBUTE_JOB_LIST](https://learn.microsoft.com/en-us/windows/win32/api/processthreadsapi/nf-processthreadsapi-updateprocthreadattribute) 在创建时纳入受控 Python 槽进程，验证成员后才发首项。Windows 10+ 走此路径。禁止先 spawn 再扫描绑定。单独 `CREATE_SUSPENDED → Assign → Resume` 仍有父进程在 Assign 前死亡留下挂起进程的空窗，首版不作为无证据回退。绑定、嵌套或权限失败即拒绝该槽执行并记录系统错误。先测宿主所在父 Job、构建代理、企业管控下的启动与退出。
2. 保留 TaskExecutor 调度接口，用显式启动的长驻单槽进程接收逐项请求，Windows 首版不直接改写 `ProcessPoolExecutor` 私有启动器。若槽内仍需 spawn，须验证所有后代自动入同一 Job，入口可导入、主模块无副作用、参数可序列化。Linux CI 用原单进程池适配器和受控进程组验证同一业务契约，服务崩溃无孤儿须另有监督证据，不外推 Windows 资格。
3. 身份为 `(slot_id, generation, run_id, attempt_id, task_id)`。同槽同时一个工况，正常复用到 8 次后下一次派发前换代。超时从派发计，含启动和压缩。跳过、超时、内存急停、异常回调、`_cleanup_retired`、`stop_owned_pool`、shutdown 汇入一次性退役。先封禁新提交，锁内只裁定一次终态，锁外协作停止、超时终止所属 Job、核对成员归零、等待与关闭所有句柄、回收队列后再复用。崩溃靠最后句柄兜底，晚回调不得覆盖新代。不可清空则隔离该槽并报错，不按进程名杀进程。禁止在回调或调度锁内阻塞 join。保留低内存保护和 BLAS 线程约束。
4. cancel 必带 `run_id + attempt_id`，skip 再带活动 `task_id + case_id`，内部核验槽代。事务内验证对象、状态与权限，记录意图和终态。拒绝裸路径或仅时间戳，旧代返回 `409 AttemptStale`。协作取消立即停止新派发，沿用最长 30 s 宽限，超时仅终止目标槽。迟到请求不改已提交结果，单项跳过不影响其他槽。分析任务同样绑定尝试。旧目录 CANCEL 只作历史诊断，不作为新服务控制通道。

### 4.3 本地服务与恢复｜T04、T05a–c

**传输和发现**　版本化 HTTP，`POST /v1/rpc` 使用受限 JSON-RPC 2.0 单请求，`GET /v1/events` 只读 SSE，快照以只读 RPC 获取。L2 取得工作区锁后直接绑定 `127.0.0.1:0` 并保持监听，禁止通配地址、端口扫描和先试后占。仅在用户私有、非同步的 runtime 目录按物理工作区身份原子发布 `workspace_id, instance_id, protocol, port, pid, process_start, cert_pin`。每次启动生成新实例、临时服务证书和高熵 Bearer Token，密钥与票据通过仅限当前用户的 OS 安全存储或受限引导通道取得。发现文件不含明文 token。业务 HTTP 使用回环 TLS 并校验该实例证书指纹，发凭据前先验服务。过期、退出、换端口或重启即撤销旧凭据、关闭旧流，重读发现并重验。端口复用不得向接替监听者发送 token。相同用户下已被攻陷的进程不在隔离保证内。

- 原生客户端直连数字回环，所有探活、RPC、SSE 与重连禁重定向、禁系统/环境代理和 PAC，`http://127.0.0.1` 旧探活同样处理。Rust 例如 [no_proxy](https://docs.rs/reqwest/latest/reqwest/struct.ClientBuilder.html#method.no_proxy)，Python 参考 [ProxyHandler](https://docs.python.org/3.13/library/urllib.request.html#urllib.request.ProxyHandler)。不得改用户全局代理或为放行关闭防火墙、杀软。阻断时提供脱敏诊断，无法建立安全连接就禁写。
- 每请求核验 peer、唯一 `Host/authority = 127.0.0.1:<port>`、实例、工作区与 Bearer。首版无浏览器直连，Origin 允许列表为空，出现即拒绝，含 null。无 Origin 仍须鉴权。不开放 CORS、Cookie、简单表单、GET 写操作、批量请求或无回执写通知。限定 JSON、长度、速率、超时与订阅队列。token 不入 URL、JS、命令行、日志或项目包。前端仅能调用白名单业务方法，路径由原生选择和服务端边界复核，拒绝任意命令、可执行路径、外部导航和项目自带安装授权。
- 安装包需带服务端 TLS、客户端验证与安全存储依赖，核验私钥 ACL 和轮换。发现与秘密权限失败、代理误走或凭据外泄均阻断 Gate，不准退回未鉴权连接。

**信封**　`id = request_id`，`method` 白名单，`params` 含 `protocol_version, workspace_id, instance_id, request_id, idempotency_key, project_id, simulation_id, plan_id, config_digest, expected_revision, run_id, attempt_id, payload`。未创建或不适用字段明确 null，必填缺失返回 400。每次传输换 request_id，每个写意图固定幂等键。持久去重按工作区、主体、方法、键和规范载荷摘要，同键同义即使跨重启也重放原回执并换响应 ID，同键异义 `409 IdempotencyConflict`。认证后先查回执，再做新操作校验。不得随端口或实例轮换丢失去重记录。

| 方法 | 持锁校验及失败语义 |
|---|---|
| 检查、启动、继续、失败重试、全部重算 | 检查按冻结输入字节、有效选择、版本、模型、实参、策略和目标生成不可变计划。启动类必须匹配 `plan_id + config_digest + expected_revision`，重试另核来源。科学身份漂移、扩大求解或旧编辑代返回 `409 PlanStale` 和差集，零提交。仅命中增加可缩小 Q 并记账。纯修订冲突返回 `409 RevisionConflict` |
| 保存、创建、改名、附加、移除 | 存量对象必须带对应逻辑版本，新建显式空前提和唯一名称，冲突 `409 RevisionConflict`。无计划草稿允许保存。cancel/skip 依 §4.2，不因另一个模拟刚保存而丧失取消权 |
| 读取、评分、重绘、比较、分析 | 按 result_id + generation 和能力读取。后处理只写独立工作副本，另存新代。禁止加载触发恢复或求解。分析需重建轨迹时单列成本并另行确认 |
| 通用错误 | 401 身份无效，403 来源或权限不符，`423 WorkspaceLocked` 表示未取得写权，客户端应重新发现或只读。业务错误以 HTTP 状态配 JSON-RPC 整数错误码及 `error.data.code` 英文符号返回，附阶段、对象、首因、差异、可重试性和脱敏日志引用 |

**快改防线**　编辑立即递增 `edit_seq`、撤销本地确认、阻断未应用及未确认的运行，按序提交草稿版本，丢弃过期预览响应。服务端以已确认的编辑代和冻结摘要为准。只有服务已接收新代而重放旧计划才应返回 PlanStale。本地未发往服务的编辑不可能由服务推断。若运行先被原子接受，后续编辑仅影响下次，不能追溯篡改本批。相同已接受请求按幂等契约返回原批次，不当作新一次旧计划提交。

**事件**　L2 独占耐久事务日志，状态、幂等回执和待发事件在同一提交点生效。文件先按代次暂存校验，发布指针用可恢复意图与提交标记衔接。`events.jsonl` 为可重放投影，先持久后通知，单工作区 `seq` 严格递增且跨实例不复位。按 [SPEC §5](SPEC.md) 记录定位与阶段，SSE `id=seq`。重连取一致快照及水位，再从该水位续流，已有有效本地状态可用 `last_event_seq / Last-Event-ID` 补发。按工作区和 seq 去重，缺口、截断、超保留期或队列溢出先补日志，不能证明连续就重取快照。崩溃尾行从已提交日志修复，重放不重新执行命令。服务死亡仅恢复已提交项，禁止凭退出码或孤立文件判成功。

### 4.4 一页式《Fluent/Mica 高密度工作台交互规范》｜T08.5 前冻结

| 区域 | 必须满足的交互与视觉约束 |
|---|---|
| 常驻顶栏 | 项目及修订，**编辑模拟 B**（脏、待应用、已检查）、**执行计划 A**（plan/run/attempt、进度、取消目标）、**查看结果 C**（来源、代次、只读）始终同屏。空态显式，操作带对象名，历史与当前双向差集、一键回到执行项 |
| 框架 | 左项目树，中部可伸缩参数表、工况和图，底部队列与可定位首因。默认保留原生边框和系统按钮，仅空白标题区可拖。双击最大化、还原拖动、Snap、边角缩放、任务栏避让与多屏 DPI 切换不得遮挡或吞点击 |
| 材质 | Win11 ≥22621 且系统允许时，仅标题栏与左树外壳显露 Mica。表格、编辑器、弹窗、图面、日志一律高对比不透明。Win10、较早 Win11、关闭透明、远程或效果失败采用同布局纯色，高对比跟随系统。首帧前同步原生和 WebView 底色、主题，切换不得白闪或先显示错误主题 |
| 密度与键盘 | 100% 默认行高 28 CSS px，正文 13–14 px，数字等宽对齐，单位常显。检查中文、CH₃NH₂、OH*、φ、负号及科学计数。树按 XML → dataGroup → 固定条件 → 原始行三态选择。万行虚拟表固定表头与身份列，以稳定 ID 保留焦点、滚动锚点和选择。方向键移动，Space 勾选，Shift 连选，Ctrl+A 只选筛选集并提示隐藏数，Ctrl+C 复制，粘贴先校验预览，Enter 应用编辑，Esc 放弃，Tab 跨区。无键盘隐式运行。焦点可见、可读屏，错误与选择不用颜色单独表达 |
| 图与离线 | JSON 仅传所需数值切片、单位、目标 ID、角色、失败和判据，降采样标注且不评分。正式模拟图走 [reporting.py:785–817](../../../src/pyteck/respecth/reporting.py#L785-L817) 的坐标 CSV 与 PNG/PDF/SVG，保留 [analysis_comparison.py:130](../../../src/pyteck/respecth/analysis_comparison.py#L130) 的专用分析导出。逐系列复核原始点、变换、缺失、单位与评分分母。双击结果包只读，文件关联未获批准不注册 |

### 4.5 分发与路径｜T00、T07、T08.5、T12a、T13–T15

- Tauri 外壳 + 版本化受管 CPython 环境，首轮对齐历史 3.13，锁定架构、wheel、原生库、数据文件、授权清单和摘要。`uv` 或 standalone 仅是构建候选。目标机不依赖系统 Python、Rust、开发工具、在线 pip 或用户 PATH。禁用户 site 污染，隔离 DLL 搜索与插件目录。测试两库正逆导入、实际加载 DLL 路径和版本、旧表及新历史往返、子进程、Cantera 数据与中文字体。记录安装、更新、回滚体积与耗时。
- [VC++ 运行库](https://learn.microsoft.com/en-us/cpp/windows/latest-supported-vc-redist) 按架构和工具集下限检测，准备合规运行库或管理员预置方案。WebView2 首选 Evergreen，断网用签名离线安装器，受控固定版须本地部署并承担安全更新、兼容回归和体积。按 [Tauri Windows 安装选项](https://v2.tauri.app/distribute/windows-installer/) 实测，不能以下载引导器替代离线包。受限用户缺前置条件明确阻断并记录 HOLD，不能冒充无管理员安装通过。
- 用户项目、原始数据和归档允许中文、空格、长路径。本机私有 runtime、密钥、事务日志、计算 scratch 与归档分别管理。`%LOCALAPPDATA%` 可能含中文或重定向，不能直接承诺 ASCII。对解析后的完整计算路径预检本地卷、非同步、无重解析逃逸、短 ASCII、权限、空间和最深文件名。默认根 ≤64 字符，内部完整路径 ≤200 字符。失败时选已授权的用户私有短根或管理员预置 ACL 目录，禁止默认写公共可篡改位置。无合格根只禁相关计算，保留离线浏览。每工作区、run、attempt、task、槽代唯一目录，绝不复用旧输出。
- `chemkin_cli` 只在专用子进程调用已验证安装的 `run_chemkin_env_setup.bat`，受控固定脚本与参数，后续程序用同版绝对路径。不得修改 L2、全局 PATH 或许可证，不导入 PyChemkin，无自动回退。已安装、环境可用、许可可用、逐模型验收分列。安装包不带商业安装和凭据。
- 壳与运行时允许分别交付，按兼容矩阵验证协议、事件、格式、缓存和迁移。签名与摘要通过后并排安装，活动服务用原版本跑完再切换，失败回滚到已验证组合。旧程序不支持的新格式只读隔离或拒绝，不原地降级用户数据。

## 5. T08.5 桌面垂直切片 Gate 与退路

**以下为预注册通过线，当前全部 HOLD。** 原型限一条贯穿选择、执行、保存、离线审阅与重连的真实路径。不得以 mock 替代 L2、Job、存储、Cantera 小批次或实际安装包。商业进程树可用受控替身测清理，商业许可与数值资格只在 T14 独立计分。Astra 在开测前封存机型、版本、安装物摘要、输入、操作脚本、记录工具与阈值。

### 5.1 固定测量条件

- 固定参考机 4 个物理核或以上、16 GiB、SSD、60 Hz、x64、本地 NTFS、交流供电。Win11 ≥22621 和 Win10 22H2 兼容机分别记录具体 build、CPU、GPU、DPI、运行时、安全软件和后台负载。测试 100/125/150/200% 及跨屏，性能按每个系统 100% 与 150% 分层判定。干净虚机另记配额，不能拿开发机结果替代。保存现版流程基线，随后同机同输入副本、同核心同资源对照 Streamlit 与桌面，旧端没有的功能标 N/A，不补造一棵树。
- 每个受测分层执行 20 次冷启动，每次独立重启或复原无缓存冷镜像，无残留服务或 WebView 进程。交互用 169 项等价清单与 10,000 行合成清单分别测，每动作至少 100 次，滚动至少 1,000 帧，预热 5 次单列。单调时钟从输入至正确数据首个完成绘制帧，另记帧间隔。按升序第 `ceil(p×n)` 项报 P50、P95 和最大值，原始失败、超时、冷样本不得剔除或混算。
- A 执行、编辑 B 并审阅 C，至少 3 名操作者交叉顺序各端各 5 次，记录耗时、必要操作数、误选和纠正。桌面完成时间中位数或操作数中位数至少一项减少 20%，另一项不得增加超过 10%，错误操作数不增加，误提交和误覆盖均为 0。不能完成可比测试则 HOLD。

| 指标 | P50 上限 | P95 上限 | 附加条件 |
|---|---:|---:|---|
| 冷启动至服务已鉴权、项目可操作 | 5 s | 8 s | 每次 ≤10 s，首次安装另列，首次运行同样须 ≤10 s，空壳不计 |
| 筛选至准确行集与计数可见 | 80 ms | 200 ms | 清空及隐藏项同测 |
| 连续滚动帧间隔 | 17 ms | 33 ms | 无空白错行或焦点漂移 |
| 批量勾选至可见三态更新 | 80 ms | 200 ms | 含筛选集全选与撤销 |
| 切换模拟或历史结果到正确首屏 | 150 ms | 400 ms | 三对象来源须同时正确，不能展示旧表冒充完成 |
| 前端重开至赶上已提交事件水位 | 2 s | 5 s | 强杀后至少 20 次，未补齐前写动作禁用 |

内存每 100 ms 采样，按 PID 与创建时间去重，统计宿主、专属 WebView2 子树、L2 及所有受控工作进程的 Private Bytes 同时总和，另交工作集、系统可用物理内存与提交余量。无求解空闲 60 s 后 ≤750 MiB，万行交互峰值 ≤1.25 GiB，双槽固定小算例总峰值 ≤3 GiB。100 次往返并静置 60 s 后相对初始稳定值增长 ≤100 MiB，无持续句柄增长。不得关闭原低内存保护换取通过。合成大表不作求解速度或科学精度证据。

### 5.2 正确性、进程和部署反例

| 必测路径 | 验收证据与通过线 |
|---|---|
| 计划与快改 | 6 → 未应用 0 → 已确认 3，按 [SPEC §3.2–3.3](SPEC.md) 复算命中与加密。Gate 用预置任务清单验证分区和调度，真实流程沿用已验网格。local 坐标生成只由 T10 验，不引入 T10 前置。每次尝试 T = H ⊎ F ⊎ B ⊎ Q，实际 S ⊆ Q，正常 S = Q，序列无重复，每个差项有原因。至少 100 轮乱序响应、快改和旧确认重放，已登记新编辑代后以新幂等键提交旧计划 100% 返回 `409 PlanStale`，未同步草稿本地阻断。越界任务、目标、重复提交和无故漏项各 0 |
| 并发与故障 | 桌面、CLI、过渡端同工作区并发，另开工作区作对照。每类至少 20 轮。双服务只一写者，竞争收到 423 或接入原服务。双改名、创建争同名、修订读删、恢复与保存、旧版写入、强杀持锁、磁盘满、禁硬链接、同步占用均测。旧修订冲突 409，旧尝试 cancel/skip 不误杀。特测 completed 到评分结束间 CLI score/redraw，来源逐文件摘要不变 |
| 保存与离线 | 已归档 A，B 依次零提交、部分、失败、取消、成功，外部 C 只读。保存后清临时测试会话重开，A 未授权移除 0，C 意外附加 0。校验包损坏隔离、图与 CSV、实验值、预测、单位、失败、判据、分母与原结果一致。评分重绘新增探测、求解和源改写均为 0 |
| L1 强杀 | 真实小批次运行时 `taskkill /F /PID <测试宿主PID>`，按身份确认目标，不带 /T。L2 实例与尝试不变，关窗、退托盘、重开和断流期间持续提交，快照补流后空洞、重复派发和重复终态均为 0。覆盖事件尾行损坏、日志轮换与同键重发 |
| L2 和槽故障 | 至少 2 槽，单槽累计 ≥24 项并跨两次换代，启动、执行、写回、回收各注入中止。测超时、跳过、内存急停、worker 崩溃、父 Job 限制、重复句柄、L2 强杀及派发后未记回执。强制终止触发后 5 s 内受控成员归零，单槽事件对邻槽误杀 0。L2 死亡后独占重建、回执可对账、未知项不自启。保留进程出生时间、Job 成员、句柄与事件时间线。故意泄漏必须检出、阻断复用并在解除注入后清空 |
| 鉴权与网络 | 伪 Host、重复 Host、恶意 Origin、无凭据、旧 token、端口接替、证书不符、跨工作区、表单、重定向、系统代理/PAC/环境代理均不得获得数据或写权，记录代理侧收到业务请求 0、日志泄密 0。防火墙/杀软拦截须明确失败，记录安装和首启弹窗及处理成本，不修改系统策略 |
| 干净机与外观 | 无 Python/Rust/Ansys/PyChemkin、普通用户、断网、中文空格用户名与长归档路径，验证安装、启动、Cantera 小算例、离线读包、卸载保数据。覆盖 WebView2 缺失与离线补齐、VC++ 前置缺失、短根不可写、网络盘拒写、旧版并存。Win11 支持环境须见真实 Mica 或走下述冻结规则，Win10、关闭透明、高对比、明暗切换、最大化边缘和键盘按 §4.4 逐项留屏录与操作日志 |

### 5.3 放行与回退

1. 逐格 PASS / FAIL / HOLD。任一越界、数据破坏、鉴权泄漏、科学偏差、进程失控、普通用户基线安装失败立即停止放行，封存失败输入与日志。共用核心有错则两端同时封禁受影响写路径，先回到对应卡修复。证据缺失保持 HOLD。
2. 原型最多两轮针对性修补复测，同一环境和阈值，重跑失败单元、相邻反例与全部 P0。仅可冻结选配项，例如未验证的 Fixed Runtime、文件关联、Mica Alt 或商业矩阵单元。基础 Mica 在支持环境失败可先以纯色诊断，须业主明确批准改变目标后重签重测才可放行，不能静默降级。正常系统降级按 §4.4 验收。
3. 两轮后仍有必测失败、冷启动任次超过 10 s、核心依赖无法共存、交互收益不足或无法可靠回滚，暂缓生产桌面化。冻结 T09、T11、T12b、桌面 T15。保留已验共用核心、CLI、Streamlit 最小兼容及旧读版，继续独立算法和后台卡。不自动恢复 Streamlit 大改。缺外部条件则待补证，不豁免。重新开 Gate 须带失败根因、成本和新证据。
4. 全部必测通过才由 Astra 签发技术放行回执，附各层原始样本、脚本和产物摘要、前后差异、失败清单与冻结项。Gate 只授权生产 UI 开发，不授予商业能力、公开发布或退役旧端权限。

## 6. 需业主最终拍板的残留决策项

**仅一项合并签发。** 批准本决议替换原 Streamlit 大改安排、§4.4 交互规范及 §5 预注册预算和退路，并授权启动修订版 [TASKS.md](TASKS.md)。可一次签完，不另等选库、许可或每个界面细节的签字。当前尚未签发。此后放宽硬门槛、改变目标或公开发布须另获授权。

签发后第一批均为 `gpt-6.2-sol`，各自独立上下文、测试副本和写集。Astra 先封存同一磁盘基线，再并行派发。

| 工单 | 前置 | 第一份验收回执 |
|---|---|---|
| T00 | 无技术依赖 | 区分真实库与离线环境，独立差分相对 3%、绝对 1e−4 不改，剖面单轨迹，双库与路径清单 |
| T01 | 无技术依赖 | 两机理 6 → 未应用 0 → 确认 3，别名拒绝，下载有效范围与库分离 |
| T02 | 无技术依赖 | A 保留、B 五状态、引用保护、冲突与复制故障回滚，逐文件对账 |

T03 只在 T01、T02 通过后串行整合，验收到真实 worker。首批不派 Tauri 生产 UI、商业求解或发布。
