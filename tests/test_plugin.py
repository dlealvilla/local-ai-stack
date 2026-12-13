import io
import json
import os
import threading
import unittest
import urllib.request
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from core.config import load_config
from core.hardware import (
    build_compute_profile,
    cpu_model_from_proc,
    get_cpu_model,
    get_storage,
    inspect_hardware,
)
from local_ai_stack.agent_info import build_agent_info
from local_ai_stack.cli import execute
from local_ai_stack.config import load_plugin_config
from local_ai_stack.doctor import build_doctor_report, format_doctor_report
from local_ai_stack.init_agent import END, START, init_agent
from local_ai_stack.snippets import SNIPPETS


class PluginConfigTests(unittest.TestCase):
    def test_server_mode_config_stays_on_vllm_defaults(self):
        config = load_config()
        self.assertEqual("vllm", config["inference"]["provider"])
        self.assertEqual("builtin_proxy", config["gateway"]["provider"])
        self.assertNotIn("serve_model_list", config["gateway"])
        self.assertNotIn("request_usage_on_stream", config["gateway"])
        self.assertNotIn("api_key", config["gateway"])

    def test_plugin_config_does_not_depend_on_the_repo_toml(self):
        with TemporaryDirectory() as tmp:
            previous = os.getcwd()
            os.chdir(tmp)
            try:
                config = load_plugin_config()
            finally:
                os.chdir(previous)
        self.assertEqual("lightweight", config["platform"]["stage"])
        self.assertTrue(config["gateway"]["serve_model_list"])
        self.assertTrue(config["gateway"]["request_usage_on_stream"])
        self.assertTrue(config["platform"]["data_root"])
        self.assertNotEqual("", config["platform"]["data_root"])


class AgentInfoTests(unittest.TestCase):
    def test_json_shape(self):
        with patch("local_ai_stack.agent_info.detect", return_value=None):
            info = build_agent_info(load_plugin_config(), probe=True)
        self.assertEqual("local-ai-stack", info["name"])
        self.assertTrue(info["endpoint"]["base_url"].endswith("/v1"))
        self.assertEqual("local-llm", info["endpoint"]["model_alias"])
        self.assertIn("chat_completions", info["capabilities"])
        self.assertIsNone(info["limits"]["tokens_per_second"])
        self.assertTrue(info["limits"]["cpu_fallback"])
        self.assertIsNone(info["backend"])
        self.assertIn("local_ai_chat", info["capabilities"]["mcp"])

    def test_cli_prints_json(self):
        buffer = io.StringIO()
        with patch("sys.stdout", buffer), patch("local_ai_stack.agent_info.detect", return_value=None):
            code = execute(["agent-info", "--json"])
        self.assertEqual(0, code)
        payload = json.loads(buffer.getvalue())
        self.assertEqual("local-llm", payload["endpoint"]["model_alias"])


class DoctorTests(unittest.TestCase):
    def test_cpu_only_linux_profile_is_supported(self):
        hardware = {
            "operating_system": "Linux",
            "architecture": "x86_64",
            "cpu_model": "Test CPU",
            "cpu_cores": 2,
            "ram_total_gb": 8.0,
            "compute": build_compute_profile("Linux", "x86_64", []),
        }
        with patch("local_ai_stack.doctor.detect", return_value=None), patch(
            "local_ai_stack.doctor.binary_available",
            return_value=False,
        ):
            report = build_doctor_report(hardware, probe=True)
        self.assertTrue(report["ready"])
        text = format_doctor_report(report)
        self.assertIn("CPU fallback", text)
        self.assertIn("not running", text)

    def test_cli_on_this_machine(self):
        buffer = io.StringIO()
        with patch("sys.stdout", buffer):
            code = execute(["doctor"])
        self.assertIn(code, (0, 1))
        self.assertIn("Local AI Stack doctor", buffer.getvalue())


class InitAgentTests(unittest.TestCase):
    def test_writes_agent_files_once(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "AGENTS.md").write_text("# App\n\nExisting notes.\n", encoding="utf-8")
            first = init_agent(root)
            second = init_agent(root)
            self.assertEqual(first, second)
            text = (root / "AGENTS.md").read_text(encoding="utf-8")
            self.assertEqual(1, text.count(START))
            self.assertEqual(1, text.count(END))
            self.assertIn("Existing notes.", text)
            self.assertIn("local-llm", text)
            skill = (root / ".claude" / "skills" / "local-ai" / "SKILL.md").read_text(encoding="utf-8")
            self.assertIn("name: local-ai", skill)
            rule = (root / ".cursor" / "rules" / "local-ai.mdc").read_text(encoding="utf-8")
            self.assertIn("alwaysApply: true", rule)
            self.assertIn("local-ai-stack", rule)

    def test_cli_missing_directory(self):
        buffer = io.StringIO()
        with patch("sys.stderr", buffer):
            code = execute(["init-agent", "--path", "/tmp/does-not-exist-local-ai-stack"])
        self.assertEqual(1, code)
        self.assertIn("not found", buffer.getvalue())


