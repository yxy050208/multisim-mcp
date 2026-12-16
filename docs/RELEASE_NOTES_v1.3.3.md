# EDA-mcp 1.3.3

## 中文

安装名沿用 `multisim-mcp`，DSH 插件沿用 `multisim-mcp-dsh-plugin`，原有 MCP 客户端配置可沿用。

- Multisim 增加实际连接检查、工程绑定、截图及仿真异常诊断。原生操作在隔离桌面的专属 worker 中进行，不能确认会话归属时停止。
- AI 客户端、模型提供方和 EDA 平台分别配置。支持按需分页发现工具。提供客户端配置不代表已在每个账号环境完成端到端验证。
- 支持在工程副本上按增益、频响、负载和容差目标验收及复验。结果取决于所选平台、授权模型和分析类型。
- [C11 实验工程](../examples/plane-sar/C11.md)随源码提供。Python 包包含回读网格和复验逻辑。65 °C 原厂模型未收敛，兼容模型末段纹波 0.709 mVpp，超过 0.5 mVpp。ADC 四帧平均达标，单帧超限。禁止据此认定实板合格。C12 不在本版范围内。

请先核对 SHA256SUMS.txt。请在独立虚拟环境用同版 wheel 升级前端和 32 位 worker。DSH 按[本地安装说明](../integrations/deepseek-harness/README.md)加载同版 tgz。升级后，在 1.3.3 源码目录使用同版环境运行 `python tools/bootstrap_local_component_pack.py --output <新目录>`，将 MULTISIM_MCP_TEMPLATE_DIR 指向新目录。回退时恢复旧模板路径。保留原有配置和 1.3.2 安装包。回退时恢复前端、worker、插件及依赖快照，重启对应测试 profile，核对两代协议的工具清单和 runtime_status。

## English

EDA-mcp 1.3.3 preserves the Python, CLI, MCP Registry and DSH identifiers. It adds isolated Multisim sessions, explicit project binding, failure diagnostics, opt-in tool discovery and circuit acceptance on copies. Keep existing client settings. Regenerate the licensed template pack in a new directory, point MULTISIM_MCP_TEMPLATE_DIR to it and keep the original directory for rollback. Verify the checksums and install matching frontend, worker and plugin archives in an isolated environment. Restore all three components and the dependency snapshot together for rollback.

[C11](../examples/plane-sar/C11.md) is experimental. The original 65 °C model failed to converge, the compatibility run exceeded the ripple limit and individual ADC frames exceeded the error budget. No hardware qualification is implied. C12 is deferred.

## 模型与授权 / External assets

NI 样板和提取模板、TI SPICE 与 IBIS 文件、LTspice 库由使用者在获得相应授权的本机提供。仓库、Python 包与 DSH 插件不附这些厂商文件。模型标识、摘要与本地兼容处理不授予复制、修改或转发许可。使用前核对随附条款及具体用途，尤其是兼容处理和模型导出的限制。参考 [TI 使用条款](https://www.ti.com/en-us/legal/terms-conditions/terms-of-use)和[技术资源说明](https://www.ti.com/en-us/legal/important-notice-and-disclaimer)。

Supply licensed models and Multisim samples locally. The project license covers project code only. Verify vendor terms before use, adaptation or export. Digest checks identify files and convey no license.
