"""Pull token counts out of JSON bodies and OpenAI-style SSE streams."""

import json


_USAGE_KEYS = (
    "prompt_tokens",
    "completion_tokens",
    "total_tokens",
    "input_tokens",
    "output_tokens",
)


def normalize_usage(usage):
    if not isinstance(usage, dict):
        return None

    input_tokens = usage.get("prompt_tokens", usage.get("input_tokens"))
    output_tokens = usage.get("completion_tokens", usage.get("output_tokens"))
    total_tokens = usage.get("total_tokens")

    if (
        total_tokens is None
        and isinstance(input_tokens, int)
        and isinstance(output_tokens, int)
    ):
        total_tokens = input_tokens + output_tokens

    if input_tokens is None and output_tokens is None and total_tokens is None:
        return None

    return {
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "total_tokens": total_tokens,
    }


def extract_usage(payload):
    """Return token counts from one JSON object, or None."""

    if not isinstance(payload, dict):
        return None

    usage = payload.get("usage")
    if isinstance(usage, dict) and any(key in usage for key in _USAGE_KEYS):
        return normalize_usage(usage)

    if "prompt_eval_count" in payload or "eval_count" in payload:
        return normalize_usage({
            "prompt_tokens": payload.get("prompt_eval_count"),
            "completion_tokens": payload.get("eval_count"),
        })

    return None


def usage_from_json_bytes(captured):
    if not captured:
        return None
    try:
        payload = json.loads(captured.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
    return extract_usage(payload)


class StreamUsageParser:
    """
    Incremental SSE parser.

    OpenAI-compatible servers put usage on a later `data:` line, often
    only when the request asked for it. The last usage object wins.
    """

    def __init__(self, max_buffer=1_000_000):
        self.max_buffer = max_buffer
        self._buffer = b""
        self.usage = None

    def feed(self, chunk):
        if not chunk:
            return
        self._buffer += chunk
        if len(self._buffer) > self.max_buffer and b"\n" not in self._buffer:
            self._buffer = self._buffer[-self.max_buffer:]
        while b"\n" in self._buffer:
            line, self._buffer = self._buffer.split(b"\n", 1)
            self._consume_line(line)

    def finish(self):
        if self._buffer.strip():
            self._consume_line(self._buffer)
        self._buffer = b""
        return self.usage

    def _consume_line(self, line):
        text = line.strip().decode("utf-8", "replace")
        if not text.startswith("data:"):
            return
        data = text[5:].strip()
        if not data or data == "[DONE]":
            return
        try:
            payload = json.loads(data)
        except json.JSONDecodeError:
            return
        usage = extract_usage(payload)
        if usage is not None:
            self.usage = usage
