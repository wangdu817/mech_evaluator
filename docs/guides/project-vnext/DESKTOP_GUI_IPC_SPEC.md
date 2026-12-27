# ReSpecTh 桌面工作台 GUI 与 IPC 设计规范

D-GUI-R2 · 2026-12-27 · Windows 首版 · T08.5 / T09 / T11 / T12b 共用唯一前端蓝图

本轮按业主裁决冻结 §6.1–6.2，取代首轮图表页的编码、坐标与导出交互。依据为 [R-GUI-PLOT 调研](PLOTTING_UX_RESEARCH.md) §2–4。四张离线合成图仅供视觉签核，不能代替 T08.5 真机 Gate、出版文件验收或 T14 资格。

适用基线为本机 CH3NH2 工作树（HEAD `381f28a311f31e85015c126ec4192a02f775e634`，含未提交与未跟踪文件）。行号指本次盘面 `src/pyteck/respecth/`。本文细化[架构决议 §3–5](FINAL_ARCHITECTURE_DECISION.md)、[产品规格](SPEC.md)、[任务单](TASKS.md)与[第三后端细则](CHEMKIN_CLI.md)。不代签 S0、Gate 或商业能力。遇冲突遵守上位裁决，冻结受影响入口，交 Astra 统一修订。

**读表规则**　「现」是可核对的 Python 符号或线协议。「定」是下游须实现的 L1 设计。「拟」是提供方尚须签定的 L2 扩展，禁止当成可调用接口。下文未注明已存在的 UI 名、Props、命令、事件、目录和夹具均属设计。§3.7 列出后端前置缺口。Gate 证据当前均为 HOLD。

## 1. 三对象常驻顶栏与信息架构

### 1.1 布局冻结页

以客户端内容区 CSS px 计量，原生标题栏和非客户区在外。默认 1440 × 900，按目标屏工作区收缩。首屏读序、Tab 序、窄屏折行序均为项目 → B → A → C → 左树 → 主区 → 队列。标题栏显示应用名和项目短名。对象栏固定、不滚出、不放进汉堡菜单。仅 §6.2.4 绘图独占可临时隐藏外壳。所有尺寸含边线。

```text
┌ 原生标题栏   ReSpecTh · 甲胺机理对比             空白拖动区                 ─ □ × ┐
│ 项目 · r000018  │ 编辑模拟 B · JSR 排查  │ 执行计划 A · 点火基线        │ 查看结果 C · 外部只读 │
│ 附件 2 · 有更改 │ 待应用 · 3 行 · 1 机理 │ plan … / run … / attempt … │ 批次名 · 代次 · 部分  │
│ 保存项目…       │ 应用 B   检查 B        │ 已提交 2/5  定位 A  取消 A… │ 对比 C 与 A  打开结果 │
├────────────────┬──────────────────────────────────────────────────────────────────┤
│ 输入库          │ 对象面包屑 / 范围 / 设置 / 检查与运行 / 批次   或 C 的只读页签      │
│ 模拟 → 范围树   │ 筛选、命中行、已选、隐藏已选、撤销 / 清空                         │
│ 结果            │ 固定身份列 │ 参数或工况表                         │ 数值预览      │
│ 消息            │           │ 可滚动数据区                         │ 图例与单位    │
├────────────────┴──────────────────────────────────────────────────────────────────┤
│ 任务队列  阶段  首因  影响数  定位  日志                 L2 连接与水位 / 写权限    │
└───────────────────────────────────────────────────────────────────────────────────┘
```

| 区域 | 尺寸与缩放 | 保留信息与命中 |
|---|---|---|
| 对象栏 | 宽 ≥1200 高 96，水平内边距 12，列隙 8，四列最小 192/260/364/260，剩余按 2:3:4:3 分。三行 24/24/32，上下各 8 | 20 高状态胶囊，图标 16 + 文字，按钮高 28、间隔 4、内边距 8。标识默认前 8 位，冲突扩展或另给唯一短号。聚焦、悬停及详情可读可复制完整 ID |
| 左树 | 默认 264，拖动 208–384，分隔条 4、命中 8 | 树内独立滚动，层级缩进 16，展开钮和复选各 24。底部 32 常驻选中摘要 |
| 主区 | 页签 36、工具条 36、表头 32、数据行 28。表主视图净宽 ≥880 时预览居右，初始 36%，最小 320，表最小 520 | 其余宽度表和图为同对象互斥页签。C「图表」以图为主，工具条下可折叠一行选组条，原行读数放图下，完整表另开同对象视图。横滚只在数据区，单位列常显。分隔条方向键步长 8，双击复位 |
| 底部 | 默认 176，高度可调 112 至客户高 40%，折叠仍留 36。首因行与连接态常显 | 队列可置顶，首因可展开，日志在不透明抽屉中。卡片、弹窗不覆盖对象栏，模态时栏可见但禁操作 |

宽 760–1199 使用两行两列，栏高 176，左列 40%，右列 60%，项目/B 在上、A/C 在下，操作收成一个文字主按钮及带对象名的更多菜单，A 的定位和取消仍直达。宽 <960 树改成正文左侧覆盖抽屉，失焦收起并还焦。宽 <760 四条各 56，第一行放对象、状态，第二行放关键 ID、计数与短动作，A 显示三种短号和进度。小屏将三个短号压至唯一编号并保留完整读屏名。常规最小客户区 640 × 420，受工作区限制时下调到可用尺寸，保留四条、队列折叠行，主区独立滚动。高 <640 默认折叠队列，文本放大允许行高增长和重排，禁缩小字号或整页缩放来塞入内容。

### 1.2 对象身份与动作

| 常驻槽 | 绑定与空态 | 操作及状态转换 |
|---|---|---|
| 项目 | `workspace_id + project_id`，名称、`logical_revision` 与附件数。未打开显示「无项目 · 新建 / 打开」，C 仍可打开 | 「保存项目〈名〉」「另存项目〈名〉」「打开结果包」。改名也更换逻辑版本。历史内容修订 `latest_revision` 单列。断流、冲突或只读时显示锁图标及禁写原因 |
| 编辑模拟 B | 按项目及 `simulation_id` 隔离。空态「未选模拟 · 选择模拟」。显示名称、后端、行/机理数 | ● 有更改、铅笔 待应用、! 校验失败、✓ 已应用待检查、✓ 已检查待确认、锁 已确认。保存脏标与运行确认并列。「应用 B〈名〉」「检查 B〈名〉」「确认计划〈短号〉」「运行 B〈名〉计划〈短号〉」。只有最后一步产生提交意图 |
| 执行计划 A | 工作区、项目、模拟、`plan_id + run_id + attempt_id` 固定。无活动时「无执行项」，可标「上次 · 已结束」，无取消 | 显示阶段、已提交/本次 Q、成功/失败/受阻及待处理，未知为 —，Q=0 显示无新求解。队列选中尝试才能切换 A。「定位 A」滚到该尝试并展开当前任务，B 草稿和 C 绑定不动。「取消 A〈名 / run / attempt〉」复述影响并确认。单项「跳过 A〈task / case〉」只在活动项出现 |
| 查看结果 C | 来源类型（已归档 / 会话 / 外部）、来源名称、`result_id + generation`、来源 run/plan、完整度、只读锁。空态「未打开结果 · 打开结果包」 | 「比较 C 与 A」「比较 C 与 B 已检查计划」「附加 C 的副本到项目〈名〉」「从 C 新建模拟」。切换结果仅换 C，另存派生代须另行打开。运行完成提示「查看 A 的结果」，禁止自动顶替 C |

主区一次聚焦一个对象。左树顶层固定为输入库（XML、机理、热力学、输运、映射）/ 模拟（范围、设置、检查与运行、批次）/ 结果（已保存、会话、外部只读）/ 消息。C 页签为概览、失败、评分、图表、敏感性、ROP。切页保留焦点与滚动。队列的「回到执行项 A」只导航，不套用 A 的配置。跨项目切换先列 B 未保存项，允许保存草稿、放弃或留在原页。打开失败原视图完整回滚。同工作区旧 A 继续显示项目名，跨工作区解除旧订阅与操作权，说明原服务继续运行，不能用新连接控制旧 A。

**差集方向固定**　默认当前基线为 A 的冻结计划，可显式切至 B 的有效检查版。显示「当前有、C 缺」「C 有、当前缺」「同项变化」三列及原始数量，可按实验/机理/角色定位。任务层同源用 `task_id`，跨模拟或历史用服务给出的可比身份，目标层核对输入摘要、原组/行、属性、仪器、模型实例、判据、角色、坐标和目标键。缓存动作、来源、失败和单位差异另列。未知身份单列「不可比」，禁用按名称拼接。无有效基线提示先检查。筛选与排序不改全集、分母或附件。

### 1.3 保存与离开

- 保存面板按「原附件 ∪ 明确新增 − 已确认移除」列 ID、代次、范围、预计字节、去重及受保护项。新批次默认勾选随项目保存，首次新增展示摘要再确认。仅保存设置保持原集合。运行中只取同一代已提交快照，零提交提示仅保存配置，部分标 `partial`，未提交标 `pending_at_snapshot`，不等同取消。失败保留原代与草稿，发布后清理失败只告警。
- 输入库、模拟范围、待应用文本、设置、附件增删、评分、图和分析分别记脏。保存草稿、检查通过、已归档三个回执独立。无效模拟可存问题草稿，不阻塞健康模拟和 C。组件卸载不清脏。只读 v2 映射单模拟，未知选择须重选，升级需显式另存，保留原件。
- T09 的 `.ptsettings.yaml` 只带设置和范围说明，导入先映射和差异确认。`.ptsim.zip` 带所用输入，导入/复制用新模拟 ID，丢弃运行身份。`.ptproj.zip` 可选仅定义、选中批次或全部附件，缺依赖标不可移植。可运行 YAML 限已应用有效范围，保留库在项目内。关闭、显式清理、移除引用和删除原件互不联动。切换与恢复均沿用同一脏清单。

## 2. Windows 11 框架、材质与 Design Tokens

### 2.1 首帧、主题和命中