class ServeFailureTests(unittest.TestCase):
    def test_serve_tells_you_when_nothing_is_listening(self):
        error = io.StringIO()
        with patch("sys.stderr", error):
            code = execute([
                "serve",
                "--no-start",
                "--upstream",
                "http://127.0.0.1:9",
            ])
        self.assertEqual(1, code)
        self.assertIn("No local AI backend is running", error.getvalue())


class HardwareProfileTests(unittest.TestCase):
    def test_proc_cpu_model_and_profiles(self):
        self.assertEqual(
            "Test CPU",
            cpu_model_from_proc("processor\t: 0\nmodel name\t: Test CPU\n"),
        )
        self.assertEqual("cpu", build_compute_profile("Linux", "x86_64", [])["recommended_backend"])
        apple = build_compute_profile("Darwin", "arm64", [])
        self.assertEqual("metal", apple["recommended_backend"])
        self.assertTrue(apple["apple_silicon"])
        self.assertFalse(apple["nvidia_gpu"])
        nvidia = build_compute_profile("Linux", "x86_64", [{"vendor": "nvidia"}])
        self.assertEqual("cuda", nvidia["recommended_backend"])

    def test_darwin_cpu_model_uses_sysctl(self):
        with patch("core.hardware.platform.system", return_value="Darwin"), patch(
            "core.hardware._sysctl",
            return_value="Apple M-series",
        ):
            self.assertEqual("Apple M-series", get_cpu_model())

    def test_inspect_hardware_adds_compute_without_dropping_gpus(self):
        profile = inspect_hardware()
        self.assertIn("gpus", profile)
        self.assertIn("compute", profile)
        self.assertIn(profile["compute"]["recommended_backend"], {"cpu", "cuda", "metal"})

    def test_storage_uses_the_working_directory_when_workspace_is_missing(self):
        real_isdir = os.path.isdir

        def isdir(path):
            if path == "/workspace":
                return False
            return real_isdir(path)

        with patch.dict(os.environ, {}, clear=False), patch(
            "core.hardware.os.path.isdir",
            side_effect=isdir,
        ), patch("core.hardware.os.getcwd", return_value="/tmp"):
            os.environ.pop("AI_DATA_ROOT", None)
            storage = get_storage()
        self.assertEqual("/tmp", storage["path"])
        self.assertGreater(storage["total_gb"], 0)

        with self.assertRaises(FileNotFoundError):
            get_storage("/no/such/local-ai-stack-path")


class SnippetTests(unittest.TestCase):
    def test_readme_contains_the_sdk_snippets(self):
        readme = Path("README.md").read_text(encoding="utf-8")
        self.assertIn("## For AI agents and apps", readme)
        for name, snippet in SNIPPETS.items():
            with self.subTest(name=name):
                self.assertIn(snippet.strip(), readme)
        self.assertIn("OPENAI_API_BASE", readme)
        self.assertIn("createOpenAICompatible", readme)
        self.assertIn("ChatOpenAI", readme)


class ServeAgainstFakeBackendTests(unittest.TestCase):
    def test_serve_fronts_a_running_backend(self):
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

        from local_ai_stack.cli import command_serve

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path.startswith("/live"):
                    body = b'{"status":"ok"}'
                else:
                    body = json.dumps({
                        "object": "list",
                        "data": [{"id": "qwen3:0.6b", "object": "model", "owned_by": "ollama"}],
                    }).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format, *args):
                return

        upstream = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        upstream_thread = threading.Thread(target=upstream.serve_forever, daemon=True)
        upstream_thread.start()
        self.addCleanup(upstream.shutdown)
        self.addCleanup(lambda: upstream_thread.join(timeout=5))
        self.addCleanup(upstream.server_close)

        holder = {}

        def capture(config, identity):
            from gateway_service.server import create_gateway_server
            server, retention = create_gateway_server(config, identity)
            holder["server"] = server
            return server, retention

        import argparse
        args = argparse.Namespace(
            host="127.0.0.1",
            port=0,
            upstream=f"http://127.0.0.1:{upstream.server_address[1]}",
            model=None,
            api_key=None,
            config=None,
            pull=False,
            no_start=True,
        )
        output = io.StringIO()
        with patch("local_ai_stack.cli.create_gateway_server", capture), patch("sys.stdout", output):
            thread = threading.Thread(target=command_serve, args=(args,), daemon=True)
            thread.start()
            deadline = __import__("time").time() + 5
            while "server" not in holder and __import__("time").time() < deadline:
                __import__("time").sleep(0.02)
            self.assertIn("server", holder)
            port = holder["server"].server_address[1]
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/v1/models", timeout=2) as response:
                payload = json.loads(response.read().decode("utf-8"))
            holder["server"].shutdown()
            thread.join(timeout=5)
        ids = [item["id"] for item in payload["data"]]
        self.assertIn("local-llm", ids)
        self.assertIn("qwen3:0.6b", ids)
        self.assertIn("base URL:", output.getvalue())


if __name__ == "__main__":
    unittest.main()
