"""Check import and schema boundaries without a timing threshold."""
import os
from pathlib import Path
import subprocess
import sys
import unittest


class ColdStartTest(unittest.TestCase):
    def child(self, code):
        package = Path(__file__).resolve().parents[1]
        result = subprocess.run([sys.executable, "-B", "-c", code], capture_output=True, timeout=45,
                                env=dict(os.environ, PYTHONPATH=str(package),
                                         MULTISIM_MCP_PLATFORM="all", MULTISIM_MCP_TOOL_PROFILE="full",
                                         MULTISIM_MCP_ON_DEMAND="1"))
        self.assertEqual(result.returncode, 0, result.stderr.decode("utf8", "replace")[-1000:])

    def test_worker_does_not_import_workflow_or_server(self):
        self.child("""
import sys
from multisim_mcp import com_worker
for name in ('job_engine', 'api_contract', 'server'):
    assert 'multisim_mcp.' + name not in sys.modules, name
""")

    def test_serve_does_not_build_offline_cli(self):
        self.child("""
import sys
from multisim_mcp import cli
cli._run_server = lambda: None
assert cli.main(['serve', '--platform', 'multisim', '--on-demand']) == 0
for name in ('cli_boards', 'cli_experiments', 'cli_projects'):
    assert 'multisim_mcp.' + name not in sys.modules, name
""")

    def test_on_demand_defers_schemas_until_first_selection(self):
        self.child("""
import asyncio
from multisim_mcp import server
m = server.mcp
initial = {'runtime_status', 'discover_tools'}
assert {t.name for t in m._tool_manager.list_tools()} == initial
assert set(m._deferred) == server._WINDOW.allowed - initial
async def check():
    offset = 0
    while offset is not None:
        page = server._WINDOW.search('*', offset)
        m.register_visible(page['tools'])
        m.register_visible(page['tools'])
        assert {t.name for t in await m.list_tools()} == server._WINDOW.visible
        offset = page['next_offset']
    assert not m._deferred
asyncio.run(check())
""")
