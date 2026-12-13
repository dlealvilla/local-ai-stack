import json
import unittest

from gateway_service.usage_capture import (
    StreamUsageParser,
    extract_usage,
    usage_from_json_bytes,
)


class UsageCaptureTests(unittest.TestCase):
    def test_openai_json_usage(self):
        payload = {
            "usage": {
                "prompt_tokens": 3,
                "completion_tokens": 1,
                "total_tokens": 4,
            }
        }
        self.assertEqual(
            {
                "input_tokens": 3,
                "output_tokens": 1,
                "total_tokens": 4,
            },
            extract_usage(payload),
        )

    def test_input_output_aliases_and_missing_total(self):
        usage = extract_usage({
            "usage": {"input_tokens": 2, "output_tokens": 2}
        })
        self.assertEqual(4, usage["total_tokens"])

    def test_ollama_native_counts(self):
        usage = extract_usage({"prompt_eval_count": 4, "eval_count": 6})
        self.assertEqual(4, usage["input_tokens"])
        self.assertEqual(6, usage["output_tokens"])
        self.assertEqual(10, usage["total_tokens"])

    def test_zero_tokens_are_kept(self):
        usage = extract_usage({"usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}})
        self.assertEqual(0, usage["input_tokens"])
        self.assertEqual(0, usage["total_tokens"])

    def test_sse_usage_survives_split_chunks(self):
        raw = (
            b'data: {"choices":[{"delta":{"content":"Hi"}}]}\n\n'
            b'data: {"choices":[],"usage":{"prompt_tokens":5,"completion_tokens":2,"total_tokens":7}}\n\n'
            b'data: [DONE]\n\n'
        )
        parser = StreamUsageParser()
        for index in range(len(raw)):
            parser.feed(raw[index:index + 1])
        parser.finish()
        self.assertEqual(5, parser.usage["input_tokens"])
        self.assertEqual(2, parser.usage["output_tokens"])
        self.assertEqual(7, parser.usage["total_tokens"])

    def test_json_bytes_ignore_garbage(self):
        self.assertIsNone(usage_from_json_bytes(b"not-json"))
        self.assertIsNone(extract_usage(["nope"]))


if __name__ == "__main__":
    unittest.main()
