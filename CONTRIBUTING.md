# Contributing

Contributions are welcome, especially for component templates, deterministic
layout, simulation measurements, installation diagnostics, and redistributable
test fixtures.

## Development rules

1. Do not commit NI executables, DLLs, license material, installed samples, or
   third-party designs without documented redistribution permission.
2. Keep unrestricted command execution disabled by default.
3. Add a COM-free unit test for deterministic logic.
4. For COM behavior, record the Multisim version and attach a sanitized result
   manifest rather than proprietary source files.
5. Run the unit suite and build/install the wheel before submitting a change.

From the repository root, activate a Python 3.10+ environment and run the following commands in PowerShell. Native Multisim checks also need a licensed installation, its local template pack and a 32-bit worker.

```powershell
python -m pip install -e ./mcp_server build
python -m unittest discover -s mcp_server/tests -t mcp_server
python -m build --outdir dist mcp_server
$version = python -c "from importlib.metadata import version; print(version('multisim-mcp'))"
python tools/check_mcp_package.py --dist dist --version $version
$wheel = Get-ChildItem "dist/multisim_mcp-$version-*.whl"
python -m pip install --force-reinstall --no-deps $wheel.FullName
multisim-mcp --help
```

For the relevant commands and reference circuits, see the development roadmap and the backend compatibility matrix. [Roadmap](docs/ROADMAP_TO_2.0.md) · [Backend evidence](docs/EDA_COMPATIBILITY.md) · [Release checks](docs/RELEASE_CHECKLIST.md)

Generated schematic support must be labelled experimental until the design can
be opened, enumerated, exported, and simulated through a reproducible test.

## Declarative component adapters

Prefer a portable adapter when a contribution can be expressed using ordinary
SPICE primitives. Start from
[`docs/component-adapter.example.json`](docs/component-adapter.example.json),
add COM-free expansion and boundary tests, and update
[`docs/COMPATIBILITY.md`](docs/COMPATIBILITY.md). Adapter packs must not contain
executable code, external-file directives, extracted NI XML, or vendor models
without explicit redistribution permission. See
[`docs/COMPONENT_ADAPTERS.md`](docs/COMPONENT_ADAPTERS.md) for the interface.

## 零桌面干扰与低 Token 开销

- 交付给用户的功能禁止模拟键鼠、激活窗口、读取桌面或依赖人工点选。优先采用文件、后台接口与隔离进程。无法确认工程归属时停止操作，返回具体原因。
- 禁止停止他人的仿真、覆盖未保存工程或在超时后自动重放写操作。新增原生工作流须测试并发、超时、失效绑定和清理范围。
- 默认在本机完成探针匹配、数值计算与结果核验。只返回有界摘要，按需提供完整数据。评审记录调用次数、响应字节与测量条件，未实际分词时不声称节省了具体 Token 数。
