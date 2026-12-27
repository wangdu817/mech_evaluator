# 使用 Ansys Chemkin 后端

安装基础程序后，在同一 Python 环境安装可选依赖：

```powershell
python -m pip install -e ".[chemkin]"
pyteck-respecth doctor chemkin
```

PyChemkin 调用本机的商业 Ansys Chemkin，需要与 PyChemkin 0.2 原生 API 兼容的安装及有效许可证。安装版本号满足要求仍不保证 DLL 接口兼容，以 `doctor chemkin` 结果为准。它不是内置求解器的替代安装包。未安装该可选依赖时，默认 Cantera、历史结果浏览、评分和重绘继续可用。

网页“数据与机理”或“条件检查”页可选择求解器。Chemkin 的版本号、安装 ANSYS 目录、最大并行工况数和单工况超时均写入运行配置。点击“检测 Chemkin 环境”才执行隔离探测；每次修改后端或安装设置后须重新预检查。运行期间锁定这些设置。默认 Chemkin 只有一个工况同时运行，实际并发还受总 workers、火焰并发和可用许可证限制。

CLI 使用同一份 YAML，见 `examples/respecth/chemkin-demo.yaml`：

```yaml
solver:
  backend: chemkin
  verify: true
  chemkin:
    max_workers: 1
    timeout_seconds: 1800
```

省略 backend 使用 Cantera。可以增加 `version: "252"`；如提供 `ansys_dir` 则也必须提供对应 version，路径指向安装下的 ANSYS 目录。留空时按 PyChemkin 的本机环境变量规则发现安装。此配置只作用于求解子进程，不修改系统设置。不能在数据集覆盖中切换后端；Cantera 的 `adaptive_preconditioned` 不适用于 Chemkin。

```powershell
pyteck-respecth check examples/respecth/chemkin-demo.yaml
pyteck-respecth run examples/respecth/chemkin-demo.yaml
```

支持 PFR、JSR、点火延迟、激波管组分时间历程、自由传播火焰及给温度平焰。YAML 机理需通过官方转换器转换，并通过 Chemkin 预处理；不支持的模型类型明确拒绝。火焰必须提供完整输运数据。原始输入只读，实际使用的输入、版本、单位换算和验证记录保存在结果中。

PFR 沿用等温定压流体微团模型；JSR 沿用等温理想气体和指定停留时间，原生参考体积与实验体积分别记录。点火继续使用文献有效判据，不以默认 Chemkin ignition time 替代。温压、距离、时间、浓度等结果统一为项目 SI 单位；原生 CGS 单位不直接进入评分。

`success` 要求数值验证通过；关闭验证仍为 `unverified`。找不到内部点火峰、许可证失败、超时或原生崩溃均如实保留，绝不自动回退到 Cantera。批量长期只保留预测、验证与端点状态。取消只影响本任务的进程树，已经提交的结果可以恢复。

Chemkin 分析已接入公共分析入口。ROP 使用 Chemkin 原生正逆反应速率，组装与现有 Cantera 同口径的总生成/消耗，并验证原生物种源项守恒；PFR 对完整历程积分。v252 的速率查询按真实接口验证使用摩尔分数，避免 PyChemkin 0.2 封装的基底差异。重复反应只有经参数消歧后才能分析，无法确认的映射明确拒绝。

点火敏感性只计算固定时刻温度，原生 CFD API 的 ASEN 工作区不足时采用官方 GenericClosed 求解器及 GetSolution 输出原生系数，不采用逐反应扰动。已通过三条反应子集的公共入口真实测试。原生导出可能漏列，请求反应未完整输出时明确报错，不补零；`all` 仍可能因此被拒绝。PFR/profile 物种和浓度适配、完整矩阵复用尚未完成真实验收，火焰敏感性尚未接入，不应视为全类型分析完成。原生输出、CKCSV 与所提取矩阵随分析结果保存。

查看、评分、绘图和保存 Chemkin 模拟结果保持可用。保存项目物化原生输入依赖，不打包商业安装或许可证；离线查看已存报告无需安装 Chemkin，重算需可用运行环境。分析验收与未完成项见 `docs/validation/chemkin-analysis-validation.json`。

比较两个后端时分别运行两份配置，并给机理使用不同展示 ID（例如 `model-cantera` / `model-chemkin`），再使用现有结果合并功能，避免同一测量重复计分。缓存严格区分引擎和实际版本。

实际可用性以 `docs/validation/chemkin-backend-validation.json` 的逐类型真实测试记录为准。Mock 测试通过不能代表本机许可证或六类求解都可用。

2026-11-05 本机验证：PyChemkin 0.2.0 配合 Ansys v252，启用项目的气相兼容加载后，PFR、点火延迟、组分时间历程和自由传播火焰四类真实算例均通过与 Cantera 的对比。v252 的 JSR 原生求解发生内存访问错误，已阻止使用；给温度平焰的 PyChemkin 接口要求 v261 以上，也在预检查中阻止。v261 的实际求解尚未验证。

兼容加载只在一次性原生子进程中生效，不修改 PyChemkin 包、Ansys 安装或 DLL。对于明确列出的可选符号，允许导入时登记 ctypes 签名；一旦调用缺失函数即报 `unsupported_native_api`，不返回伪造数据。必需的未识别符号仍会导致加载失败。气相时间历程直接通过原生 `KINAll0D_GetGasSolnResponse` 读取，避免 PyChemkin 自动计算项目不使用的 heat-release/thermicity 诊断。返回的组分和 SI 单位仍检查有效性，并执行数值加严验证。

`doctor` 的 `available` 表示至少一类模型可加载，`capabilities` 和 `capability_reasons` 列出模型限制，`compatibility.missing_symbols` 列出缺失的原生函数。单次 `doctor` 不进行求解，`native_solvers_validated: false` 不代表失败，也不构成求解正确性证明；真实验收结果见验证 JSON。兼容模式版本、缺失符号及适配器源码进入缓存身份，运行元数据和 HDF5 记录兼容模式。

重新执行真实验证：

```powershell
$env:PYTECK_CHEMKIN_INTEGRATION = "1"
python -m pytest -m chemkin_integration tests/test_chemkin_integration.py
```
