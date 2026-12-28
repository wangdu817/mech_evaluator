# ReSpecTh Workbench Windows 交付说明

T15 产物面向 Windows x64 的本地验收。采用当前用户 NSIS 安装、受管 CPython 3.13.3 和 Evergreen WebView2。验收范围以本次安装及测试回执为准。取得业主授权后再安排公开交付。

## 安装与工作区

1. 对照随包清单核对安装器 SHA-256 和 Authenticode 状态。试装包若显示 `NotSigned`，企业签名审批和分发保持 HOLD。
2. 运行 NSIS 安装器并选择本地 ASCII 应用目录，例如含空格的 `Workbench App`。T15 在含中文的应用目录中复现了 Cantera 3.2 内置数据文件查找失败。本包的中文应用目录支持保持 HOLD。应用目录只放程序。项目、机理、实验和历史结果另放用户工作区或归档目录。
3. 支持的本地 Evergreen 已存在时沿用。缺失时安装器使用随包的微软签名 x64 离线安装器。若企业权限、AppLocker、WDAC 或杀软阻止执行，请管理员预置允许的 WebView2 和匹配的 x64 VC++ 运行库。报告告警和哈希，保持企业策略。固定版 WebView2 是另行验收的选配，需单独维护补丁、版本和存储。
4. 如需启动受管服务，从安装目录用 Windows PowerShell 执行 `./manage.ps1 -Action Start -Workspace "<已准备的本地工作区>"`。工作区必须是本用户本地运行时的 `PyTeCK-L2/workspaces` 直属目录。默认运行时基于 `%LOCALAPPDATA%`。已有 L2 会话可由工作台连接。
5. 用 `./manage.ps1 -Action StopService -Workspace "<工作区>"` 停止空闲服务。待活动批次完成后再执行。退出窗口后，L2 可继续独立运行。

工件目录可使用中文与空格。计算 scratch 另执行本地、写权限、重解析点、同步盘、ASCII 和空间预检。根路径默认至多 64 字符，内部完整路径至多 200 字符。同步盘及网络盘用于归档。原先的 Streamlit 最小兼容入口保持独立。

## 选择壳与核心版本

`./manage.ps1 -Action Status` 显示当前组合及上一可用组合。使用供方验收过的版本化目录和独立可信渠道给出的 `release.json` SHA-256。升级前关工作台，待批次结束并停止对应空闲 L2。包应包含其全部文件、文件哈希和协议、事件、数据契约声明。

```powershell
./manage.ps1 -Action Activate -Component shell -Candidate '<候选目录>' -ExpectedSha256 '<清单 SHA-256>'
./manage.ps1 -Action Activate -Component core -Candidate '<候选目录>' -ExpectedSha256 '<清单 SHA-256>'
./manage.ps1 -Action Rollback
```

激活只切换选中的组件。失败时保留上一有效选择，候选先放入独立目录再写活动选择。准备状态的残留可留作取证。明确批准清理前，应保留旧安装和历史结果。卸载以应用目录及安装注册项为范围。启动另一个已安装旧读版前，应确认该版可只读访问目标格式。

## 离线查看和求解器

成果库从 `.ptresult.zip` 只读打开、比较、评分或重绘。使用成果库时无需探测后端或启动计算。活跃模拟的工况选择、网格设置和检查结果在独立编辑状态中工作。Cantera 使用受管环境。PyChemkin 沿用原后端 ID `chemkin`，需受支持的包、Ansys 环境和许可。Windows v252 本地命令行后端使用 `chemkin_cli`，逐格资格见支持矩阵。随包提供受控示例。
