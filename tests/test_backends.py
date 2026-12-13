import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory

from local_ai_stack.backends import (
    BackendNotFound,
    classify_backend,
    ensure_backend,
    llama_server_command,
    ollama_pull_command,
    ollama_serve_command,
    probe_url,
)


class ProbeHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path == "/v1/models" and not self.server.tags_only:
            self._json({
                "object": "list",
                "data": [{"id": "qwen3:0.6b", "object": "model"}],
            })
            return
        if path == "/api/tags":
            self._json({"models": [{"name": "qwen3:0.6b"}]})
            return
        self.send_response(404)
        self.end_headers()

    def _json(self, payload):
        body = json.dumps(payload).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format, *args):
        return


class BackendTests(unittest.TestCase):
    def test_cpu_llama_server_command_disables_gpu_layers(self):
        cpu = llama_server_command("Qwen/Qwen3-0.6B-GGUF", 8080, cpu=True)
        self.assertIn("-ngl", cpu)
        self.assertEqual("0", cpu[cpu.index("-ngl") + 1])
        self.assertIn("--no-mmproj", cpu)
        gpu = llama_server_command("Qwen/Qwen3-0.6B-GGUF", 8080, cpu=False)
        self.assertNotIn("-ngl", gpu)
        self.assertEqual(["ollama", "serve"], ollama_serve_command())
        self.assertEqual(["ollama", "pull", "qwen3:0.6b"], ollama_pull_command("qwen3:0.6b"))

    def test_classify_known_ports(self):
        self.assertEqual("ollama", classify_backend("http://127.0.0.1:11434", tags_ok=False))
        self.assertEqual("lmstudio", classify_backend("http://127.0.0.1:1234", tags_ok=False))
        self.assertEqual("llama-server", classify_backend("http://127.0.0.1:9931", tags_ok=False))
        self.assertEqual("ollama", classify_backend("http://127.0.0.1:9", tags_ok=True))

    def test_probe_openai_models_and_ollama_tags(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), ProbeHandler)
        server.tags_only = False
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.shutdown)
        self.addCleanup(lambda: thread.join(timeout=5))
        self.addCleanup(server.server_close)
        base = f"http://127.0.0.1:{server.server_address[1]}"
        backend = probe_url(base, timeout=1)
        self.assertEqual(["qwen3:0.6b"], backend.models)
        self.assertTrue(backend.openai_base_url.endswith("/v1"))

        server.tags_only = True
        tags_backend = probe_url(base, timeout=1)
        self.assertEqual("ollama", tags_backend.kind)
        self.assertEqual(["qwen3:0.6b"], tags_backend.models)

    def test_serve_failure_message_names_the_missing_backend(self):
        with TemporaryDirectory() as tmp:
            with self.assertRaises(BackendNotFound) as caught:
                ensure_backend(
                    upstream="http://127.0.0.1:9",
                    start=False,
                    pull=False,
                    timeout=0.2,
                    log_dir=Path(tmp),
                )
        message = str(caught.exception)
        self.assertIn("No local AI backend is running", message)
        self.assertIn("http://127.0.0.1:9", message)
        self.assertIn("https://ollama.com/download", message)
        self.assertIn("llama-server", message)


if __name__ == "__main__":
    unittest.main()
