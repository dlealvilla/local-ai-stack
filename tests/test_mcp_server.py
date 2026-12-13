import io
import json
import unittest

from local_ai_stack.mcp_server import (
    TOOLS,
    handle_rpc,
    read_message,
    write_message,
)


class FakeServices:
    def __init__(self):
        self.chat_arguments = None

    def status(self):
        return {"endpoint": {"base_url": "http://127.0.0.1:4000/v1"}, "gateway_live": False}

    def models(self):
        return {"object": "list", "data": [{"id": "local-llm"}]}

    def chat(self, arguments):
        self.chat_arguments = arguments
        if not arguments.get("message") and not arguments.get("messages"):
            raise RuntimeError("Pass message or messages.")
        return {"choices": [{"message": {"content": "Hi"}}]}


class McpServerTests(unittest.TestCase):
    def test_initialize_list_and_chat(self):
        services = FakeServices()
        initialized = handle_rpc({
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"protocolVersion": "2024-11-05"},
        }, services)
        self.assertEqual("2024-11-05", initialized["result"]["protocolVersion"])
        self.assertIsNone(handle_rpc({
            "jsonrpc": "2.0",
            "method": "notifications/initialized",
        }, services))

        listed = handle_rpc({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}, services)
        names = [tool["name"] for tool in listed["result"]["tools"]]
        self.assertEqual([tool["name"] for tool in TOOLS], names)
        self.assertEqual(
            ["local_ai_status", "local_ai_models", "local_ai_chat"],
            names,
        )

        status = handle_rpc({
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "local_ai_status", "arguments": {}},
        }, services)
        self.assertIn("4000", status["result"]["content"][0]["text"])

        chat = handle_rpc({
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {"name": "local_ai_chat", "arguments": {"message": "Hello"}},
        }, services)
        self.assertFalse(chat["result"]["isError"])
        self.assertEqual("Hello", services.chat_arguments["message"])
        body = json.loads(chat["result"]["content"][0]["text"])
        self.assertEqual("Hi", body["choices"][0]["message"]["content"])

    def test_chat_error_is_a_tool_result(self):
        failed = handle_rpc({
            "jsonrpc": "2.0",
            "id": 5,
            "method": "tools/call",
            "params": {"name": "local_ai_chat", "arguments": {}},
        }, FakeServices())
        self.assertTrue(failed["result"]["isError"])
        self.assertIn("Pass message", failed["result"]["content"][0]["text"])

    def test_stdio_framing_round_trip(self):
        message = {"jsonrpc": "2.0", "id": 7, "method": "ping"}
        buffer = io.BytesIO()
        write_message(buffer, message)
        buffer.seek(0)
        self.assertEqual(message, read_message(buffer))
        response = handle_rpc(message, FakeServices())
        self.assertEqual({}, response["result"])


if __name__ == "__main__":
    unittest.main()
