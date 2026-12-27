# 审阅修复与验证

## 已落实的操作约定

侧栏保留保存、加载、清除。再次保存更新当前项目，内部修订提供失败恢复和原子提交。加载当前格式项目时同时恢复草稿和成果。

启动发现之前的空闲临时会话时，提示恢复、保存后开始新项目、放弃并清理。清除当前项目增加确认。加载或清除当前项目只处置当前选定会话，其他待处理会话继续由启动提示处理。

旧项目保存接口、结果库 GUI、旧格式迁移模块及其专用测试已退役。旧维护脚本的固定目录删除和旧配置写入入口已移除。

## 审阅项处理

| 审阅项 | 实施结果 |
| --- | --- |
| F01、F10 | 恢复 Cantera 内置名称搜索。中文目录的 YAML 外部引用使用独立 ASCII 暂存依赖闭包 |
| F02 | CLI 后处理通过便携成果加载器读取，产物写入物化工作副本 |
| F03、F04 | 改写原生后端执行路径和逐数据集路径键。归档 XML 保留 basename 和实验身份 |
| F05 | 执行前重新验证外部复用结果的历史与工况身份 |
| F06 | 派生机理缓存校验输出文件哈希，支持默认 phase 命中，原子写入缓存记录 |
| F07 | 按已确认的恢复、保存、放弃约定实施启动提示及定向清理 |
| F08、F13 | 随旧成果接口和迁移模块退役 |
| F09 | 最低 Python 提升到 3.12，同步 CI、依赖元数据和安装检查 |
| F11 | 用户取消后给予 30 秒协作退出期限，到期停止本次拥有的工况进程 |
| F12 | 普通 Projects 祖先名称允许使用。已登记会话、项目和生成缓存继续过滤 |
| F14 | 分析缓存发现包括当前会话及项目物化视图，移除对旧项目布局的扫描 |
| F15 | 数值签名纳入轨迹重建和真实机理读取实现 |
| F16 | 应用版本更新到 0.2.6+respecth.2。发布脚本支持显式新目录，递归检查 wheel 子包并在独立进程导入 |
| F17 | Conda 依赖与当前运行需求对齐，增加 ReSpecTh CLI 入口检查 |
| F18 | setup 与 start 采用相同虚拟环境优先级，安装前检查最低 Python |
| F19 | 退役固定路径旧成果清除脚本，移除重启工具的旧状态写入 |
| F20 | 测试恢复环境与 __main__ 模块，修正表格 widget 定位、旧断言和 CLI fixture 错误报告 |

Windows 同步目录的临时共享锁也纳入原子压缩文件发布重试。

## 验证记录

验证环境使用 Windows、Python 3.13.3、Cantera 3.2.0 和 Streamlit 1.65.0。

- 最终完整运行为 482 通过、25 跳过，8 项按 live API 和原生集成标记排除。
- 对完整运行中曾失败的模块独立复核，70 项通过。
- 真实 JSR 计算、保存恢复及新增 CLI 不可变修订后处理测试，5 项通过。
- 新增机理缓存损坏、默认 phase、Unicode 外部依赖和启动选择回归，9 项通过。
- 保存、清理和真实 CLI 的最终组合复核为 14 通过、1 跳过，包含原始来源记录与数值依赖的区别检查。
- wheel 与 sdist 构建成功，版本为 0.2.6+respecth.2。wheel 递归检查并从独立解包目录导入成功。
- 公开发布目录准备成功，通过本机绝对路径检查。

完整运行完成后追加的 CLI 和机理缓存测试分别进行了上面的独立运行。Python 3.12/3.14 矩阵、独立 Conda 环境和被标记排除的本地 Chemkin 集成，仍由对应环境继续验收。

最终组合复核首次使用较长目录时触及 Windows MAX_PATH，改用较短的 fixture 根目录后通过。超长工作区路径仍需要另行验证。

## 旧成果清理

安装根当前没有旧版命名项目。经重新核对路径、链接和运行锁后，清理了 `results/demo`、`results/test-physics`、`results/test-prepared`，共 39 个示例及测试成果文件。

## 本地证据

- [完整测试](D:/BaiduSyncdisk/Works/CH3NH2/机理优化/pyteck-respecth/.cache/fixes-final.xml)
- [失败模块复核](D:/BaiduSyncdisk/Works/CH3NH2/机理优化/pyteck-respecth/.cache/fixes-regression.xml)
- [真实计算与 CLI](D:/BaiduSyncdisk/Works/CH3NH2/机理优化/pyteck-respecth/.cache/fixes-cli.xml)
- [新增回归](D:/BaiduSyncdisk/Works/CH3NH2/机理优化/pyteck-respecth/.cache/fixes-review-final.xml)
- [保存清理最终复核](D:/BaiduSyncdisk/Works/CH3NH2/机理优化/pyteck-respecth/.cache/fixes-save-cleanup-final.xml)
- [清理记录](D:/BaiduSyncdisk/Works/CH3NH2/机理优化/pyteck-respecth/.cache/fixes-cleanup.json)