1. 先取真实 OS build、系统明暗/强制颜色、透明效果、远程会话和系统策略。仅 Win11 build ≥22621 且允许、本地、非高对比时尝试 Tauri 内置 `Effect::Mica`。按[公开 DWM 下限](https://learn.microsoft.com/en-us/windows/win32/api/dwmapi/ne-dwmapi-dwm_systembackdrop_type)拦截早期分支。按[微软 Mica 说明](https://learn.microsoft.com/en-us/windows/apps/design/style/mica)区分窗口背景与内容层。禁止 Acrylic、模拟壁纸、模糊滤镜、额外效果库及未公开属性。
2. Rust 动态建 `main`，`visible(false)`、`decorations(true)`、可缩放，先设原生 theme 和同色背景。纯色模式 WebView 背景 alpha 255。Mica 模式 `transparent(true)` 配 `EffectsBuilder`，背景使用同主题 RGB、WebView alpha 0，原生背板承底。Windows WebView 不用中间 alpha。根和树外壳才允许透底，树节点文字区、对象栏、表格、编辑器、图面、弹窗、日志、菜单及空白主区均以实色铺满。原生标题栏由系统绘制。
3. `initialization_script` 只注入枚举主题、材质候选、缩放和主题序号。首份本地样式在正文前生效，系统媒体查询兜底。隐藏期间完成字体、首屏布局、CSS 底色和主题序号核对，渲染两帧后发 `frame_ready`。宿主复核最新主题再显示，旧序号丢弃。若隐藏态帧被抑制，用原生同色遮挡下的首次合成回执，超时显示同主题原生诊断并记失败。冷启计时不停。逐帧验零白闪、零错误主题帧。
4. 系统主题、对比度、会话、透明度、节能策略改变时先以同主题实色覆盖，再同步更新原生、WebView 和 CSS，按最新序号确认后揭开允许区域。Win10、早期 Win11、远程、透明关闭、效果不可用、检测未知均同布局纯色，强制颜色最高优先。初始化失败隐藏重建纯色壳，复用 L2、保留编辑态，禁止重跑。记录条件、请求、可观察结果及原因。构建成功或 API 返回成功不足以证明材质可见。满足条件却无 Mica 按 §8 失败处理。
5. 原生非客户区系统按钮、边角、顶部缩放和系统菜单优先，只有标题空白区拖窗。保留系统双击最大化/还原、最大化下拖还原、Win+方向键、拖边 Snap、悬停最大化布局及任务栏避让。客户端不伪造标题、不全窗拦鼠标、不自制系统按钮。分隔拖动捕获只在命中区按下至释放/失焦，不能盖住系统边缘。
6. 逐屏 DPI 感知。100/125/150/200% 对应默认行 28/35/42/56 设备像素，布局仅存 CSS px。切屏采用系统建议窗口矩形，限制在目标工作区，移除屏幕后回主屏。一次重算视口、列宽、字体和画布后备像素，按行 ID 与行内偏移还原焦点，不二次乘比例。双屏交界、负坐标、最大化四边、自动隐藏任务栏和鼠标/键盘命中均实测。

### 2.2 令牌与视觉语法

以下为唯一基础值。明暗遵循系统，强制色沿用系统色对。高对比时禁背景图、阴影和透明。所有图例同表格提供文字与线型。常规文字对底 ≥4.5:1，必要控件边界和焦点 ≥3:1，系统强制色尊重用户配色。

```css
:root {
  --font-ui:"Segoe UI Variable Text","Segoe UI","Microsoft YaHei UI","Microsoft YaHei","Noto Sans CJK SC","Segoe UI Symbol",sans-serif;
  --font-science:"Segoe UI","Cambria Math","Segoe UI Symbol","Microsoft YaHei UI",sans-serif;
  --font-num:Consolas,"Cascadia Mono","Segoe UI","Cambria Math","Microsoft YaHei UI",monospace;
  --body:13px; --label:14px; --heading:16px; --leading:20px; --weight:400; --emphasis:600;
  --row:28px; --header:32px; --hit:28px; --icon:16px; --chip:20px; --radius:4px;
  --s1:4px; --s2:8px; --s3:12px; --s4:16px; --rule:1px; --ring:2px; --offset:2px;
  color-scheme:light;
  --shell:#f3f3f3; --surface:#ffffff; --raised:#ffffff; --header-bg:#f2f5f8;
  --fg:#18212b; --muted:#495868; --disabled:#616974; --line:#d4dbe2; --edge:#727d89;
  --accent:#005a9e; --on-accent:#ffffff; --hover:#edf3f8; --pressed:#c9deef;
  --selection:#dceeff; --on-selection:#102f4b; --focus:#0057ac;
  --ok:#146534; --warn:#844600; --error:#ac1d26; --info:#005a9e;
  --axis:#354454; --grid:#dce2e8; --exp:#191919; --sim:#005caa; --dense:#854694;
  --shadow:0 4px 16px #0002; --motion:100ms;
}
:root[data-theme="dark"] {
  color-scheme:dark;
  --shell:#202020; --surface:#24272b; --raised:#303439; --header-bg:#2c3036;
  --fg:#f5f7fa; --muted:#c1cad4; --disabled:#a3aab3; --line:#454b54; --edge:#939eaa;
  --accent:#83ceff; --on-accent:#082335; --hover:#343e49; --pressed:#39526c;
  --selection:#194568; --on-selection:#ffffff; --focus:#9edcff;
  --ok:#84df9b; --warn:#ffd086; --error:#ff9c9c; --info:#83ceff;
  --axis:#d5dfec; --grid:#46505b; --exp:#fafafa; --sim:#83ceff; --dense:#e7adff;
  --shadow:0 4px 16px #0006;
}
@media (forced-colors:active) {
  :root, :root[data-theme] {
    color-scheme:light dark; forced-color-adjust:auto;
    --shell:Canvas; --surface:Canvas; --raised:Canvas; --header-bg:ButtonFace;
    --fg:CanvasText; --muted:CanvasText; --disabled:GrayText; --line:CanvasText; --edge:ButtonText;
    --accent:Highlight; --on-accent:HighlightText; --hover:ButtonFace; --pressed:Highlight;
    --selection:Highlight; --on-selection:HighlightText; --focus:Highlight;
    --ok:CanvasText; --warn:CanvasText; --error:CanvasText; --info:LinkText;
    --axis:CanvasText; --grid:GrayText; --exp:CanvasText; --sim:LinkText; --dense:CanvasText;
    --shadow:none; --motion:0ms;
  }
}
@media (prefers-reduced-motion:reduce) { :root { --motion:0ms } }
body { margin:0; font:var(--weight) var(--body)/var(--leading) var(--font-ui); color:var(--fg) }
.numeric { font-family:var(--font-num); font-variant-numeric:tabular-nums lining-nums; text-align:right; white-space:nowrap }
.science { font-family:var(--font-science); font-variant-numeric:tabular-nums }
:focus-visible { outline:var(--ring) solid var(--focus); outline-offset:var(--offset) }
[aria-selected="true"]:focus-visible { outline-color:var(--on-selection); outline-offset:-3px }
```

首屏不得依赖在线字体。实体符号按 `CH₃NH₂ / OH* / φ / −1.20e−06 / 1.0×10⁻³ / µs / mol·m⁻³` 验无缺字、截断和错误负号。数字与单位分栏，小数右对齐，缺值 — 附原因，零显示 0。粘贴/复制保留原精度，数值输入显式解析负号和指数，显示舍入不回写。系统文字放大时统一重测行高再虚拟化。禁仅靠色彩标错，成功 ✓、警告 △、失败 !、只读锁、选择勾号均附文字。

## 3. Tauri 2 宿主、Capabilities 与白名单 IPC

### 3.1 信任边界与本机证据

- L1 React 只持展示投影与未提交草稿。Rust 只管窗口生命周期、材质、托盘、原生文件选择、受管 L2 发现/引导、TLS 客户端、SSE 和定型命令。禁止 Rust 写项目/清单、计算科学摘要与缓存键、建第二调度队列、解析机理、探许可、调用求解器或持有槽 Job。关联文件参数只转原生校验路径。WebView 不获文件系统、任意 HTTP、shell、进程、任意 URL、可执行路径或秘密。
- L2 Python 是每物理工作区唯一提交者，锁顺序为工作区 → 名称目录 → 有序项目 → 运行 → 修订/结果。长读固定不可变代和读保护至实际 I/O 结束。暂存、核验、重开、切指针、清理均归 L2。L3 每槽每代只写本次私有暂存。L2 创建时入 Job，持久意图、接收、开始、历史 → case JSON → 批次回执可对账。未知派发 `indeterminate`，禁自动重送。
- 关窗默认退托盘，托盘「显示工作台」「退出前端」仅控制 L1，退出先处理未保存草稿。取消尝试、停止空闲服务、热更新分开，活动中拒绝普通停服/升级。L1 死亡不带走 L2。只允许受管、签名且版本匹配的固定服务入口，禁止 JS 提供命令、参数串或环境。旧写端在 T05c 切换前隔离。
- R-ENV（2026-12-25，`respecth_r_env_report.md`）记录 Win11 25H2 build 26200.10251、普通用户、WebView2 159.0.4402.78、VC++ DLL 14.50.35719.0、CPython 3.13.3、Cantera 3.2.0、h5py 3.16.0、tables 3.11.1。父 Job 下的小探针只证明该环境可创建嵌套 Job。开发机有两套 Node，锁定一套同源 Node/npm 及 MSVC 开发环境，避免宿主 PATH 混用。未将本机探针计为发行资格。
- 只读基根 `G = E:\gaseq-rust\gaseq-rs`。核对 `apps/gaseq-desktop/{Cargo.toml,Cargo.lock,tauri.conf.json,capabilities/default.json,src/main.rs,gen/schemas/desktop-schema.json}` 与 `scripts/verify_win_w1.ps1`。只取版本、Rust 动态建窗、初始化与隔离构建思路。弃用参考的无框窗、全局桥、宽权限、禁打包及直接计算。禁止链接任何 gaseq crate，尤其 `gaseq-backend-cantera`、`gaseq-domain`、`gaseq-thermo-db`。不执行参考脚本。
- `rust-toolchain.toml`、`.local/cargo/bin/cargo.exe` 与 `.local/rustup/toolchains/1.85.0-x86_64-pc-windows-msvc/lib/rustlib/multirust-channel-manifest.toml` 表明有便携工具链，rustc 1.85.0 (4d91de4e4)。普通 PATH 缺 Rust 不代表机器没有。盘面 `.local/cargo/registry/cache` 仅见 47 个文件，未见 Tauri。
- 实际缓存 `G\spikes\w2_ui\cache\cargo\registry\{cache,src}\index.crates.io-1949cf8c6b5b557f`。以下 Tauri 七件及 wry 0.53.5 的 .crate SHA-256 已逐项比对参考锁，tauri 2.8.5 为 `d4d1d3b3dc4c101ac989fd7db77e045cc6d91a25349cd410455cb5c57d510c1c`。另核 `tauri-2.8.5/{Cargo.toml,src/webview/webview_window.rs,src/vibrancy/windows.rs}`、`window-vibrancy-0.6.0/src/windows.rs`、`tauri-build-2.4.1/src/acl.rs`、`tauri-utils-2.7.0/src/{acl/build.rs,config.rs}`、`windows-0.61.3/Cargo.toml`。内置实现丢弃效果调用结果，传递依赖还有早期分支，故必须先判 build。缓存含多个版本，严禁取最新或在 G 下运行 cargo/rustup。下游在授权隔离副本内设私有 CARGO_HOME、RUSTUP_HOME、target、TEMP 和前端缓存，重新生成本产品锁并验证 locked/offline 全闭包。未实编，未断言 CLI、npm、安装工具和全部依赖离线齐备。

### 3.2 配置草案与最小权限

以下仅为 T08.5 Windows 宿主起点。托盘、文件选择及 TLS 均从 Rust 侧进入，窗口插件不授给 JS。原生对话框采用系统文件选择器。TLS 选系统 Schannel 直连，须在发送任何 HTTP 字节前按 §3.3 完成实例证书校验。依赖特性、打包资源和签名均须由隔离构建验证。

`Cargo.toml`

```toml
[workspace]
resolver = "3"

[package]
name = "respecth-desktop-gate"
version = "0.1.0"
edition = "2024"
rust-version = "1.85"

[dependencies]
tauri = { version = "=2.8.5", features = ["custom-protocol", "tray-icon"] }
tauri-runtime = "=2.8.0"
tauri-runtime-wry = "=2.8.1"
tauri-utils = "=2.7.0"
tauri-macros = "=2.4.0"
tauri-codegen = "=2.4.0"
serde = { version = "1", features = ["derive"] }
serde_json = "1"
sha2 = "=0.10.9"
uuid = { version = "1", features = ["v4"] }

[target.'cfg(windows)'.dependencies]
windows = { version = "=0.61.3", features = [
  "Win32_Foundation", "Win32_Graphics_Dwm", "Win32_System_Com",
  "Win32_UI_Shell", "Win32_UI_WindowsAndMessaging",
  "Win32_Security_Authorization", "Win32_Security_Cryptography",
  "Win32_Security_Authentication_Identity", "Win32_Security_Credentials"
] }

[build-dependencies]
tauri-build = { version = "=2.4.1", default-features = false, features = ["config-json"] }
```

`sha2` 只用于实例证书及分发完整性。无直接 `window-vibrancy`。参考锁含 webview2-com 0.38.2、tray-icon 0.21.3，实包需交自己的依赖树。`tauri.conf.json` 采用预构建静态产物，受管 Python 与离线前置安装物按 §8 单独封装并配对验签。

```json
{
  "productName": "ReSpecTh Gate",
  "version": "0.1.0",
  "identifier": "org.pyteck.respecth.gate",
  "build": { "frontendDist": "../dist" },
  "app": {
    "windows": [],
    "withGlobalTauri": false,
    "security": {
      "capabilities": ["default"],
      "csp": "default-src 'none'; script-src 'self'; style-src 'self'; style-src-attr 'unsafe-inline'; img-src 'self' data:; font-src 'self'; worker-src 'self'; connect-src ipc: http://ipc.localhost; object-src 'none'; frame-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"
    }
  },
  "bundle": {
    "active": true,
    "targets": ["nsis"],
    "windows": {
      "nsis": { "installMode": "currentUser" },
      "webviewInstallMode": { "type": "offlineInstaller", "silent": true }
    }
  }
}
```

`style-src-attr` 限应用计算的虚拟行几何，禁止外部值注入样式。只载本地打包入口，原生拒绝外部导航、新窗口、远程内容和任意文件拖放，生产禁开发服务器/调试器。关闭不需要的动态授权。参照[官方 capabilities](https://v2.tauri.app/security/capabilities/) 和[离线安装方式](https://v2.tauri.app/distribute/windows-installer/)。`capabilities/default.json` 只给唯一 main 本地窗口的单一 WebView。

```json
{
  "identifier": "default",
  "description": "ReSpecTh local gate window only",
  "local": true,
  "windows": ["main"],
  "permissions": [
    "core:event:allow-listen", "core:event:allow-unlisten",
    "allow-frame-ready", "allow-choose-resource", "allow-connect-workspace",
    "allow-workspace-snapshot", "allow-watch-events", "allow-ack-events",
    "allow-scope-page", "allow-apply-draft", "allow-check-plan", "allow-plan-page",
    "allow-start-run", "allow-cancel-attempt", "allow-skip-task",
    "allow-save-project", "allow-open-result", "allow-result-slice",
    "allow-score-result", "allow-redraw-result", "allow-compare-results"
  ]
}
```

`build.rs` 用 `tauri_build::try_build(tauri_build::Attributes::new().app_manifest(tauri_build::AppManifest::new().commands(COMMANDS)))`，失败中止。`COMMANDS` 必须完整列出该阶段注册命令（snake_case），与 `generate_handler!`、生成的 `allow-` 加连字符名和上表集合做双向差集测试。仅写 capability 无法限制默认开放的应用命令。未接线命令从三处同时剔除并将有关 Gate 格记 HOLD。后卡按 §3.4 增量显式加入。无 `core:default`、emit、窗口控制、脚本、文件、shell、URL 或通配授权。每次再验调用窗口及本地来源，拒未知字段、超限数组、跨会话句柄、重复 JSON 键。事件定向发送给 main。

### 3.3 发现、鉴权和信封（现）

1. `workspace_identity.py:64–108,162–220,242–290`。Windows 固定本地 NTFS，私有 `%LOCALAPPDATA%\PyTeCK-L2` 下 `workspaces` 的直接子目录。拒网络、同步、重解析逃逸、权限异常、未绑定副本和嵌套。L2 按卷/目录真实身份和机器绑定认定工作区。发现索引为十进制 `st_dev:st_ino` ASCII 的 SHA-256，由受管入口给出或按已验同构身份解析，禁按路径猜测。Rust 不创建绑定、不读写业务日志。
2. `workspace_service.py:260–292`、`workspace_client.py:71–101`。只读私有 `discovery/<key>.json`，恰含 `protocol=1, workspace_id, instance_id, port, pid, process_start, cert_pin`。两个 ID 各 32 小写 hex，端口 1–65535，pin 64 小写 hex。核对 PID 与出生时间和文件所有者/ACL，不能据此抢锁。凭据只由宿主读取 `secrets/<key>/<instance_id>/ticket.json` 的 `token`（64 个 URL 安全字符）。发现变化、过期、退出或换端口即销毁旧连接和内存凭据，重新发现。实例间不继承流。秘密不进 JS、事件、URL、命令行、剪贴板、诊断、崩溃附件或项目。
3. 只直连 `https://127.0.0.1:<port>`，TLS ≥1.2。每连接验证握手、当前实例叶证书 DER 的 SHA-256 固定值、有效期及 IP SAN，私有实例 pin 为限定信任依据，禁全局改信任或无条件接受自签名。参考[系统证书验证流程](https://learn.microsoft.com/en-us/windows/win32/secauthn/manually-validating-schannel-credentials)。确认后才发 Bearer。探活、RPC、续流和重试均禁止代理、PAC、环境代理、重定向、降级与端口扫描。连不上就只读诊断，不改防火墙、杀软和环境。
4. `workspace_service.py:30–32,65–108,156–211`。HTTP/1.1 每请求唯一 `Host: 127.0.0.1:<port>`、`Authorization: Bearer …`、`X-Workspace-ID`、`X-Instance-ID`，后两项同发现和信封。无 Origin（含 null 也禁）、Cookie、Expect、Transfer-Encoding、表单或 CORS。POST 仅 `/v1/rpc`，唯一 Content-Type 为 `application/json` 或 `application/json; charset=utf-8`，唯一十进制 Content-Length 1–7 位、值 1–1048576 字节。连接超时设置 5 s，并发上限 16，SSE 上限 8，令牌桶 128、每秒补 64。满连接可直接关闭，不能假定一定收到 429。
5. `workspace_protocol.py:7–24,46–105`。单请求、禁止批量与通知。仅以下四个顶层键与 13 个 params 键，未用显式 null，`payload` 永远为对象。拒 NaN、Infinity、溢出、重复键和额外字段。以下是完整只读示例，ID 为示意。

```json
{
  "jsonrpc": "2.0",
  "method": "workspace.snapshot",
  "id": "req.1",
  "params": {
    "protocol_version": 1,
    "workspace_id": "11111111111111111111111111111111",
    "instance_id": "22222222222222222222222222222222",
    "request_id": "req.1",
    "idempotency_key": null,
    "project_id": null,
    "simulation_id": null,
    "plan_id": null,
    "config_digest": null,
    "expected_revision": null,
    "run_id": null,
    "attempt_id": null,
    "payload": {}
  }
}
```

- `id=request_id`，每传输新建。method、非空标识和幂等键全匹配 `[A-Za-z0-9_.:-]{1,128}`，digest 另限 `[0-9a-f]{64}`。版本精确整数 1。`expected_revision` 可为 null、非负整数或 `r[0-9]{6,}`，布尔无效。计划 SubmitRequest 要非负整数，项目写取原样 logical_revision，严禁 JS 剥 r、补零或猜版本。`edit_seq, task_id, case_id, result_id, generation` 只能按业务约定放 payload。禁止扩顶层。
- 成功 HTTP 200 `{jsonrpc:"2.0",id,result}`，错误 `{jsonrpc:"2.0",id,error:{code,message,data}}`。校验版本、关联 ID、互斥 result/error、HTTP 与符号码一致。鉴权/解析前失败及 GET 错误允许 `id:null`，限本次连接关联。重复、错配或超限不应用。Rust 按 Python 客户端限制接收 JSON ≤1 MiB，SSE 每行同限。业务列表必须分页。
- 读键 null，写键由 L1 在首次明确意图创建，重发不改。`workspace_events.py:120–182` 在工作区库按 `local-user + method + key` 查回执，语义摘要排除 `instance_id,request_id,idempotency_key`。原键同义重放原成功或已落库的 PlanStale、RevisionConflict、AttemptStale，响应换 ID。异义冲突。投影失败可能发生在 SQLite 提交之后，超时或断连标「回执待核」，只许核对原意图，不换键补发。宿主不持久化业务写队列，重开后由 L2 快照/对账恢复。

### 3.4 唯一 invoke 命令表（定）

调用固定 `invoke<T>(name,{input})`。每个 name 一个 Rust handler，一个拒绝额外字段的输入结构，返回 `Result<T,UiFault>`。表中 R/W 表示 POST 读/写，L 表示纯宿主，S 表示 GET。除标「现」行，所有 dotted method、业务 payload 和回执投影均为**拟议对接名**，不是已注册 API。后端提供方先交版本、样例与拒绝测试，差异回修本表后才可使用。不得让 JS 自选 method。各卡只开放本列明确动作。

- 共同入参 `session` 为仅本窗可用的连接引用，Rust 注入实例、工作区、版本和传输 ID。W 加 `intent`（稳定映射至 `idempotency_key`）。仅 `frame_ready, choose_resource, connect_workspace` 不要求已有连接。资源句柄限定用途、窗口、工作区、有效期和原意图，重放需能解析为同一规范引用。路径由原生对话框选择并由 L2 复核。JS 只收句柄和显示名。
- 表记号 P=`project_id`，M=P+`simulation_id`，V=项目 `expected_revision`，D=计划上下文的整数 `expected_revision`，K=M+D+`plan_id+config_digest`，A=`run_id+attempt_id`（校验目标所属项目/模拟），C=payload 内 `result_id+generation`。组合只填一次，未列信封身份填 null。`page` 是绑定查询版本的 `cursor,limit`，首次 cursor=null，每页 ≤256 条且按字节提前截断，页末 `next_cursor=null`。只传稳定引用，发布后读新版本须从首行开始。
- `Draft` 表示选中 RowRef、机理 ID 和受限设置差量，由 L2 还原 RunConfig。超限使用拟议 `draft_part` 暂存，分片绑定 M、D、edit_seq、序号及总数，各片独立键，仅最终 apply 原子登记，过期清理。禁止把路径、整个输入库或可执行命令塞进设置。`PlanHead` 取 RunPlan 元数据、groups/totals、warnings 的安全投影，任务和差异分页。`Attempt` 至少回 plan/run/attempt、有效分区、增命中与阶段。`ResultHead` 见 §6。所有写成功须返回对象身份、版本及可核回执。长操作返回受理与跟踪身份，不把受理视作完成。

| 阶段 | TS → Rust | 通道与唯一目标 | 入参（公共项略） → 返回 |
|---|---|---|---|
| 08.5 | `frame_ready` | L | 主题序号、首屏就绪 → 显示确认 |
| 08.5 | `choose_resource` | L | 用途枚举、单/多选 → 句柄列表或取消。切片仅工作区、结果包/目录及保存目的，后卡才增用途 |
| 08.5 | `connect_workspace` | L + 现 R `workspace.snapshot` | 已选工作区句柄 → session、脱敏工作区身份、Snapshot。只读结果可使用本地隔离会话 |
| 08.5 | `workspace_snapshot` | 现 R `workspace.snapshot` | 空 → `{workspace_id,state,last_event_seq}` |
| 08.5 | `watch_events` | 现 S `/v1/events` | 已应用水位或停止 → 订阅代号，替换旧流。停止仅关闭本窗流 |
| 08.5 | `ack_events` | L | 订阅代号、连续落入 UI 的 seq → 已确认水位，不改 L2 |
| 08.5 | `scope_page` | R `scope.page` | M、范围版本、父节点 ID、page → ScopeNode 与行页、总数 |
| 08.5 条件 | `draft_part` | W `draft.part` | M+D、edit_seq、分片 → 暂存引用。仅超限路径需增该权限，见下 |
| 08.5 | `apply_draft` | W `draft.apply` | M+D、edit_seq、Draft 或完整分片引用 → 已登记代和有效版本 |
| 08.5 | `check_plan` | W `plan.check` | M+D、edit_seq、force、目标操作及来源限制 → PlanHead。登记不可变计划，不写求解输出 |
| 08.5 | `plan_page` | R `plan.page` | K、page、任务/差异视图 → PlanTask 或差集页 |
| 08.5 | `start_run` | W `run.start` | K、edit_seq → Attempt。新 run/attempt 输入为 null |
| 08.5 | `cancel_attempt` | W `attempt.cancel` | A、空 payload → 取消意图回执，待独立终态 |
| 08.5 | `skip_task` | W `attempt.skip` | A、task_id、case_id → 跳过意图回执。L2 核活动槽代 |
| 08.5 | `save_project` | W `project.save` | P+V、草稿版本、attachment_additions、confirmed_removed → 新逻辑修订、附件差集、清理告警 |
| 08.5 | `open_result` | W `result.open` | 选择句柄 → 隔离登记 ResultHead。只写会话副本，绝不写来源或自动附加 |
| 08.5 | `result_slice` | R `result.slice` | C、系列、轴、范围、像素宽、page → 数值页 |
| 08.5 | `score_result` | W `result.score` | C、评分设置引用 → 工作副本派生回执 |
| 08.5 | `redraw_result` | W `result.redraw` | C、图设置及格式 → 工作副本图与坐标清单 |
| 08.5 | `compare_results` | R `result.compare` | C、另一 C 或冻结计划引用、page → 双向差集/共同集合诊断 |
| 09 | `create_project` / `open_project` | W `project.create` / R `project.open` | 新名称且 P,V=null / P、指定修订 → 项目投影 |
| 09 | `rename_project` / `restore_project` | W `project.rename` / W `project.restore` | P+V、新名 / P+V、源修订 → 新逻辑版本 |
| 09 | `save_as_project` / `export_project` | W `project.save_as` / W `project.export` | P+V、附件范围、新名称或目的句柄 → 新项目或归档清单 |
| 09 | `import_project` / `import_inputs` | W `project.import` / W `inputs.import` | 新建空前提、包句柄 / P+V、输入句柄 → 新项目或库版本 |
| 09 | `create_simulation` / `copy_simulation` | W `simulation.create` / W `simulation.copy` | P+V、名称 / M+V、新名 → 新模拟草稿 |
| 09 | `import_simulation` / `export_simulation` | W `simulation.import` / W `simulation.export` | P+V、包句柄 / M+V、目的句柄 → 新模拟或包清单 |
| 09 | `load_settings` / `save_settings` | R `settings.inspect` / W `settings.export` | M、句柄 → 待映射差异 / M+D、目的句柄 → 清单。应用仍经 apply_draft |
| 09 | `export_config` / `export_plan` | W `config.export` / W `plan.export` | M+D、已应用代 / K，均加目的句柄 → 有效 YAML 或计划明细 |
| 09 | `resume_run` / `retry_failed` | W `run.resume` / W `run.retry_failed` | K+A、edit_seq、确认的待完成/失败 task_id 集引用 → 新尝试，A 为来源 |
| 09 | `recompute_run` | W `run.recompute` | K、edit_seq、确认的来源引用，须 force 计划 → 新批次 |
| 09 | `result_page` / `export_result` | R `result.page` / W `result.export` | 来源筛选、page / C、包类型及目的句柄 → 结果页或单包清单 |
| 09 | `attach_result` / `remove_attachment` | W `project.attach` / W `project.detach` | P+V、C 或明确附件 ID、确认差集 → 保存事务回执。未确认只改本地待存差量 |
| 09 | `simulation_from_result` | W `simulation.from_result` | P+V、C、新名 → 新草稿，无自动执行 |
| 09 | `inspect_analysis` / `analyze_result` | R `analysis.inspect` / W `analysis.run` | C、目标与模式 → 所需历史和成本 / C、已确认分析计划引用 → 受控分析尝试。重建另走 K 提交 |
| 09 | `export_comparison` | W `analysis.export_comparison` | C 列表、mode、species、quantity、rop_metric、limit、columns、目的句柄 → 专用清单 |
| 09 | `message_page` / `read_log` | R `message.page` / R `log.read` | 对象阶段过滤、page / log_ref、page → 脱敏事件或日志片段 |
| 09 | `export_diagnostics` / `clean_session` | W `diagnostics.export` / W `session.cleanup` | 对象引用、目的句柄 / 已确认无引用的会话清单 → 导出或清理回执 |
| 09 | `stop_idle_service` | W `workspace.stop_idle` | 空 → 只在空闲时持久回执后停服 |
| 11 | `grid_preview` | R `grid.preview` | M+D、edit_seq、机理范围、草案引用 → §7.1 审计页，不能提交 |
| 12b | `solver_matrix` / `solver_discover` | R `solver.matrix` / R `solver.discover` | 后端、版本、模型、输入类型 / 自动或安装句柄 → 资格格或候选 |
| 12b | `solver_bind` / `solver_probe` | W `solver.bind` / W `solver.probe` | 本机安装句柄、版本 / 已绑定候选 → 本机引用或环境报告 |
| 12b | `solver_preview` / `solver_validate` | W `solver.preview` / W `solver.validate` | M+D、edit_seq、候选 / K、edit_seq、单独许可确认引用 → 隔离输入预览或最小验证尝试 |

切片优先使用服务端已登记输入和紧凑选择差量。配置草案默认不开放 `draft_part`。若切片夹具超限，先由 T05c 落实分片协议，在注册表和 AppManifest 增 `draft_part`、能力表增 `allow-draft-part` 后复测，不可截断。多命令同格按斜线顺序一对一。T09 前的负例可经同核心 CLI 和测试驱动执行，不向切片授予整套生产命令。

**切片最小对接样例（拟，G1–G3 关闭前禁启用）**　以下用 TS 明确表内业务参数落点。标识、版本和键仍按 §3.3 注入，禁止将整份 SubmitRequest 二次嵌套。服务先把不可信输入按已登记目录及对应身份重新解析。分页结构限制内层 children，不随节点递归发送整棵树。

```ts
type PlanKeys = {
  project_id: Id, simulation_id: Id, expected_revision: number,
  plan_id: Id, config_digest: string
}
type StartInput = PlanKeys & {session: Id, intent: Id, edit_seq: number}
type AttemptInput = {session: Id, intent: Id, run_id: Id, attempt_id: Id}
type SkipInput = AttemptInput & {task_id: Id, case_id: Id}
type Page<T> = {items: readonly T[], next_cursor: string | null}
type ResultRef = {result_id: Id, generation: string | number}
type GateCaps = {can_view:boolean, can_score:boolean, can_plot:boolean,
  can_analyze:boolean, can_rerun:boolean}
```

| 意图 | 拟 payload（只列对象内部） | 必须验证 |
|---|---|---|
| 应用 / 检查 | `{edit_seq,draft}` 或 `{edit_seq,parts_ref}` / `{edit_seq,force,operation,source_ref}` | 两种应用互斥。检查的 operation 限 start/resume/retry_failed/recompute，初次 source_ref=null。登记时复核 D 与最新代 |
| 启动 / 取消 / 跳过 | `{edit_seq}` / `{}` / `{task_id,case_id}` | 启动把 K、键及 edit_seq 交给计划事务。控制从 A 校验所属模拟、尝试及活动项，不绑定 B 的修订。skip 不接受槽号指令 |
| 保存 | `{draft_ref,attachment_additions,confirmed_removed}` | 草稿可无计划。附件按已登记快照引用处理。目标版本不可空。零提交不得借用旧输出 |
| 打开 / 数值页 | `{resource_ref}` / `{result_id,generation,series_ids,axis,range,pixel_width,cursor,limit}` | 句柄限用户所选用途。范围、宽度、代次和游标由服务复核，包内路径绝不用于执行 |

T08.5 只打开预置工作区内的测试项目，首份 snapshot.state 必须提供可验证的当前项目及逻辑修订、至少两模拟各自已登记代和计划版本、输入/树索引引用、活动尝试与阶段摘要、已固定结果代、附件摘要、权限与待对账回执引用。详情分页，任何缺项明确显示不可用。G1–G3 要交上述字段的最终 schema、原始请求/响应金样和拒绝样例。事件没有增量字段时由快照刷新，不能由固定测试值补齐 UI。

### 3.5 Rust → Frontend typed Event（定）

`GET /v1/events` 无请求体。固定使用 `Last-Event-ID: <连续水位>`，现服务也接受查询 `last_event_seq`，各 1–19 位十进制，双给须同值，缺失 409。HTTP 200 `text/event-stream` 才开始读。`workspace_service.py:213–257` 中只有以下数据帧、重置帧和注释心跳，禁止假设有服务端 ready/done 事件。

```ts
type Id = string
type Cursor = string // 宿主将线上整数无损转十进制字符串，比较用 BigInt
type NilId = Id | null
type StreamRef = { workspace_id: Id, epoch: Id }
type JournalEvent = {
  seq: Cursor, workspace_id: Id, timestamp_utc: string, code: string, phase: string,
  severity: string, reason: string | null, retryable: boolean, case_id: NilId,
  field: string | null, log_ref: string | null, project_id: NilId,
  simulation_id: NilId, plan_id: NilId, run_id: NilId, attempt_id: NilId
}
type UiFault = { status: number | null, rpc: number | null, code: string,
  phase: string, retryable: boolean, differences: readonly unknown[], request_id: NilId }
type Snapshot = { workspace_id: Id, state: Readonly<Record<string,unknown>>, last_event_seq: Cursor }
```

| 定向事件名 | 载荷（L1 类型） | 来源与唯一处理 |
|---|---|---|
| `l2-workspace` | `StreamRef & {item:JournalEvent}` | SSE `id: seq`、`event: workspace`、`data: JSON`，空行结束。验证 id 与数据整数、工作区、epoch 后按 §4 投影 |
| `l2-reset` | `StreamRef & {reason:"snapshot-required" ǀ "gap" ǀ "overflow" ǀ "invalid"}` | SSE `event: snapshot-required` 加 `data: {}` 或 GET 409、宿主发现缺口/坏帧/溢出。立即禁写 |
| `l2-link` | `StreamRef & {state:"opening" ǀ "streaming" ǀ "lost" ǀ "closed", fault:UiFault ǀ null}` | 宿主连接生命周期。`: heartbeat` 只刷新活性，不能推进水位。streaming 不等同追平 |
| `host-theme` | `{epoch:Id,theme:"light" ǀ "dark" ǀ "hc",material:"solid" ǀ "mica",reason:string,scale:number}` | 原生主题/条件/DPI 变化，按 §2 与 frame_ready 对应 |
| `host-activate` | `{kind:"show" ǀ "open-result",resource:NilId}` | 托盘/已批准文件入口，只聚焦或进入只读打开流程，不含路径 |

表内 `ǀ` 表示 TS 联合。线上 `seq,last_event_seq` 仍是整数。其他大整数同样禁止 JS 浮点舍入。`Transaction.emit` 未做强类型保证，Rust 在边界验证和脱敏，未知 code 可显示为文本，未知状态不得猜成功。事件只作日志和失效提示，RPC 结果通过 Promise 返回，禁另发重复的成功通知。

### 3.6 错误分派（现码，定动作）

`workspace_protocol.py:16–43` 的 `error.code` 为整数，`error.message` 和 `error.data.code` 为符号，data 基础字段 `phase,retryable,differences`，其余按实际存在展示。传输异常用本地错误域、status/rpc=null，不伪造 RPC 状态。所有写失败保留草稿、错误对象及原意图。

| HTTP / RPC / 符号 | 当场动作 | 允许恢复 |
|---|---|---|
| 401 / -32001 Unauthorized | 熄灭写权限，闭流，清内存凭据 | 重读发现并验 pin 一次，重新快照。仍失败停在认证诊断 |
| 403 / -32003 Forbidden | 中止本会话，隔离来源、目标或权限错误 | 明确重新选择可信工作区再连接，禁止降级和自动重发 |
| 409 / -32010 PlanStale | 只撤销所涉 B 检查与确认，展开 differences，零新增提交 | 重取服务代、应用、检查、显式确认新意图。A 不变 |
| 409 / -32011 RevisionConflict | 锁冲突对象写入口，显示期望/实际修订和附件差集 | 重新加载并手动合并或另存，不盲改 expected_revision |
| 409 / -32013 AttemptStale | 冻结旧取消/跳过按钮并刷新队列 | 显示原目标已失效，绝不把请求转到新尝试 |
| 409 / -32012 IdempotencyConflict | 停止重发，隔离该意图，核对方法、原回执和语义差异 | 查明后才允许重新明确发起，禁止自动换键 |
| 409 / -32014 SnapshotRequired | 停流、禁写、废弃无效游标 | §4.3 一致快照后续流，禁止从猜测的下一项开始 |
| 423 / -32023 WorkspaceLocked | 打开只读诊断，展示工作区占用 | 有界重新发现原服务，接入或等待。不删锁、不杀进程 |
| 429 / -32029 Busy | 保留表与意图，显示限流，合并读请求 | 仅 retryable 时按 250/500/1000 ms 加抖动最多三次，写须同键同义且仍适用，否则先对账 |
| 400 / -32600 InvalidRequest，400 / -32700 ParseError | 标记输入或协议错误，停止发送 | 修复结构、版本、大小或编码后重新校验 |
| 404 / -32601 MethodNotFound | 禁用该功能并标服务版本不匹配 | 等待对应接口，不试探别名 |
| 500 / -32603 InternalError，503 / -32053 ServiceUnavailable | 保留首因，未知提交状态禁重复操作 | 500 交诊断，503 重发现并核对持久回执，按 retryable 有界恢复 |

### 3.7 后端前置缺口（建议在 T05c/T07/T08 补齐）

以下按本次源码定位，属于开工前接口核对清单。§7 的后卡扩展不作为 T08.5 前置。禁止用模拟成功回执填空。

| 编号与归属 | 模块及行号 | 缺口、关闭条件 |
|---|---|---|
| G1 T05c | `workspace_service.py:263–270,297–324,358–375`，`plan_service.py:418–432,439–470,473–528` | 默认入口未注入业务 Method，仅内置 workspace.snapshot。PlanService 草稿、计划、受理集合和回执在内存。提供真实注册表、严格 payload、Edit/Plan/Attempt 的持久同事务接线、重启对账和活动停服拒绝。不能把进程内 submit 当派发证明 |
| G2 T05c | `workspace_events.py:16–26,107–118,144–163,184–204`，`workspace_service.py:245–255` | state 未定义业务 schema，事件身份取请求，新分配 ID 可能为空。无 task_id、槽代、进度、结果代、因果引用或增量状态。补版本化投影、分配后身份、首因和定位、可查询回执与连续补流证据。当前 128 是查询批量，无有限保留窗口声明 |
| G3 T05c | `workspace_protocol.py:10–15,85–105`，`workspace_client.py:119–124,155–177`，`plan_service.py:97–105,159–185`，`scope_selector.py:73–116` | 请求和客户端读有限额，整计划、树、快照无保证小于限额。补紧凑快照、稳定版本分页、超限编辑协议、输入句柄映射。只投影安全字段，禁外泄路径与 runtime。验证万行无丢尾 |
| G4 T05c | `workspace_service.py:42–62,281–291,315–324,374–375`，`scope_selector.py:10–15` | 证书生成依赖 PATH 中 openssl，23 h 到期入口退出。补受管签名依赖及长批次安全轮换。非 PlanConflict 的 SelectorMismatch/ValueError 需结构化映射，保留字段、对象、首因、差异与可重试性，避免笼统 500 |
| G5 T07 + T05c | `project_repository.py:24,353–370,502–512,780,937–946`，`plan_service.py:108–123,404–414,439–454,520–523` | 项目 v2 逻辑修订为 r 串，底层可省期望值。计划为非负整数。明确 v3 项目/模拟版本域、二者绑定与失效规则，存量写在 L2 强制比较，改名也验。提供多模拟隔离、草稿/附件差量、导入导出和冲突样例 |
| G6 T07 | `workspace_identity.py:162–195,281–290`，`plan_inputs.py:185–206` | 活动根与准备临时目录不能证明独占短 ASCII 全路径。提供受控 scratch 分配、权限/空间/长度及归档边界回执。无可用根只禁算 |
| G7 T08 | `result_access.py:7–36`，`analysis_reconstruction.py:14–35` | 现入口限项目内目录，部分分支直接返回原目录。轨迹重建能调用 simulate_case。补包隔离、清单校验、五能力、固定代读保护、零探测后处理工作副本及另行确认的重建路径 |
| G8 T08 | `reporting.py:260–318,784–803,813–841`，`analysis_comparison.py:47–65,130–145` | 补只读数值切片、稳定系列与目标映射、变换/失败金样和独立清单。旧图清理须隔离。图例按系列身份去重（禁止按显示文字折叠），替换 L314–318 的 labels 字典，覆盖同名异源、不同仪器与重复加入。未知误差不得当零。候选与重绘须复核整个并集，free 也不得绕过判据与单位门 |
| G8-P T08 / T09 出版增强 | `reporting.py` 调研快照保存区 L812–826，现盘见 §6.2.5 | T08 锁定完整系列、误差、状态、来源和图定义契约。T09 接固定版心、分刊检查、TIFF/EPS、字体与全图图例，交实物及重放证据。缺能力的出版选项标「未就绪」，禁用对应输出。切片仍验现有重绘，禁止拿截图代交期刊图 |

## 4. 隔离目录、React + TypeScript 组件与状态机

### 4.1 下游目录规划（本卡不创建）

```text
desktop/
  gate/                         T08.5 独立包、锁文件、dist、安装试包定义
    src-tauri/                  Cargo.toml、build.rs、能力、配置、src/
      src/                      main、window、tray、dialog、discovery、tls、rpc、sse、commands
    src/
      bridge/                   白名单、DTO 解码、订阅生命周期、错误映射
      state/                    reducer、意图、编辑代、回执、事件水位
      shell/                    原生主题握手、三槽栏、工作区框架、队列
      scope/                    索引 worker、树、虚拟表、键盘
      review/                   切片结果、预览、保存摘要、首因
      slots/                    仅类型声明，不加载 T11/T12b
    fixtures/                   驱动、断言、输入清单，证据另落授权测试根
  workbench/                    T09 经 Gate 后迁入已验模块，独立产品标识
    src/projects/               开始页、完整目录、设置/模拟/项目归档、多模拟
    src/results/                完整库、比较、分析与消息导航
    src/extensions/grid/        T11
    src/extensions/solvers/     T12b
```

切片不改 Python 包、旧 UI 或全局开发环境。Gate 后封存原型源码及锁摘要，生产从验收版本迁入，保留同一套 DTO/状态机的契约回放。禁止维护两份可漂移的业务协议。测试命令、故障注入和计时探针不得出现在发行权限表。

### 4.2 组件、Props 与单向数据流

```text
AppRoot
 ├─ HostThemeBoundary
 └─ WorkspaceShell
     ├─ ObjectStrip → ProjectSlot / DraftSlotB / AttemptSlotA / ResultSlotC
     ├─ ProjectRail → Library / SimulationTree → ScopeTree / ResultSources / Messages
     ├─ EditorDeck → ScopeGrid / SettingsForm / PlanReview / ResultReview → NumericPlot
     │                           └─ GridSlot / SolverSlot（后卡）
     ├─ QueueDock → AttemptRows / PhaseStrip / CauseDrawer
     └─ DialogLayer → PastePreview / PlanConfirm / SaveSummary / ConflictReview / ImageExport
```

| 组件 | 只读 Props | 唯一输出意图 |
|---|---|---|
| WorkspaceShell / ObjectStrip | `project, draftB, attemptA, resultC, connection, writeGate, dirtyParts` | 带目标引用的导航、保存、确认、取消，禁止读全局 current 来猜对象 |
| ScopeTree / ScopeGrid | `nodes, rowKeys, visibleIds, selected, counts, anchor, focus, edit_seq, issues` | `toggleRows, selectFiltered, changeFilter, focusCell, stagePaste, editField` |
| SettingsForm / PlanReview | `simulation_id, draft, applied, planHead, diff, confirmed, blocks` | `apply, discard, check, confirm, start`，start 必须携确认时所见元组 |
| ResultReview / NumericPlot | `source, generation, capabilities, series, axes, gaps, sampling, comparison, plotDefinition, viewport, candidates, maximized` | `requestSlice, inspectTarget, compare, derive, exportCopy, switchMode, addGroups, maximizePlot, restorePlot, openImageExport`，全为本地意图。出版确认复用拟议 redraw_result，扩展参数先过 G8-P，禁止新增隐式命令 |
| QueueDock / CauseDrawer | `attempts, stages, firstCause, affected, log_ref, cursor, live` | `locate, inspectLog, cancelTarget, skipTarget, retryStage` |
| DialogLayer | `kind, ownerRef, frozenInputs, changeSummary, returnFocus, pending` | 确认一次或关闭还焦。背景 inert，焦点留在弹窗，默认焦点给返回按钮 |

Props 深只读，集合键一律含工作区及对应对象身份。UI 意图 → 单一 reducer 先判本地前提并产生不可变效果描述 → bridge 校验和 invoke → Rust 二次限权 → L2 → 解码的回执或事件 → reducer 按身份/代次合并 → selector 派生展示。订阅先安装监听再开流，销毁解订阅并废弃旧 epoch。重渲染、挂载重放、重连和焦点变化不能触发提交。RPC 回执和 SSE 可颠倒，统一按身份合并，迟到的成功回执仍入对应账目，不反向覆盖当前草稿。

### 4.3 两条独立状态机

**快改防线**　每个 `workspace_id/project_id/simulation_id` 各存 `edit_seq, appliedSeq, checked, confirmed, pendingText, saving, inFlight`。除 edit_seq 外均为本地状态，绝不扩展信封。起点取服务登记代，跨窗口并发必须服务裁定，不能拿时间戳作序号。

| 当前动作 | 原子变更与下一步 |
|---|---|
| 科学输入首次变化及每次后续变化 | 同一输入事件内先 ++edit_seq、清 checked/confirmed，标待应用，随后才调度异步工作。包括键入未解析文本、撤销、取消勾选、覆盖、文件/版本/映射和后端变化。批量粘贴按一次事务增代。即使内容改回也不复用旧确认 |
| 放弃或应用 | Esc 还原编辑前值，已增代不倒退，重新登记和检查。应用先本地校验，再按模拟单通道递增提交，前一代未决不乱序写，可合并尚未发送的中间代。服务成功仅推进对应 appliedSeq。过期回执入账，若比本地落后仍待应用 |
| 检查 | 仅当前代已应用、无待处理文本、版本一致且写门已开。捕获身份、代、版本、force 和本次检查编号。回包五者均相同才显示，过期响应只计丢弃。后端验证失败定位并禁确认。空范围显示零并禁启动 |
| 确认 | 展示输入/运行时身份、分区、依赖、差集、强制重算成本与目标。明确点击后锁定 `(工作区,项目,模拟,edit_seq,plan_id,config_digest,expected_revision,操作,来源)`。改变操作或来源也须重检。已检查不等于已确认 |
| 运行 | 在处理点击和发送前两次校验写门、身份、checked=confirmed、edit_seq=appliedSeq、无未应用/未决变更，禁止双击重入。继续、仅失败重试、全部重算各有独立确认。未满足前提时传输次数为 0。服务只知道已登记代 |
| 已接受或冲突 | 接受先于下一编辑则 A 固定，后改只作用新 B。原键重发找原批次，新键重放已消费计划或服务已见更新代的旧计划为 409 PlanStale。仅版本冲突为 409 RevisionConflict。只有 Q→H 可记录 `cache_hits_added` 收缩，其他身份/证据漂移回查差异 |
| 非科学变化 | 筛选、排序、展示单位、查看 C 不动检查。图和评分设置单独记脏和派生摘要，`plan_service.py:213–219` 从摘要排除 figure/scoring 及 solver 内 _backend_runtime，实际运行时身份仍独立验证。待应用科学配置禁导出可运行 YAML，可另存问题草稿 |

**断流补水位**　Rust 只维护有界传输缓冲，L2 持有权威 SQLite，`events.jsonl` 为投影，L1 不直接打开二者。`state` 初值可为空对象，不能据此开启业务写入。

1. `Disconnected → Discovering → Snapshotting`。全程禁写。切换工作区或实例时废弃旧 epoch，读取一致快照 `(state,W=last_event_seq)`，整体替换已提交视图，未发送草稿隔离保留并显示版本冲突。订阅从 W 起，不从 W+1 请求。已有同工作区、同实例连续投影才允许直接续流。
2. `CatchingUp`。先开流缓冲再取一次快照作追平栅栏 F。仅按 `(workspace_id,seq)` 去重，不随实例清零。已应用的重复帧忽略，内容冲突重取快照。连续下一帧才推进。用 F 的 state 原子覆盖 ≤F 的已提交通用状态，日志按序补到 F，缓存 F 之后的事件。若事件只有提示而无完整投影，刷新相关页或快照，不能靠计数自增生成业务状态。
3. `Live`。已证明连续到栅栏、对应视图已绘制、订阅仍有效、无已知缺口/待刷新身份、协议兼容且有权限才恢复写入。按页绑定版本，未可见的页失效重取。宿主窗口最多 512 条或 2 MiB 未确认帧，以先到者为准。UI 每绘制批确认已连续应用水位，禁止按已收到的最大 seq 确认。确认超时、链路失活、空 EOF、断帧或异常立即禁写。连接态不能由最后一次心跳推断业务已追平。
4. `Gap → Replay → Snapshotting`。发现跳号、截断、日志轮换、缓冲溢出先停流、丢弃未确认尾部，以最后可信水位请求日志补发。无可信基线、服务器已指示 snapshot-required、游标超保留、补发仍不连续或同工作区水位回退时，不能跳过序号，重取一致快照再续。持续回退/身份异常隔离并报警。退避有界并提供手动重连。补日志不重放业务命令。
5. 示例为快照 41，收到 42、42、44。只确认 42，冻结写并从 42 补 43、44。若返回 409 则取新快照 47，安装 47 后接 48。旧流迟到的 43 不得盖掉 47。连接丢失允许只读查看已加载页与本地编辑，写、导出、派发和控制全部禁用并说明「等待同步」。

## 5. 四层三态项目树与万行虚拟表

### 5.1 精确行身份与计数

`scope_selector.py:18–96` 的 Python 树由 L2 生成，元组跨桥表示为有序数组，非有限坐标转空并带问题。以下为只读投影，字段沿用源码。节点 id 与原组 ID 分开。

```ts
type RowRef = Readonly<{input_id:string, sha256:string, group_id:string, point_index:number}>
type ScopeNode = Readonly<{
  kind:"xml"|"dataGroup"|"physical"|"row", id:string, label:string,
  children:readonly ScopeNode[], row:RowRef|null, property_ids:readonly string[],
  issues:readonly string[], scan_name:string|null, coordinate_si:number|null,
  fixed_si:readonly (readonly [string,unknown])[]
}>
type CheckState = "unchecked"|"mixed"|"checked"
```

| 层 | 显示与身份 |
|---|---|
| xml | id=experiment.id，label 为文件名，同名补来源短号及摘要。手动与库来源合并，规范路径去重，同内容副本提示，禁止隐式双计 |
| dataGroup | id 为服务生成节点摘要，label 取 group.label 或 group.id。组的原始 group_id 从 RowRef 取得，不用树摘要替代 |
| physical | 按 resolve_condition 后的 scan 与 fixed_conditions 分组。固定项为 temperature、pressure、residence time、volume、排序 composition，去扫描项。显示扫描量和固定 SI 条件，不按格式化文本合并 |
| row | 叶标签为原始零基序号。显示坐标、单位、属性、问题。RowRef 四元组整体作稳定键，不能拿 DOM 下标或单独 node.id。property_ids 来自 series.point_indices。一个行可对应多属性、多仪器和重复观测 |

- 原生 `state` 以节点所有后代 RowRef 集 R 对当前选集 S 求交。空集或无交集 unchecked，非空全中 checked，其余 mixed。父节点点击 unchecked/mixed → 并 R，checked → 减 R，向下覆写、向上按计数重算。空节点不可点。问题行可选并显式标出受阻范围。筛选不改变母集，父勾选若涉及隐藏项先报数量并确认，另给「仅选当前筛选」。展示节点已选/总数、可见数、隐藏已选、问题数，机理单独计数。
- `scope_selector.py:99–171`、`models.py:181–218`。L2 经 selector_from_rows 生成 v2 `{"datasets":[{"path":"…","sha256":"…","groups":{"g1":[0,2]}}],"mechanisms":["m1"]}`。groups 是原序号数组，不叫 point_indices。空数组=空，绝不能转换成 v1 selector=None 的列出范围。拒重复路径/机理/行、越界、缺组和摘要失配，保留未解析明细。前端传目录内已登记引用，L2 才能解析 path。失配时显示沿用冻结输入或显式换版重选。
- 先选行再分组、建链、加密和合并。条件边界输入不随观测裁掉。`cases.py:899–923` 中 target 的 `key,quantity,species,units,group_id,point_indices` 及 scoped 的 `property_id,instrument,coordinate,role` 按原样投影。剖面另有 series_id，重复观测可共用预测。plotting 的 point_indices 为空。前驱缺失给「显式加选 / 改独立初始化 / 保持阻断」，不自动补跑。别名冲突直接阻断。
- `plan_inputs.py:16–28,79–133,209–230` 冻结 XML、机理、热力学、输运及 YAML 递归引用，描述符为 path/sha256/size。L2 脱敏路径并检查依赖变化。`plan_service.py:51–105,117–185,293–315` 保留 `task_id,case_id,model_instance_id,simulation_id,experiment_id,mechanism_id,backend,kind,role,source_rows,anchor_rows,missing_predecessor,predecessor,action,reason,cache_origin,cache_evidence,targets,condition_si,effective_settings`。不能传 _case_json 或原文件字节。
- PlanHead 按 `simulation_id,backend,mechanism_id,experiment_id` 展示 groups 与 totals 的 `selected_rows,observations,dense_coordinates,T,H,F,B,Q`。observations 为各 target.point_indices 长度之和，dense_coordinates 为逐任务 plotting 坐标去重再累加。多机理会重复计选行，顶栏 B 只数全局唯一 RowRef。H 命中、F 保留失败、B 受阻（勿混编辑模拟 B）、Q 新求解。任务按任务 ID 去重，剖面按目标角色拆坐标。差异展示 `added,removed,changed,groups`，与 C 的历史差集分开。

### 5.2 10,000 行渲染约束

- 先装载轻量身份及可筛选字段索引，再按版本分页取详情。Web Worker 维护只读列索引、选中位集、节点范围与祖先计数。筛选只返回顺序稳定的 ID 向量、精确计数和查询序号，丢弃晚到结果。批量操作一次更新位集及差量，一次渲染，不逐行跨桥。禁止把 10,000 个完整节点同步挂 DOM 或整表 JSON 每帧往返。
- 固定表头 32，左冻结勾选 32、身份 156，窄屏身份 112，首个数值列 ≥104，单位 ≥64。单滚动容器，同步冻结区与数据行，虚拟起止按 scrollTop/实测行高算，视口上下各预渲染 8 行，快速滚动沿方向扩至 24 行。帧内合并滚动读取，正文单元格按稳定键复用。数值图独立刷新，不触发表排序。禁横滚遮焦点或出现空白错行。
- 记 `{rowKey,columnKey,offsetPx,rangeAnchor,selectedKeys}`。排序/折叠/返回按 ID 找回行及偏移，焦点被筛掉时临时移至最近可见行并提示，清筛选恢复原锚。全空回筛选框。已删除身份不嫁接同序号。键盘导航先确保目标挂载再更新活动后代。筛选与批选 P50 ≤80 ms、P95 ≤200 ms，帧间隔 P50 ≤17 ms、P95 ≤33 ms，测量含等待和最后绘制。

### 5.3 键盘与读屏

| 按键 | 浏览态 | 编辑或确认态 |
|---|---|---|
| ↑ ↓ ← → | 表逐格，树上下换节点、左折叠或回父、右展开或入子 | 编辑器原生光标，输入法组合结束前不提交 |
| Home / End，PgUp / PgDn | 行首尾、按可见区翻页，Ctrl+Home/End 到首末行 | 文本原生行为 |
| Space | 树按三态传播，表切当前行，按钮仅在明确聚焦时按其标签操作 | 文本空格。提交运行必须专门聚焦并显式激活运行按钮 |
| Shift+方向 / Shift+点击 | 从固定锚到当前行，按当前可见顺序连续选，隐藏集保持 | 原生扩选文本 |
| Ctrl+A | 只把筛选命中全集加入选择，含未挂载行，隐藏已选保持。明确报「选中筛选 n，隐藏 h，其中已选 k」。另设替换为仅筛选、清空所有来源，先确认隐藏移除 | 只全选编辑文本 |
| Ctrl+C | 按可见顺序复制选区 TSV，带列名、单位和原行号，区分空与零，转义可能被表格解释为公式的文本 | 原生复制，不开放系统剪贴板插件 |
| Ctrl+V | 只对可编辑区接收用户粘贴事件。先按列/单位/维度/有限性/范围/身份/只读列校验，预览旧→新、影响数和逐格错误，错误任一则整批禁应用 | 普通文本仅入待应用缓冲，矩形多格走同一预览。禁越界扩行 |
| Enter / F2 | 进入单元格编辑，树仅导航，绝不默认运行 | Enter 仅应用当前编辑或明确的粘贴预览，校验失败留焦点。对话框无默认运行快捷键 |
| Esc | 取消范围预览、关闭最内层并还焦 | 放弃未应用值，撤销确认机制按 §4.3。不取消 A |
| Tab / Shift+Tab | 跨区域正反向遍历，复合控件单 Tab 站点，区内方向键 | 未应用文本保留脏标，模态循环，退出归位 |

树用 tree/treeitem/group、aria-level/expanded/checked（mixed）及同胞位置。表用 grid/row/columnheader/gridcell，aria-rowcount 与一基 aria-rowindex 同含表头，原行号另读，aria-selected 与勾选范围分开。可见焦点环不被 sticky 层裁掉。错误用 aria-invalid、aria-describedby 指向字段和首因，状态区礼貌播报批量摘要，严重首因首次提醒，进度合并播报。禁色彩单编码，读屏验中文对象名、单位、隐藏数、选中、只读和禁用原因。禁用动作提供可聚焦说明。

## 6. 数值预览、独立结果与阶段错误

### 6.1 只读打开及能力

开始页、项目内、已批准的双击入口均走原生选择/来源校验 → L2 隔离校验 → C。文件关联未获批不注册。支持 `.ptresult.zip` 或同结构目录，完整、轻量、部分分别标注。先限制文件数、展开总量、单项和剩余空间，拒绝绝对路径、越界、重解析/链接、大小写冲突、重复与未声明可执行项，核长度、摘要、格式和依赖。总清单损坏只给隔离诊断，不替换健康视图。单附件损坏保留引用与错误，阻断依赖它的能力，不连带隐藏其他结果。移动或移除原机理、未装商业环境仍可审阅健康包。

拟 `ResultHead` 按 SPEC §2 绑定 `result_id,run_id,plan_id,generation,completeness,capabilities,files,origins` 和逐项不可用原因。来源固定到代，所有分页和异步返回须重验 C，晚到的旧代只进原缓存。读操作零 doctor、零安装扫描、零转换、零许可探测、零求解、零恢复写回。输入/结果包原件永不写入。调用分析前须先判有无重建，禁止用试运行探能力。

| T08 拟能力 | 开启条件与入口 | 关闭提示 |
|---|---|---|
| `can_view` | 已验证可读部分的表、图、报告和记录 | 标出损坏对象、缺失文件或未知版本。图表包只看图 |
| `can_score` | 冻结原始观测、目标索引、预测、单位、判据与状态足以复算 | 缺失分母或目标时只看既有分数 |
| `can_plot` | 有已校验系列数值、坐标及单位，允许会话副本重绘 | 仅有图片不能重绘 |
| `can_analyze` | 分析类型与所需历史/已有矩阵逐项匹配 | full / sampled / endpoints / absent 分列，已有报告照看，缺完整轨迹的动作禁用。重建先单列数量与成本再另行确认 |
| `can_rerun` | 有完整输入依赖及可复现身份，允许另建 B 草稿 | 缺机理、版本未验或授权不足时说明原因。实际运行还须在线能力与新计划确认，打开包不探测 |

后处理只写独立工作副本，另存才新代。合法轻量包与必需文件损坏须明确区分。partial 的未提交不当作失败。评分和重绘不得新增求解。不同物理模型、实例、实际版本和点火判据分榜。OH* 改用 dT/dt 或反向变更均列原判据、实际值、原因和受影响点数。不同观测子集只做共同集合诊断，重复来源须显式择一或分实例。

**日常默认零额外数值收敛性复核。** 求解成功且历史完整的案例正常显示「完成 / 可用」。打开、切页、加组、放大、评分、重绘、导出及任务完成回调均不自动复核，不加黄色角标、弹窗或打扰式警告。独立收敛验证仅限 T14 或用户显式请求，另列代价、计划和回执。详情按求解完成、历史完整性、独立验证与排名资格分列，未做时仅详情记「未执行」，不据此判失败或冒称通过。真实失败、旧验证失败和历史缺损仍按证据展示，旧验证失败不进可信复用或正式榜。

### 6.2 双模式后处理绘图（定）

#### 6.2.1 数值契约与快速预览

拟 `result.slice` 按 C、系列、窗口和像素宽返回本页所需 JSON。至少投影实验/模型身份、case_id、series_id、target.key、property_id、instrument、group_id、point_indices、role、原坐标、显示坐标、单位、变换、实验值、预测、可用不确定度、状态、失败原因、判据、分母与抽样说明。以上为业务内容要求，具体新增键由 T08 金样锁定，不能凭坐标 CSV 反推出原始目标。返回有限数或 null 加原因，拒巨型数组、HTML、脚本、整包历史和任意文件。普通预览不传整张出版图。

- 工作台和放大态始终使用低开销、屏幕分辨率的快速预览。主面板不放期刊、纸宽、DPI、高分辨率或出版格式控件。轴名带单位，显示公共条件、判据、来源和当前模式。点、键盘焦点与表按原始身份双向定位，显示原值、变换、误差和角色。范围缩放与复位只请求切片，禁止拟合或填补缺失。
- 点数超过绘图区宽度两倍时请求服务端分段抽稀，按有效连续段保留边界、极值、失败断口及目标引用。实验原始行可分批查看。常显「预览抽稀 · 已示 n/共 N · 方法」，可看完整数值。抽稀结果不进入评分、缓存、导出或正式比较。评分分母为冻结实验观测，筛选、点密度和缩放不得改变。
- 图选择独立于 §5 的模拟选择。冻结图定义含 C 代、图版本、模式、锚组、物种、系列引用、条件、轴变换、范围、分面、图例映射和预设版本。预览、重绘和导出校验同一份定义。图编辑仅记呈现脏标，不改 B 的 edit_seq、A 的任务或评分分母。迟到的旧代、旧图版本、旧查询不得替换现图。

#### 6.2.2 图表页的两个模式与兼容性

| 模式 | 选择边界 | 图面编码 |
|---|---|---|
| 机理对比模式（默认） | 锚定 1 组试验工况 × 多套反应机理（典型 2–6 套），组分图只比较同组的 1 个物种 | 实验只画一次，统一简洁深色符号与误差棒。每套机理固定颜色＋线型＋文字，例为蓝实线、橙虚线、紫点划线 |
| 工况出图模式 | 锁定 1 套反应机理 × 多组同类型兼容工况，或该机理的多物种网格 | 同组实验散点、误差棒和对应模拟曲线严格同色，符号形状与线型辅助辨识。按组给一个点线组合键，公共机理与判据只写一次 |

切换时沿用焦点锚组与已指定机理，出现多个可能锚点先明确选择。按模式分别保留选集，返回时重验。禁止单图默认混杂多机理 × 多工况，跨两个维度的请求按组或机理拆面。加密预测单列角色，用菱形，与实验点分开。颜色和线型绑定身份，排序、撤销和跨面板不重排。超过可辨容量先分面，灰阶及色觉模拟仍须可读。

**智能筛选**　在工况出图模式选主组即启用。图框内显示主组、当前组芯片和三态候选数，已加入项不重复计候选。按 P / φ / 稀释比 / 来源一键整组叠加，单个兼容组点一次「＋ 加入」。批选面板区分「可加入 / 当前图」，支持仅选可见，显示新增组数、曲线数、隐藏数与逐项原因。所有入口均先按可逆转换统一单位，再按实际判据和完整并集复核，不能仅逐对检查主组。

1. **可直接加**。图型、物理量与定义、扫描量、轴变换、物种及量基准、事件零点、判据、模型与角色相容。物理条件族内最多一个独立条件变化，网格、样本数和误差可用性可不同。明确稀释剂组成、分母与比例单位。
2. **多维需确认或分面**。硬条件均通过但同时改变多个条件，如各自仅改 P、φ 的两组一起加入。列差异与实际组合，显式确认或拆面。反应器、热力学或输运模型不同仅在明确的模型对照中逐项标识并分面。
3. **不可加**。OH* 峰值与 dT/dt 峰值、不同物理量、不可逆单位、缺少换算基准、未知判据或事件原点、温度代理与 IDT、局地与积分 ROP 均禁同轴。显示原因，允许独立审阅。确认、模板、自由选组和导出不能绕过硬门。任一受阻整批不提交，不静默丢组。通过后一次提交、一次撤销。

**身份和图例**　系列键由 C 代、XML 输入身份与摘要、原 dataGroup、物理组、series、属性、仪器、量与物种、实际判据、角色组成，预测另带机理修订和模型实例。每点保留原行、目标或加密锚点引用。相同系列重复加入幂等，重复观测和独立仪器保留。图例按系列身份去重，禁止按显示文字折叠不同来源。组合键保留点与线各自的系列引用，重名自动加来源短号。图注、键与面板标签合起来必须能还原每个变化的条件、来源、机理和角色，不生成不存在的组合。

#### 6.2.3 四类图的轴和版式

- **着火延迟 IDT**。温度扫描默认底轴 `1000/T (K⁻¹)`，原温度 T 取正的 K 值。表、点、误差、悬停和图点旁表共用同一原行与未舍入的 `x = 1000/T`。可开顶部反向 `T (K)`，按 `T = 1000/x` 联动，温度刻度 t 放在 x=1000/t，禁等距贴温标。例 1250 K 对应 0.800，1000 K 对应 1.000。纵轴用原始正值 τ（µs 或 ms）和 log10 刻度，10、100、1000 等距，禁重复取对数。误差先换算上下端点再映射，下端非正注明不可显示。已知无点火观测窗在 t_end 画向上箭头并列 τ > t_end（右删失）。数值失败断线，轴边 × 与状态表关联，不赋虚构 τ。同坐标有失败也断线。
- **层流火焰速度 LFS**。纵轴 `S_L (cm/s)`，横轴 φ。多 P 或多 T_u 同工况同色叠图，跨两维按 §6.2.2 确认或按 P 分面。列未拉伸定义、测量或外推方法。不得混入火焰面传播速度。实验误差棒注明 SD、CI 或来源，未知留空，所有图型同此规则。
- **组分分布**。JSR 取温度或停留时间，PFR 取位置或停留时间，Shock Tube 取指定事件后时间，Burner 取距燃烧器高度。仅物理量、原点、单位和变换一致才共享横轴。单物种多机理按模式一，同机理多物种按模式二排 2×3 / 3×3，等列宽、对齐轴基线、底行标横轴、各物种独立纵域、全图统一图例。明确摩尔分数 X、质量分数 Y、ppm 或绝对浓度及基准。
- **敏感性与 ROP**。零线双侧水平发散条，正负兼用位置和纹理，缺值 × 不补零。敏感性写目标、基线、方法、时刻、符号及 ∂ln(y)/∂ln(k) 或有单位导数，温度代理与 IDT 严格分图。ROP 写物种、净值/生成/消耗/份额、正负约定、归一分母、局地或积分及单位。按机理分面，保留反应原编号、方向 ⇌ / →、第三体和压力注记，元素正体、计量下标和电荷上标如 CH₃NH₂、H₃O⁺，OH* 单列。

#### 6.2.4 最大化绘图（Maximize Plot）

两模式图框右上常驻「最大化绘图」。一次激活即让当前图独占整个客户区，暂隐对象栏、树、页签、表和队列，排除隐藏区域的 Tab 停靠。不改变原生窗口状态，不中断任务、事件订阅和水位确认。图外只保留紧凑顶部控制条，含模式切换、智能筛选/加组芯片、图例开关、范围复位、「导出图片…」与「Esc 返回」。窄窗可折行，退出常达。

进入前按 C 代和图 ID 保存布局、分隔比、视域、滚动锚、选中项、图例开关和焦点。仅重排画布，加组保持当前范围，显式复位才适合全部。Esc 每次先关最内层菜单或弹窗并还焦，再次 Esc 或退出按钮完整还原原布局、视域、滚动、选择、图例和焦点。显式编辑的图定义按模式保留，过期身份不套到新代。只读 C 同样支持独占。

#### 6.2.5 独立「导出图片…」与后端边界

只有点击「导出图片…」才打开独立模态窗。锁定 C 代与图版本，背景禁操作，返回不写入。窗内集中设置刊别、图稿类别、单/双栏、宽高与边距（mm）、格式、栅格 DPI、字体和预检。矢量输出区分文字和嵌入位图。以下为调研 §2.1、§4 的项目预设，记录来源 J01–J08、核实日期、版本和核实状态，刊别要求优先于通用值。

| 刊别 | 版心与出图规则 |
|---|---|
| Combustion and Flame（C&F） | Elsevier 通用单栏 90 mm / 通栏 190 mm。优先 TIFF/EPS，黑白位图线稿 1000 dpi、组合图 500 dpi、照片 300 dpi。矢量嵌字体或另出轮廓副本 |
| ACS Energy & Fuels | 主文单栏 ≤240 pt（约 84.67 mm，按 pt 上限校验），双栏 300–504 pt（约 105.83–177.8 mm）。黑白线稿 1200 dpi、灰阶 600 dpi、彩图 300 dpi。最终文字 ≥4.5 pt、线宽 ≥0.5 pt |
| IJCK | 独立平面 TIFF/EPS，线稿 600–1200 dpi、灰阶/彩图 300 dpi。PDF/JPEG 不作投稿图，栏宽按所投模板确认 |
| PROCI | 标「待核所投卷模板」，核实宽高、字体、格式和分辨率前不标合规。不套用历史 67/144 mm 或通用栏宽 |

- `StylePreset` 只管版心、字体、配色、线宽、符号和刻度等外观。`PlotTemplate` 管轴契约、孔位、分面、图例策略与超限行为。分别版本化，换模板先列缺列和映射差异，换样式不改变系列身份或仿真设置。默认四边框、内向主次刻度，顶部倒温轴例外允许重复侧标数。
- 明确确认后由 L2 Python 在独立工作副本从完整未抽稀系列重绘，不使用截图、前端 SVG 或切片缓存。按 mm/25.4 定宽高和页框，禁止 `bbox_inches="tight"` 改版心。栅格按每边 mm/25.4 × DPI 取整，核像素、标签和印刷尺寸。核 PDF MediaBox、SVG 宽高与 viewBox、EPS BoundingBox、字体嵌入与可编辑性。检查裁切、图例冲突、灰阶辨识、误差、删失、断口与全点覆盖。超像素预算显式改选矢量或拆页，禁静默降 DPI。缺格式、数据或能力不得伪报成功。
- 导出清单绑定 C 代、图定义、两类预设版本、期刊依据、实际尺寸和文件摘要。图点、原行、角色、状态、误差、判据、来源与分母有可核对旁表。固定新目录，隔离旧图清理和两种 comparison.csv。
- **现盘锚点**。`reporting.py` 保存区按 R-GUI-PLOT 快照为 **L812–826**。本轮工作树已偏移，按符号定位：L784–803 清理旧图，L812–826 为 `_save_plot_points` 所在段，L827–841 为 `_save_figure`。现仅 PNG（默认）/PDF/SVG、300 dpi、像素 ≤25,000,000、紧裁切。paths 仅图，另核同 stem 的 UTF-8 BOM CSV，表头 `子图,XML,set,曲线ID,曲线,X轴（含单位）,Y轴（含单位）,X,Y`。只含可见子图有限显示点，不含误差棒。与 `export_results` 的评分表分开，旧路径不能宣称满足上述出版要求。
- **现有分析导出**。`analysis_comparison.py:47–145` 的 `export_comparison` 独立目录写 comparison.png、comparison.csv、comparison.json，返回 omitted。默认 quantity=X、rop_metric=net、limit=15、columns=2，最多 8 子图、每图 8 工况。同机理身份反应号与方程冲突拒绝合并，缺测 `not_saved` 叉号，禁补零。此限额不代表已支持组分 3×3 模板。

#### 6.2.6 下游回归

1. 同一 IDT 主组依次验三机理、单机理 1/10/20 atm 配对、重名异源、重复加入、整组撤销、P 与 φ 并集确认及异判据拒绝。逐原行复算倒温、对数间距、误差端点、右删失与失败缺口。
2. 只读 C 在 A 运行中独占，开菜单与导出窗逐层 Esc，核还原、键盘、窄窗和后台连续性。成功且历史完整案例额外复核请求与提示均为 0。
3. LFS 多压、组分共享轴网格、分析代理隔离各留金样。对照抽稀预览与全点出版文件，逐刊核物理版心、格式、字体、图例身份及旁表，未实现项单列 HOLD。

### 6.3 底部队列与首因

左侧队列行固定显示模拟、run/attempt、阶段、已提交/预计、成功/失败/受阻、开始和耗时。右侧首因条含图标、时间、阶段、对象、原始 code、reason、影响数、定位与日志。阶段为 UI 六栏，保留原始 phase。第六栏内存储、分析有独立状态和重试，禁止合并为一个成功标志。`service/transport/events/lock/commit/projection/plan/repository` 等原始值按对象和原因定位，连接类另置状态栏，不伪装求解失败。

| 阶段 | 定位链 | 恢复动作 |
|---|---|---|
| 设置 | 模拟 → 设置页 → field 或 XML/组/原行 | 展示旧值与原因，修后重新应用，允许存问题草稿 |
| 检查 | 计划 → 机理/环境/选择/前驱 → 差异行 | 明确补绑定或重检，绝不换后端 |
| 求解 | 运行 → 尝试 → task/case → 脱敏日志 | 分清未点火、失败、超时、跳过、取消、依赖受阻和未知，重试只圈定失败项 |
| 评分 | C 代 → 模型实例/判据 → 目标与分母 | 保留已提交求解，仅重做评分 |
| 绘图 | C 代 → 图/子图/系列 → 坐标或单位 | 只重绘工作副本，说明无可绘制点 |
| 存储 / 分析 | 修订/附件/相对路径，或报告/物种/反应号/历史等级 | 保留旧代，重试对应事务。需重建时切独立计划 |

优先服务提供的根因关系，同一因果链固定最初错误，后续记录、清理和派生错误折叠为影响列表。没有因果链则按对象和 seq 展示「最早已知错误」，不得把最后一条日志当根因。按定位展开树、临时显示隐藏目标、滚到稳定行并聚焦，提供返回原筛选。跨对象打开只读详情，不覆盖 B。无 ID 留在该级并标缺证。详情可复制/导出脱敏明细，日志仅凭 log_ref 由服务解析。

## 7. T11 与 T12b 扩展插槽

T08.5 只保留类型与挂载边界，界面不显示空白控件，不注册扩展命令，不提前实现算法、商业探测或配置。T09 提供通用设置容器。T11 等 Gate + T09 + T10，T12b 等 Gate + T09 + T12a。

### 7.1 T11 · 按实验点邻域加密

`GridSlot` 输入 `simulation_id, edit_seq, globalGrid, mechanismOverrides, selectionRef, previousPlan, readOnly`，只输出范围切换、设置差量、清除指定覆盖和预览意图。设置页顺序固定为「作用范围 → 启用 → 模式 → 参数与单位 → 变更前后 → 损失明细」。作用范围为全局或单机理，切换范围不改值。明确显示继承/覆盖。`plan_service.py:369–374` 按 `entry.get("grid", effective.grid)` 整块覆盖。编辑全局保留显式覆盖，批量重置需预览影响。逐机理恢复继承移除其 grid。禁目录名推断。保留关闭、count、step 和旧 legacy 原义，不自动转 local。

| 字段 | 控件与约束 |
|---|---|
| `grid.enabled / grid.mode` | 显式开关，主动选 local，说明只插值求解条件，不插值测量值 |
| `extra_per_point` | 默认 1，整数 0–8，0 不增点 |
| `radius_fraction` | 默认 0.25，有限且 0 < f ≤ 0.5 |
| `max_extra_per_group` | 默认 100，非负整数，组内总上限 10,000，不可截断原点 |
| `max_gap` | 默认未设，可用正有限 SI 标量或按 scan_name 的映射，空项不限，显示单位与换算 |
| `grid_rules` / `rules` | settings.grid_rules 优先于 options.rules。显式 linear。residence_time 可按有效 inverse_temperature 与正 coefficient。φ 需要 composition 线性联动，未解显示警告，保留合法原行 |

**审计字段按层显示，禁止前端再算。**

1. `grid_controls.py:39–70,82–140,169–270` 的 `plan_local_grid(xs, options, scan_name, *, spans=None)` 返回 `mode,scan_name,parameters,anchors,unique_count,budget,added_count,candidates,rounds,loss_reasons,grid`。同物理组连续段共享预算。有效唯一 n<2 为 0，否则 min(k×n, cap, max(0,10000−n))。相对/绝对容差均 1e−12。取消/无效中点不可桥接，超上限要求拆组。每轮近侧优先、等距先右、交替侧，坐标用 f/m，预算不足按排序分层选取。
2. candidates 为坐标层已选候选，含 `coordinate,anchor,other_endpoint,side,round,side_step,radius_fraction,fraction,rule`。rounds 含 `round,generated,deduped,kept`，通常 `remaining_after`，耗尽提前退出记录 `remaining_before`。loss_reasons 按原键分列，含 `insufficient_points,extra_per_point_zero,max_extra_per_group,group_limit,max_extra_per_group_cap,group_limit_cap,isolated_endpoint,max_gap,numerical_collision,duplicate_coordinate,budget_cap`。计数基数不同，不求和充当损失点数。
3. `cases.py:302–321,338–361,453–500,914–922` 的 `build_local_dense(group, options, settings, kind, *, span_indices=None, issues_for=None)` 返回 `(new_conditions,warnings,reports)`。正常报告加 `group_id,physical_key`，以实际 emitted 重写 added_count。grid 和 candidates 仍可能含物理淘汰项。展示 `missing_or_invalid_rule,span_lookup_failed,linkage_constraint`，缺规则分支可缺 mode/parameters/anchors，亦可只有 warnings 而无报告，缺失显示「未生成」。`condition.extras.local_grid` 及 plotting target.local_grid 在候选字段上含 linkage_rules。联动分组键不等同左树 physical.id，需按服务返回关联。剖面只增加同轨迹采样，不能增加反应器或分母。
4. **后卡接口缺口**　`cases.py:506–508,735,889–892` 用下划线丢弃 reports，`RunPlan.to_dict` 未给逐轮报告。T05c 预留版本化读扩展，T11 接回 T10 实际报告及覆盖关系，禁止解析 warnings 代替。`workload.py:104–132` 的 preview_workload 以机理汇总 total/processed/success/retained_failed/pending/blocked/new_solves/scoring/dense，不能替代计划 H/F/B/Q 与剖面坐标。拟 grid.preview 回传同输入、同缓存基线的新旧分组、任务差集、候选/实际、各自 Q 和 ΔQ，未知标待检查。成本变化须重新应用、检查、确认。
5. 对照固定 800/900/1300 K → 825/875/1200 K，max_gap=200 K 时只 825/875 K，取消 900 K 时 0。双点 800/900 K 且 k=2 → 812.5/825/875/887.5 K。无缺口无碰撞 3/30 点默认新增 3/30，count=100 对照新增 97/70。等价旧 count=20 清单核 135+34=169，只做计划成本核算，不能预设 local 更省。

### 7.2 T12b · 求解器设置

`SolverSlot` 输入 `simulation_id, edit_seq, backend, bindingRef, matrix, expectedVersion, model, inputType, readOnly`。输出显式选择、定位安装、检测、输入预览、许可确认后的验证意图。单模拟单后端，跨后端复制模拟。`backends/config.py:7–17,54–60` 现只接受 cantera、chemkin，故以下第三路线以 T12a 契约为前置，未注册时显示「尚未接入」且不发请求。

| 固定名称 | ID | 不可跨越的边界 |
|---|---|---|
| Cantera | `cantera` | 默认，不查 Ansys |
| Ansys Chemkin · PyChemkin | `chemkin` | 保留 solver.chemkin、doctor chemkin、原生分析与版本证据 |
| Ansys Chemkin · 本地命令行 | `chemkin_cli` | 独立 solver.chemkin_cli、doctor chemkin_cli，不导入 ansys.chemkin.core，不复用 PyChemkin 的探测、分析或资格 |

- 上排固定「自动发现 / 浏览本机安装」「检测环境」「生成并查看输入」「运行最小验证算例」。手选版本根、reaction、chemkin.win64、bin 或认可 exe 只作定位，原生返回受限句柄，L2 复核同版。显式无效不回退。自动按已绑定、候选环境根、受限安装根顺序列来源与版本。不遍历全盘、不自动升级、不执行项目带入的安装提示。
- 按 CHEMKIN_CLI §2 拟字段 `location` 只存本机偏好，`version` 为期望发行数字串，默认自动，`max_workers` 默认 1 取全局/火焰/许可上限最小值，`timeout_seconds` 默认 1800 正有限且受全局较短时限约束，`retain_raw` 为 none/failed/all，默认 failed。安装绑定、环境与许可值不打包。仅受控专用子进程初始化已验安装脚本，后续同版绝对路径，不改全局或 L2 环境。禁止前端传命令。
- 矩阵行键为后端 × 实际版本 × 模型 × 输入类型（原生/转换另列），列为文件齐备、环境可初始化、许可状态、实算资格、失败原因与证据引用。未知/未测、HOLD、FAIL、PASS 各有文字。发现成功不推导许可。默认不探测，前三按钮不发生产求解。输入预览在隔离目录，列模板与输入摘要、SI/实际值、单位、有效设置、版本和未支持原因。
- 验证需独立确认许可消耗且受控执行路径已就绪，不能靠生产按钮绕开。生产只对 T14 对应格有真实 PASS 且当前环境、许可和输入均合格时开启。未验收可按已提供能力查看、探测或预览，禁用旁直接显示原因。v252 按 ignition/profile → pfr → 独立 jsr → flame/burner_profile，JSR 延续另验。CLI 首版 ROP、敏感性计算禁用，已封存报告可读。无 Ansys/PyChemkin、错误版本、多安装、许可未知和缺许可均独立测。
- CHEMKIN_CLI §4 的拟领域原因 `installation_missing,version_mismatch,unsupported_model,environment_failed,license_error,input_invalid,preprocess_failed,solver_failed,not_converged,no_ignition,export_failed,output_incomplete,unit_unknown,timeout,cancelled` 作为阶段详情展示，不占用 §3.6 整数码，不根据退出码自行判定。

## 8. T08.5 垂直切片与 Gate 测量夹具

### 8.1 范围和开工条件

先核 S0、T00、T08 及 T03→T04→T05a/b/c→T06→T07→T08 的验收回执。§3.7 的切片所需业务接口、决议 §4.4 交互与决议 §5 预算必须冻结。Astra 测前封存机器、系统、输入副本、版本、安装包、脚本、操作顺序、超时和采集工具摘要。以下为夹具设计，未创建或执行脚本。

| 必须包含的一条真实路径 | 明确排除 |
|---|---|
| 打开已备项目 → 四层选择与万行虚拟表 → 应用/检查/确认 → 真实 Cantera 双槽小批次 A → 编辑另一模拟 B 并审阅外部 C → 保存及离线查看、评分、重绘、比较 → 关窗续算、强杀、重连 | 生产 T09 空白起步全流程、完整导入导出中心、批量运维、全部编辑器与报告设计器、生产升级系统、关联注册、发布或旧端退役 |
| 真实 L2、锁、Job、存储、计划、事件、原生对话框、最小托盘、三对象和首因、实际试装包、同核心对照 | 不以 mock 代替真实路径。不要求 T10 坐标算法资格、不做 T11 可见控件、T12b 商业设置或 T14 数值资格。商业进程树替身仅验清理 |

### 8.2 分层、计时与自动判定

- 参考机至少 4 物理核、16 GiB、SSD、本地 NTFS、x64、60 Hz、交流供电。Win11 ≥22621、Win10 22H2 分机记录完整 build、CPU/GPU、DPI、运行时、安全软件、后台负载，干净 VM 单列资源。性能以 OS × 100%/150% 四层分别计，外观另测 125%/200% 和跨屏。先封存现版工作流，再在同机、同核心、同资源和同输入副本对照 Streamlit。旧端缺功能标 N/A，不能造对照。
- 每层 20 次独立重启或无缓存冷镜像，无残留 L1/L2/WebView。首次安装另列，首次运行同限。每层每份 169 项等价清单与 10,000 行合成清单分别对每个动作/变体至少 100 次，各留 ≥1,000 帧连续滚动，预热 5 次单列。重连专项每层至少 20 次强杀，若作为两清单交互测项仍各做 100 次。冷启、热操作、首次、重连、故障注入不得互相稀释。
- 独立驱动发真实输入，记录单调时钟 t0、输入序号、期望身份和行集。宿主/页面以握手时间对齐，留偏差上界。完成时刻取正确数据和计数第一次实际呈现的合成帧，用呈现跟踪和帧录像校核，禁止仅记 RPC 结束、状态更新或 requestAnimationFrame 回调。滚动取相邻呈现帧差，含停顿，核焦点、空白、错行。单独记录从进程创建至鉴权、可操作首帧，以及从重开至新鲜水位与正确 UI 恢复的时间。
- 每个层 × 清单 × 动作分别排序，P50/P95 用从 1 起第 `ceil(p×n)` 项，交 n、最大值、失败/超时数和全部原始样本。20 样本取第 10/19 项，100 取 50/95，1000 取 500/950。错帧持续计至首个正确帧，超时保留观测下界及失败标记，无完成值按未完成列尾，不用替补样本冲抵。不足最低样本 HOLD，已见硬失败仍 FAIL。性能与正确性分别判。

| 测项 | P50 | P95 | 额外约束 |
|---|---:|---:|---|
| 冷启 → 鉴权且项目可操作 | ≤5 s | ≤8 s | 每次及首次运行 ≤10 s，空壳不算 |
| 筛选 → 正确行集与计数可见 | ≤80 ms | ≤200 ms | 含清空、零匹配和隐藏项 |
| 连续滚动帧间隔 | ≤17 ms | ≤33 ms | 无空白、错行、焦点漂移 |
| 批量勾选 → 全部可见三态更新 | ≤80 ms | ≤200 ms | 含筛选集全选、撤销 |
| 切模拟或历史 → 正确首屏 | ≤150 ms | ≤400 ms | 分别测，三对象和来源均正确，旧表不算 |
| 前端重开 → 赶上已提交水位 | ≤2 s | ≤5 s | 追平前写入 0，核服务持续提交 |

**操作收益**　至少 3 名操作者，交叉顺序每人每端各 5 次「A 执行、编辑 B、审阅 C」。固定起止及必要操作定义，逐次记录耗时、操作数、误选和纠正。分别比较两端中位数，耗时或操作数至少一项减少 20%，另一项最多增加 10%，错误操作数不增，误提交与误覆盖均为 0。缺可比流程或基线为零无法计算则 HOLD。

### 8.3 脚本职责与证据格式

建议在隔离 fixtures 下实现以下固定入口。脚本只处理已登记测试副本，目标根越界、真实用户会话、进程身份不符立即停止。以只读验收器独立重算，不让应用自报 PASS。

| 入口设计 | 动作与输出 |
|---|---|
| `freeze.ps1` | 生成 run manifest，列系统层、机器、输入及期望 ID、包/脚本/工具 SHA-256、冷镜像和可用资源。每轮新建独占输出，前次失败只读保留 |
| `cold.ps1` | 外部控制器按冷镜像序号启动，记录创建、鉴权、可操作首帧，跨重启汇总 cold.jsonl，首装录屏另列 |
| `interact.ts` | 真实键鼠/辅助功能驱动，按清单、动作、轮号跑确定性序列。独立预计算筛选 ID、隐藏数、父态及定位目标，采 actions.jsonl、frames.csv、合成时间线与关键帧 |
| `memory.ps1` | 每 100 ms 同步扫专属进程与句柄，采 memory.csv、成员增删和缺采原因。不可将不同时间的单进程峰值相加 |
| `replay.py` | 读取只读副本的快照、提交日志投影和回执，逐 attempt 重建计划、实际 S、目标与结果差集，输出分区清单和未提交原因 |
| `faults.ps1` | 按 §8.4 脚本化 L1/L2/Job、并发、认证和存储注入。保留每轮触发时点、成员、退出、邻槽、服务和前后摘要 |
| `install.ps1` | 干净快照普通用户断网实装，记录安装/首启/修复/回滚/卸载、运行库、磁盘增量、签名、离线来源和录屏索引 |
| `judge.py` | 仅从原始回执重算分位数、集合、峰值、增长和操作收益。输出逐格 PASS/FAIL/HOLD、缺证原因、首个反例与文件哈希清单 |

每条样本最少带 `layer,dataset,action,iteration,warmup,monotonic_start,monotonic_end,unit,expected,observed,outcome,reason,artifact_ref`。关联项带 workspace/instance、请求 ID、脱敏意图关联号、plan/run/attempt、task/case、槽代、事件 seq 和结果代。记录时间基准、频率、工具开销、丢帧和超时，证据不含原始密钥或身份票据。

**内存判定**　以 PID + 创建时间去重，按同一采样时刻相加宿主、专属 WebView2 子树、L2、所有受控工作进程的 Private Bytes，记录每个成员、工作集、句柄数、系统可用物理内存和提交余量，采样不完整不能判通过。空闲无求解 60 s 后 ≤750 MiB，万行交互峰值 ≤1.25 GiB，双槽固定小算例峰值 ≤3 GiB。100 次同路径往返、再静置 60 s，相对初始同状态稳定值增长 ≤100 MiB，句柄不得持续增长。保留整条时序和阶段标记。禁止关闭低内存保护、变更 BLAS 限制或用合成表代表求解性能。

### 8.4 正确性与故障注入矩阵

| 夹具 | 激励、独立核对与通过条件 |
|---|---|
| 清单与真实派发 | 预置双机理各 3 项，全选 6 → 取消一个但未应用时**新增提交 0** → 应用并确认只剩 3。另按 SPEC §3.2 预置单机理 800/900/1300 K 加 825/875/1200 K，900 命中，T=6、H=1、Q=5，取消 900 后 T=2、加密 0。两例分开。调度用预置清单，真实小批次用已验网格，local 算法另卡 |
| 每次尝试 | 以 task_id 核 `T = H ⊎ F ⊎ B ⊎ Q`，两两无交、实际派发序列无重复、`S ⊆ Q`，无取消及依赖失败时 S=Q。每个 Q−S 有原因，核 worker 接收/开始/提交回执、每个成功目标和来源。越界任务、越界目标、重复、无故遗漏各 0 |
| 快改至少 100 轮 | 刻意倒序返回检查，编辑未同步时点击旧确认，本地 RPC 0。待新代登记，以**新幂等键**送旧计划，100% 为 HTTP 409 / -32010 / PlanStale，派发 0。再验证运行先接受后改、同键同义跨重启重发原批、同键异义冲突、纯版本冲突、缓存增命中、扩量拒绝 |
| 并发与存储每类 ≥20 轮 | 桌面、CLI、过渡端同工作区并发，另工作区对照。双服务仅一写者，竞争 423 或接入原服务。双改名/创建争同名、修订读删、恢复与保存、旧写端隔离、强杀持锁、盘满、禁硬链接、同步占用、旧修订 409、旧 cancel/skip 不误杀。completed 至评分结束间 CLI score/redraw，源逐文件摘要不变 |
| 保存与离线 | 已归档 A，B 依次零提交、部分、失败、取消、成功，外部 C 只读。每次保存后清理专用临时测试会话，换工作区重开。未授权移除 A、误加 C 各 0。移走测试原件，封锁探测与求解。损坏单件、摘要错误、越界、链接、超大包、重复导入、同名异内容与缺商业安装。逐系列核图、CSV、实验、预测、单位、判据、失败和分母。普通后处理探测、求解、改源各 0 |
| L1 强杀与断流 | 真实批次中核对测试宿主 PID、创建时间和镜像后仅 `taskkill /F /PID <测试宿主PID>`，禁 /T。另测关窗、退托盘、完全退出、重开、断流期间持续提交。L2 实例和 attempt 不变。同键重发、事件尾损、轮换、重复、跳号、溢出、失效游标均测。追平后空洞、重复派发与重复终态各 0 |
| L2 与槽 | ≥2 槽，单槽累计 ≥24 项并跨两次换代，正常复用 8 次后下一项前换代。启动、执行、写回、回收各注入中止，另测超时、跳过、内存急停、worker 崩溃、父 Job 限制、重复句柄、L2 强杀、派发后未记回执。按 slot_id/generation/run_id/attempt_id/task_id 记录出生、Job 成员、句柄、时间线。取消立即停新派发，协作宽限最长 30 s。强制终止触发后 5 s 内所属成员清零，邻槽误杀 0。泄漏注入必须检出、阻断复用，解除后清空。L2 死亡独占重建、原回执可对账、未知项不自启 |
| 鉴权与网络 | 限隔离回环测试服务和受控记录端。伪/重复 Host、恶意及 null Origin、缺凭据、旧 token、端口接替、错 pin、跨工作区、简单表单、重定向、系统代理/PAC/环境代理各测 RPC、SSE、重连。非法请求获得数据与写权 0，错误证书端获凭据 0，代理收到业务请求 0，日志泄密 0。杀软/防火墙拦截须显式失败并记录弹窗和成本，不改系统策略 |
| 干净安装 | 断网普通用户、无 Python/Rust/Ansys/PyChemkin，中文空格用户名、长归档路径。实装 → 首启 → 双槽 Cantera → 独立包 → 卸载保数据。覆盖 WebView2 缺失及签名离线补齐、VC++ 缺失、短根不可写、网络盘拒写、同步归档、旧版并存、失败回滚。安装包不得依赖下载引导或在线 pip |
| 外观录屏 | Win11 支持条件实见 Mica，Win10/早期 Win11/透明关闭/远程/失败纯色、系统高对比、明暗热切换。按 100/125/150/200% 逐项录首帧、跨屏、还原拖动、Snap、最大化四边、缩放、任务栏、弹窗、焦点、全键盘、读屏及科学字形。录屏按帧号关联操作日志，附原生条件和实际结果，不能只交静帧 |

实包使用版本化受管 CPython 3.13 架构与锁定 wheels/原生库/数据，禁用户 site 和外部 PATH 污染。核 h5py/tables 正逆导入、DLL 实际路径与版本、旧表/新历史、子进程、Cantera 数据及中文字体。私有 runtime、日志、scratch、归档分开。计算根默认 ≤64 字符，最深内部完整路径 ≤200 字符，解析后短 ASCII、本地、可写、有空间、无链接逃逸，每工作区/run/attempt/task/槽代唯一。未满足只禁相关计算，离线浏览保留。WebView2 优先 Evergreen，固定版选配另验。企业受限缺必要前置明确 HOLD，普通用户基线安装失败为 FAIL。保留包大小、安装与回滚时间、升级兼容矩阵和卸载保留清单。

### 8.5 放行规则

逐环境逐项判定。数据破坏、越界、泄密、科学偏差、进程失控或普通用户基线安装失败直接停止放行，保全原样。共用核心问题两端封禁对应写路径并退原卡。仅缺证 HOLD。最多两轮针对性修补，同环境同阈值复测失败项、相邻反例及全部 P0，不覆盖旧结果。基础 Mica 在合格环境不可见时纯色只供诊断，变更目标须业主重签重测。仅允许独立冻结选配项。

两轮仍有必测失败、任次冷启超过 10 s、核心依赖无法共存、交互收益不足或不可可靠回滚，暂缓桌面化，冻结 T09、T11、T12b、桌面 T15。保留已验核心、CLI、Streamlit 最小兼容和旧读版。重新开 Gate 附根因、成本和新证据。全部必测 PASS 且 Astra 签发技术回执后只解锁生产桌面开发，不授予商业资格或发布权限。

## 9. 下游实施约束与审查红线

对 `gpt-6.2-sol` 和 `gemini-helium` 适用同一设计与证据标准。任务分配以已授权派单及 TASKS 为准，本文不改变既有执行者限制，不授权另派。不得自行改变布局、对象含义、操作顺序、命令、权限、阈值或依赖。未在本表定义的写入口一律保持不可用，先回报提供方与 Astra。

| 工单 | 审查必须看到 | 一票退回 |
|---|---|---|
| T08.5 | §8 各层原始样本、真实双槽、强杀/补流、实包离线普通用户、主题命中录屏及同核心收益 | 假服务或静态截图代替闭环、提前做生产 UI、弱化 Mica/安装/性能目标 |
| T09 | Gate 签发号、空项目至多模拟、开始页独立结果、两视图冲突、保存另存与清理重开、每命令对象和请求次数、辅助功能回放 | 历史覆盖 B、自动附加 C、按当前行取消、隐式运行、复活旧库或另建 Streamlit 工作台 |
| T11 | T10 报告透传、全局与逐机理往返、3/30 点、断点、等价 169 项、剖面/预算/分母及出版图金样 | 前端生成科学坐标、重算缓存、把 candidates 当新增或把 plotting 当评分 |
| T12b | T12a 契约和 T14 逐格证据、无商业环境负例、输入及版本来源、许可确认、离线零探测 | 传命令行、自动换安装/后端、把发现当许可或把单格实算扩成全版本支持 |

**每卡审查提交物**

1. 指定写集、前后路径清单及 SHA-256、真实工作树/未跟踪基线、锁文件和工具版本、失败复现、最小改动、完整测试命令、退出状态、通过/失败/跳过及原因、原始证据位置和可逆回退。只用独占测试副本，禁止真实会话、项目、实验、机理和许可证变更。禁止未经授权提交、推送、清理或发布。
2. 逐命令白名单与 ACL 差集、协议样例及拒绝测试、对象身份与修订、幂等重发和脱敏事件时间线、故障注入前后对账。严禁裸 CANCEL、按名杀进程、代理回退、JS 直连、共享目录直写、L1 第二写者或重复实现 Python 科学逻辑。
3. 每次尝试交计划及实际任务与目标集合、H/F/B/Q 和 S、派发顺序、缓存证据、worker 开始和提交回执、差异解释。交输入、旧项目、附件和结果源前后摘要，校验完整度、单位、判据、分母、错误首因和未验证状态。
4. 每项给 PASS / FAIL / HOLD 及可独立复算的原始证据。截图、退出 0、API 成功、汇总数或开发机通过均不能单独放行。签名与 SBOM、安装/更新/回滚材料按交付阶段附上，所有日志、视频与证据须脱敏。
