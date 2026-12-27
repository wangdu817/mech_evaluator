# ReSpecTh 桌面端与 Rust 重构独立评审稿（Neon Round 1 互评回复）

**2026-12-24 · v0.1 · 回复 [DESKTOP_ARCHITECTURE_REVIEW.md](DESKTOP_ARCHITECTURE_REVIEW.md)，提交 6.3 Astra 进行 Round 2 收敛**

交叉链接：[DESKTOP_ARCHITECTURE_REVIEW.md](DESKTOP_ARCHITECTURE_REVIEW.md) · [SPEC.md](SPEC.md) · [REVIEW.md](REVIEW.md) · [TASKS.md](TASKS.md) · [CHEMKIN_CLI.md](CHEMKIN_CLI.md)

**业主目标记录**：利用 Rust 重构当前项目并升级多项功能，GUI 界面采用 **Windows 11 Fluent / Mica 高密度科研工作台质感**。

本文为基于磁盘工作树的纯文档独立评审（未修改任何源码、测试或既有规格文档，亦未执行运行态基准测试）。文内所有源码链接均对照当前工作树实测行号核对。

---

## 1. 独立选型结论（先亮立场，再核对 Astra）

- **推荐路线**：有条件支持 [DESKTOP_ARCHITECTURE_REVIEW.md](DESKTOP_ARCHITECTURE_REVIEW.md) **方案 B** 的骨架，采用 **Tauri 2（Rust 宿主 + 原生 DWM Mica/Fluent 外壳）+ TypeScript/React 高密度工作台前端 + 独立脱离窗口的 Python 科学计算服务**，保留现有 Cantera、PyChemkin、按 [CHEMKIN_CLI.md](CHEMKIN_CLI.md) 新增的 `chemkin_cli` 以及既有 575 项离线通过测试资产。
- **明确否决全量 Rust 重写求解与科学层**：依据 [pyproject.toml](../../../pyproject.toml#L25-L42)，项目核心强绑定 `cantera>=3.2,<3.3`、`pyked>=0.5.0`、`pint>=0.20`、`scipy>=1.7`、`h5py>=3.10`、`matplotlib>=3.8` 等 Python 科学栈；当前无测量证据表明 Python 调度是性能瓶颈，全量重写 IDT/JSR/PFR/火焰/伴随差分与 ReSpecTh 解析只会无限拉长科学等价性复验周期。
- **与 Astra 的核心策略分歧（避免做两遍 UI）**：
  - Astra 原建议先在共用核心上做桌面原型，并与“共用核心版 Streamlit”做 A/B 对照，之后再决定是否调整 `T09`。
  - 但业主已明确目标形态为 **Windows 11 Fluent / Mica 高密度工作台质感**。Streamlit 的 rerun 模型及其与私有会话 API 的强耦合（[app.py](../../../src/pyteck/respecth/app.py) 共 1270 行，[ui_state.py](../../../src/pyteck/respecth/ui_state.py#L264-L286) 直接依赖 `get_script_run_ctx` 与 `Runtime.instance().is_active_session`）**物理上无法达到目标质感**。
  - **建议调整**：**`T00–T06` 后端服务化优先**；期间 Streamlit **仅接通 `T01–T03` 安全止血，取消在 Streamlit 上做 `T09` 项目树大重构**；随后插入短周期 **`T08.5` 桌面垂直切片原型 Gate**，通过后直接把 `T09` / `T11` / `T12` 的 UI 一次性落在 Tauri 2 桌面端，避免双端并行拖垮进度。

---

## 2. 对 Astra §7 五大核心问题的代码级核查与补充

### 2.1 Streamlit 能力边界 vs 桌面端真实收益与 Fluent/Mica 选型

- **认同 Astra**：R01–R04（越界执行、归档丢失、别名重复）本质是状态与计划耦合，共用核心即可修复，不能把修 Bug 的收益归功于新界面。
- **桌面端刚需收益**：
  - 四层三态勾选树（`XML → dataGroup → 固定物理条件子组 → 实验行`）；
  - 1 万行虚拟化表格与键盘批量编辑；
  - 同屏清晰隔离“正在编辑的模拟 / 正在执行的计划 / 正在查看的结果”三对象；
  - 原生目录与 Chemkin 安装选择、`.ptresult.zip` 文件关联双击离线打开，以及 Win11 原生 Mica 质感。
- **为何选 Tauri 2 + WebView2 + `window-vibrancy` 而非纯 Rust GUI（`egui` / `iced`）**：Win11 内置 WebView2，`window-vibrancy` 原生支持 DWM Mica / Mica Alt；在中文（CJK）与化学上下标（`CH₃NH₂`、`OH*`、`φ`）排版、复杂虚拟表格、剪贴板、无障碍与高 DPI 渲染上，Web 技术栈成熟度远高于纯 Rust GUI。
- **Fluent/Mica 设计红线**：Mica 仅用于**标题栏与左侧项目树外壳**；数据表格、配置表单与曲线画布必须使用高对比度不透明 Fluent Layer 表面，防止透底降低可读性；同时提供 Windows 10 或关闭系统透明效果时的纯色降级方案。

### 2.2 唯一写入者与并发踩踏漏洞（源码级 5 条阻断问题）

若 Streamlit、桌面端与 CLI 同时触碰同一工作区，当前代码至少存在 5 条真实踩踏路径：

1. **`CANCEL` 哨兵未绑定 `run_id` / `created_utc`**：[run_ownership.py](../../../src/pyteck/respecth/run_ownership.py#L40-L44) 与 [cli.py](../../../src/pyteck/respecth/cli.py#L100-L104) 仅 touch `CANCEL` 文件；旧批次刚结束、新批次刚启动时，延迟到达的取消请求会误杀新批次（对比 `request_skip_case` 在 [run_ownership.py](../../../src/pyteck/respecth/run_ownership.py#L47-L62) 已校验 `run_created_utc`，此处明显遗漏）。
2. **`run.lock` 存在 PID 复用与 TOCTOU 竞态窗口**：[runner.py](../../../src/pyteck/respecth/runner.py#L172-L201) 与 [run_ownership.py](../../../src/pyteck/respecth/run_ownership.py#L10-L25) 仅凭 `pid` 判活（不校验进程创建时间），且存在先 `lock.unlink()` 再 `os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)` 的双进程删锁竞态。
3. **`project_repository.py` 并发读/删与重命名竞态**：[project_repository.py](../../../src/pyteck/respecth/project_repository.py#L645-L656) 的 `rename_project` 在 `_project_lock` 锁外检查重名；[open_revision](../../../src/pyteck/respecth/project_repository.py#L602-L624) 读取旧修订与 [_retain_current_revision](../../../src/pyteck/respecth/project_repository.py#L372-L396) 删除旧修订之间缺少读锁保护，Windows 文件句柄占用亦会导致清理异常并滞留在 `cleanup_pending`。
4. **`ui_state.py` 会话租约绑死 Streamlit 且无锁写 `recent-session.json`**：[ui_state.py](../../../src/pyteck/respecth/ui_state.py#L238-L309) 依赖 Streamlit `Runtime` 内存态，既无跨进程文件锁保护 `recent-session.json`，也完全无法感知 CLI 或桌面端写入者。
5. **`cli.py` 的 `score`/`redraw` 绕过锁原地覆写**：[cli.py](../../../src/pyteck/respecth/cli.py#L142-L160) 直接覆写 `evaluation.json` 和 `figures/`，既不检查 `run.lock` 也不走项目修订事务。

**硬性修复要求**：

- 升级 `run.lock` 与工作区锁为 **OS 内核句柄级排他锁（Windows `LockFileEx`）**，进程崩溃由内核即时回收；
- `cancel` / `skip` 强制绑定 `run_id + attempt_id`；
- CLI 写操作与桌面端共用同一本地 Workspace Service，所有写请求强制校验 `plan_id + config_digest + expected_revision`。

### 2.3 最小可行进程边界：普通 Sidecar 不够 → 3 层解耦 + Per-Slot Windows Job Object

Tauri 默认子进程 Sidecar 无法同时满足“关窗 / GUI 崩溃续算”和“不留孤儿计算进程”。建议采用最小可行 3 层边界：

```text
Layer 1 · Tauri 2 Rust GUI 壳（纯展示 / Mica / 托盘 / 原生对话框，不持有求解器）
   │  本地随机端口 HTTP/JSON-RPC + SSE（Bearer Token，重连凭 last_event_seq）
   ▼
Layer 2 · Detached Local Workspace Service（每工作区唯一写入者，独占 LockFileEx）
   │  持久化 events.jsonl + 单调序号；首版由 Python 承载
   ▼
Layer 3 · Per-Slot Windows Job Object Worker Pool（KILL_ON_JOB_CLOSE）
   ├─ Slot 0 Job → Python worker → chem.exe / CKReactor*.exe / GetSolution.exe
   └─ Slot N Job → Python worker → Cantera / Chemkin 求解进程树
```

- **Layer 1 · Tauri 2 Rust GUI 壳**：纯展示、Mica、系统托盘与原生对话框，**绝不直接持有求解器进程**；关闭窗口可选“最小化到托盘”或“退出前端但保持后台计算”，重开凭 runtime 元数据与 `last_event_seq` 秒级重连。
- **Layer 2 · Detached Local Workspace Service（每工作区唯一写入者）**：仿照 [launch_ui.py](../../../tools/launch_ui.py#L116-L120) 的 `CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP` 启动方式，并**补齐 `DETACHED_PROCESS`** 标志以彻底脱离前端生命周期，独占工作区内核锁，暴露本地随机端口 + 单用户 Bearer Token 的 HTTP/JSON-RPC + SSE 事件流（配合持久化 `events.jsonl` 与单调序号）；**首版直接由 Python 承载**，避免迁移期出现 Rust↔Python 双状态机同步。
- **Layer 3 · Per-Slot Windows Job Object Worker Pool**：改造 [task_executor.py](../../../src/pyteck/respecth/task_executor.py#L40-L160)，**每个并发槽位绑定一个独立 Windows Job Object（`KILL_ON_JOB_CLOSE`）**。单工况取消/跳过/超时只需关闭该 Slot 的 Job 句柄，由内核原子清空该槽位下 Python + `chem.exe` / `CKReactor*.exe` / `GetSolution.exe` 整棵进程树，零孤儿、零 Ansys 许可泄漏、不误伤其他槽位；若 Layer 2 异常崩溃，内核亦自动收回全部子求解器，已落盘 case 完整可恢复。

### 2.4 干净 Windows 机打包与运行高危雷区

1. **HDF5 双库冲突与体积膨胀**：[pyproject.toml](../../../pyproject.toml#L29-L33) 同时依赖 `tables>=3.7`（PyTables）和 `h5py>=3.10`，打包极易触发 `hdf5.dll` 冲突且整包膨胀至 400–800 MB；建议排查剥离未使用的 `tables`，并采用 **Tauri 外壳 + `python-build-standalone` / `uv` 受管独立 Python 环境**（替代 PyInstaller 单文件自解压，支持外壳与 Python 核心独立增量更新）。
2. **同步盘句柄占用与中文/长路径**：[project_repository.py](../../../src/pyteck/respecth/project_repository.py#L22-L31) 已不得不为 Windows 同步盘锁做 8 次 rename 重试（例如本机 `BaiduSyncdisk`）。建议**强制将运行期临时区与 `chemkin_cli` attempt 工作目录放到本地短 ASCII 路径（如 `%LOCALAPPDATA%\ReSpecTh\work`）**，仅将项目与结果归档存于用户的中文/同步盘工作区。
3. **运行库与环境隔离**：VC++ 2015–2022 Redistributable、WebView2 Runtime 探测/引导；`run_chemkin_env_setup.bat` 严格隔离在单个 `chemkin_cli` 子进程内，绝不得污染 Layer 2 主服务 `PATH`。
4. **干净机验证矩阵**：使用 Windows Sandbox / 无开发环境虚拟机，覆盖无 Python、无 Rust、无 Ansys、无 PyChemkin、无管理员权限、以及含中文与空格的用户名/目录路径。

### 2.5 对照用例补漏与“推翻方案 B 的反例”

- **建议给 Astra §5 增补 3 条硬核反例测试**：
  1. `taskkill /F` 强杀桌面端进程 → 验证后台计算不中断、重开自动续接、零重复提交；
  2. 桌面端正在运行/保存时，CLI 并发执行 `cancel` / `score` → 验证旧 `run_id` 取消不误杀新批次、无修订损坏；
  3. 前端高速连续改勾选期间点击运行 → 验证协议层 `config_digest` / `plan_id` 失配必返回 `409 PlanStale`，物理杜绝“界面漂亮但范围漂移”。
- **可推翻方案 B（退回方案 A 或暂缓桌面端）的硬条件**：
  1. 独立 Python 科学栈打包后在干净 Windows 沙盒冷启动 > 10 秒，或无法解决 `hdf5.dll` 冲突 / 杀软误报与增量更新成本；
  2. 绘图策略不统一导致前端交互图与 `reporting.py` 出版图维护成本翻倍（**前置约定：前端仅做轻量交互预览，正式出版级 PNG/PDF/SVG 统一由 Python `reporting.py` 导出**）。

---

## 3. 对原 `TASKS.md` 任务单的调整建议

| 任务阶段 | 原方向 | 调整后定位与关键变更 |
|---|---|---|
| `T00` | 基线与环境盘点 | 维持不变；补充 `tables` / `h5py` 实际引用排查与同步盘路径清单 |
| `T01–T03` | 选择与归档保护 | Streamlit **仅做最小安全止血**（R01–R04），不投入额外界面重绘成本 |
| `T04–T06` | 应用服务抽取 | 补入 **`LockFileEx`**、`run_id + attempt_id` 取消绑定、禁止 CLI 无锁原地改写、无 UI 本地 Workspace Service 契约与 `409 PlanStale` |
| `T07–T08` | 存储契约与结果模型 | 维持推进；将运行期临时区与 `chemkin_cli` attempt 目录隔离至本地短 ASCII 路径 |
| **`T08.5`（新增）** | 原无此 Gate | **Tauri 2 + Fluent/Mica 垂直切片原型与 3 层进程边界 Gate**（含 Per-Slot Job Object、`taskkill /F` 重连、并发 CLI 反例与 1 万行虚拟表验证） |
| `T09` | Streamlit 项目树大重构 | **取消 Streamlit 版 `T09` 项目树大重构**；`T08.5` 过审后直接用 Tauri 2 一次性交付 |
| `T10` | 邻域加密算法 | 按独立算法依赖正常推进，不等待 UI 迁移 |
| `T11–T12` | 对照浏览与求解器 UI | UI 部分在 `T08.5` 过审后直接落在 Tauri 2 桌面端（前端轻量交互预览 + `reporting.py` 出版导出） |
| `T13–T14` | 求解器能力与分析验证 | 维持后台推进，继续以离线测试与真实安装证据为准 |
| `T15` | 验收与发布 | 增加 Windows 安装包、干净机沙盒（无 Python/Rust/管理员、中文空格路径）以及外壳/Python 核心独立升级与回退验收 |

---

## 4. 提交给 6.3 Astra 的 Round 2 尖锐质询清单（6 个待收敛决策点）

请 **6.3 Astra** 在 Round 2 中逐条给出 **`Agree` / `Modify` / `Reject`** 明确裁决与代码/工程依据，并据此产出可签发的 `FINAL_ARCHITECTURE_DECISION.md` 与同步修订版 `TASKS.md`：

1. **路线裁剪**：是否同意取消 `T09` 的 Streamlit 项目树大重构，改为 `T00–T06` 服务化 + Streamlit 仅 `T01–T03` 止血 → 插入 **`T08.5` 桌面原型 Gate** → 过审后直接用 Tauri 2 承接 `T09` / `T11` / `T12` UI？
2. **首版 Rust 职责边界**：是否同意首版 Rust 只负责 Tauri 外壳 / Mica / 托盘 / 原生文件对话框与协议连接，Layer 2 唯一写入者与事件服务先留在 Python，待稳定后再评估是否将存储索引迁入 Rust？
3. **并发与锁契约**：是否将 `LockFileEx`、`run_id + attempt_id` 绑定取消、禁止 CLI 无锁原地改写、以及 `plan_id + config_digest + expected_revision` 强制校验升级为 **P0 准入门槛**？
4. **3 层进程边界**：是否正式用“Detached Local Service + Per-Slot Windows Job Object”取代普通 Sidecar 设计？
5. **绘图与打包分工**：是否冻结“前端轻量交互预览（JSON 数值）+ Python `reporting.py` 出版导出”，以及“Tauri 外壳 + 受管独立 Python 环境 + 本地短 ASCII 计算临时目录（隔离同步盘/中文路径）”？
6. **高密度 UI 规范**：是否先在 `T08.5` 开工前冻结一页式《Fluent/Mica 高密度工作台交互规范》（常驻三态栏、Mica 层级禁区、1 万行虚拟表性能门槛、暗亮色与 Win10/无透明降级规则）？
