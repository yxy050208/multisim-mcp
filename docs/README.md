# Multisim MCP 文档导航

安装与首次运行从仓库首页进入。开发优先级和每项工作的验收条件集中在当前路线图。[中文首页](../README.md) · [English overview](../README.en.md) · [开发路线图](ROADMAP_TO_2.0.md)

| 我想做什么 | 从这里开始 | 可运行的样例或验证记录 |
| --- | --- | --- |
| 安装、连接客户端、诊断运行环境 | [选择 EDA 平台](EDA_INSTALL.md) · [客户端设置](MULTI_CLIENT_INSTALL.md) · [运行时验证](REAL_RUNTIME_VALIDATION.md) | [实验流程](VERIFIED_WORKFLOW.md) |
| 判断某个 EDA 版本能做什么 | [后端操作与版本](EDA_COMPATIBILITY.md) · [Multisim 实机矩阵](COMPATIBILITY.md) | [组件覆盖](COMPONENT_COVERAGE.md) · [版本证据清单](../compatibility/) |
| 增加器件、模型或模板 | [器件适配器](COMPONENT_ADAPTERS.md) · [原生器件接入](NATIVE_COMPONENT_INTEGRATION_GUIDE.md) | [可分发适配器样例](component-adapter.example.json) · [模型来源与限制](SPICE_COMPATIBILITY_AND_PROVENANCE.md) |
| 验证模拟电路和布局 | [组合模拟工作流](COMPOSED_ANALOG_WORKFLOW.md) · [单板布局](SINGLE_BOARD_LAYOUT_OPTIMIZATION.md) | [LM324AJ](THESIS_PLUGIN_ACCEPTANCE_20260909.md) · [2N3904](COMMON_EMITTER_NATIVE_ACCEPTANCE.md) · [桥式整流](RECTIFIER_NATIVE_ACCEPTANCE.md) · [电容优化](RECTIFIER_OPTIMIZATION.md) |
| 开发数字芯片、总线和 PCB | [KiCad 原理图与总线](KICAD_SCHEMATICS.md) · [双板数字回归](MULTIBOARD_DIGITAL_REGRESSION.md) | [移位寄存器总线设计](../examples/kicad/shift-register-bus.json) · [595/165 整板 DRC 与时序复现](../examples/kicad/shift-register-board/README.md) |
| 修改代码或接入新后端 | [模块与数据流](ARCHITECTURE.md) · [共享设计对象和服务](EDA_CORE.md) · [开放后端](OPEN_EDA_BACKENDS.md) | [层次电路基准](../mcp_server/tests/test_hierarchical_design.py) · [贡献与测试](../CONTRIBUTING.md) |
| 准备公开发行 | [发布流程](PUBLISHING.md) · [公开工件范围](OPEN_SOURCE_SCOPE.md) | [发行检查](RELEASE_CHECKLIST.md) · [稳定版 1.3.2](RELEASE_NOTES_v1.3.2.md) · [候选版 1.3.3](RELEASE_NOTES_v1.3.3.md) |

## 历史记录

查某次验收时，按记录中的引擎版本、模板和电路重现。早期设计决策、阶段计划和交接笔记可供追溯。[1.0 路线](ROADMAP_TO_1.0.md) · [1.x 阶段记录](ROADMAP_1_X_HISTORY.md) · [第二阶段计划](PHASE2_PLAN.md) · [2026 年 10 月交接](DEVELOPMENT_HANDOFF.md)
