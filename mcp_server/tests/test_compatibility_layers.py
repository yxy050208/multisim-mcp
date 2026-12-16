"""Contract tests for independent client, model and EDA configuration."""
import ast
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from multisim_mcp import client_profiles, platform_profiles, provider_config
from multisim_mcp.connections import render_client_config
from multisim_mcp.platform_profiles import PLATFORM_PROFILES, connection_name


class CompatibilityLayersTest(unittest.TestCase):
    def test_layers_do_not_import_each_other_or_the_composer(self):
        modules = (client_profiles, platform_profiles, provider_config)
        forbidden = {module.__name__.split(".")[-1] for module in modules} | {"connections", "cli"}
        for module in modules:
            tree = ast.parse(Path(module.__file__).read_text(encoding="utf8"))
            for node in ast.walk(tree):
                if isinstance(node, (ast.Import, ast.ImportFrom)):
                    names = [item.name for item in node.names]
                    names.append(getattr(node, "module", None) or "")
                    for name in names:
                        self.assertFalse(forbidden.intersection(name.split(".")), (module, name))

    def test_host_platform_matrix(self):
        runtime = {"PYTHONPATH": "source", "HUNYUAN_API_KEY": "hidden",
                   "MULTISIM_MCP_KICAD_CLI": "only-kicad", "MULTISIM_MCP_EWD": "only-native"}
        for client, profile in client_profiles.HOSTS.items():
            for platform in ("all", *PLATFORM_PROFILES):
                with self.subTest(client=client, platform=platform):
                    config = render_client_config(client, platform=platform, worker_python="worker",
                                                  template_dir="private", runtime_environment=runtime)
                    native = platform in ("all", "multisim")
                    self.assertNotIn("hidden", config)
                    self.assertIn("source", config)
                    self.assertIn("MULTISIM_MCP_PLATFORM", config)
                    self.assertEqual("only-kicad" in config, platform in ("all", "kicad"))
                    for key in ("only-native", "MULTISIM_MCP_WORKER_PYTHON", "MULTISIM_MCP_TEMPLATE_DIR"):
                        self.assertEqual(key in config, native)
                    self.assertEqual("COMPACT_TRANSIENT" in config, native and profile.compact)
                    if profile.format == "json":
                        self.assertEqual(list(json.loads(config)["mcpServers"]), [connection_name(platform)])

    @patch.dict(os.environ, {"HUNYUAN_API_KEY": "hidden", "HUNYUAN_MODEL": "unexpected"})
    def test_model_only_affects_host_settings(self):
        for platform in PLATFORM_PROFILES:
            base = json.loads(render_client_config("qwen", platform=platform))
            legacy = render_client_config("混元", platform=platform)
            self.assertEqual(legacy, render_client_config("qwen", platform=platform, model_provider="hunyuan"))
            self.assertNotIn("hidden", legacy)
            self.assertNotIn("unexpected", legacy)
            self.assertIn("HUNYUAN_API_KEY", legacy)
            for provider in provider_config.MODEL_PROVIDERS:
                endpoint = "https://example.org/v1" if provider in ("openai-compatible", "qwen") else None
                result = json.loads(render_client_config("qwen-code", platform=platform,
                                                        model_provider=provider, model_id="example",
                                                        model_base_url=endpoint))
                self.assertEqual(result["mcpServers"], base["mcpServers"])
                self.assertEqual(result["model"]["name"], "example")

    def test_install_and_source_generator_use_same_model(self):
        import install
        from tools.generate_agent_config import render_config

        with tempfile.TemporaryDirectory() as directory, patch("install.subprocess.run"), patch("sys.stdout"):
            self.assertEqual(install.main(["kicad", "--client", "qwen", "--model-provider", "hunyuan",
                                           "--output-dir", directory]), 0)
            installed = json.loads((Path(directory) / "eda-kicad.json").read_text(encoding="utf8"))
            generated = json.loads(render_config("qwen", "worker", directory, None,
                                                 platform="kicad", model_provider="hunyuan"))
            for key in ("model", "modelProviders", "security"):
                self.assertEqual(installed[key], generated[key])
            self.assertNotIn("HUNYUAN", json.dumps(installed["mcpServers"]))

    def test_invalid_combinations_fail_before_install(self):
        import install
        with patch("install.subprocess.run") as run, patch("sys.stderr"):
            with self.assertRaises(SystemExit) as error:
                install.main(["kicad", "--client", "workbuddy", "--model-provider", "hunyuan"])
            self.assertEqual(error.exception.code, 2)
            run.assert_not_called()
        for provider, hint in (("grok", "--model-id"), ("qwen", "--model-base-url")):
            with self.assertRaisesRegex(ValueError, hint):
                render_client_config("qwen", model_provider=provider)
        for options in (dict(client="qwen", model_id="unused"),
                        dict(client="hunyuan", model_provider="deepseek"),
                        dict(client="generic", model_provider="hunyuan"),
                        dict(client="qwen", model_provider="openai", model_id="example",
                             model_base_url="https://username:secret@example.org/v1")):
            with self.assertRaises(ValueError):
                render_client_config(**options)
