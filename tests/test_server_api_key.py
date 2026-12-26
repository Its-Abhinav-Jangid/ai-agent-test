import io
import json
import unittest
from unittest.mock import patch

import server


class _FakeHandler(server.AgentRequestHandler):
    """Minimal harness to call _handle_chat without opening a socket."""

    def __init__(self, body: dict):
        self.raw_body = json.dumps(body).encode("utf-8")
        self.headers = {"Content-Length": str(len(self.raw_body))}
        self.rfile = io.BytesIO(self.raw_body)
        self.responses: list[tuple[int, dict]] = []

    def _send_json(self, payload, status: int = 200) -> None:
        self.responses.append((status, payload))


class CustomApiKeyTests(unittest.TestCase):
    def tearDown(self):
        with server.runs_lock:
            server.runs.clear()

    def test_chat_passes_custom_key_without_mutating_config(self):
        fake_config = type(server.CONFIG)(
            gemini_api_key="server-default-key",
            exa_api_key=None,
            myscheme_api_key=None,
            model=server.CONFIG.model,
            exa_url=server.CONFIG.exa_url,
            myscheme_mcp_url=None,
        )
        captured = {}

        def fake_thread(*, target, args, daemon):
            captured["target"] = target
            captured["args"] = args
            class _NoopThread:
                def start(self_inner):
                    pass
            return _NoopThread()

        handler = _FakeHandler({"message": "hello", "gemini_api_key": "  AIzaCustom123  "})
        with patch.object(server, "CONFIG", fake_config), patch.object(
            server.threading, "Thread", side_effect=fake_thread
        ):
            handler._handle_chat()

        self.assertEqual(len(handler.responses), 1)
        status, payload = handler.responses[0]
        self.assertEqual(status, 200)
        self.assertNotIn("AIzaCustom123", json.dumps(payload))
        self.assertEqual(captured["args"][3], "AIzaCustom123")
        self.assertEqual(fake_config.gemini_api_key, "server-default-key")

    def test_chat_uses_none_when_custom_key_omitted(self):
        fake_config = type(server.CONFIG)(
            gemini_api_key="server-default-key",
            exa_api_key=None,
            myscheme_api_key=None,
            model=server.CONFIG.model,
            exa_url=server.CONFIG.exa_url,
            myscheme_mcp_url=None,
        )
        captured = {}

        def fake_thread(*, target, args, daemon):
            captured["args"] = args
            class _NoopThread:
                def start(self_inner):
                    pass
            return _NoopThread()

        handler = _FakeHandler({"message": "hello"})
        with patch.object(server, "CONFIG", fake_config), patch.object(
            server.threading, "Thread", side_effect=fake_thread
        ):
            handler._handle_chat()

        self.assertEqual(handler.responses[0][0], 200)
        self.assertIsNone(captured["args"][3])

    def test_chat_rejects_when_no_server_or_custom_key(self):
        fake_config = type(server.CONFIG)(
            gemini_api_key=None,
            exa_api_key=None,
            myscheme_api_key=None,
            model=server.CONFIG.model,
            exa_url=server.CONFIG.exa_url,
            myscheme_mcp_url=None,
        )
        handler = _FakeHandler({"message": "hello"})
        with patch.object(server, "CONFIG", fake_config):
            handler._handle_chat()

        self.assertEqual(handler.responses[0][0], 400)
        self.assertIn("No Gemini API key", handler.responses[0][1]["error"])

    def test_chat_rejects_invalid_custom_key_formats(self):
        fake_config = type(server.CONFIG)(
            gemini_api_key="server-default-key",
            exa_api_key=None,
            myscheme_api_key=None,
            model=server.CONFIG.model,
            exa_url=server.CONFIG.exa_url,
            myscheme_mcp_url=None,
        )
        for bad_value in [123, "bad key with spaces", "a" * 513]:
            with self.subTest(bad_value=bad_value):
                handler = _FakeHandler({"message": "hello", "gemini_api_key": bad_value})
                with patch.object(server, "CONFIG", fake_config):
                    handler._handle_chat()
                self.assertEqual(handler.responses[0][0], 400)


if __name__ == "__main__":
    unittest.main()
