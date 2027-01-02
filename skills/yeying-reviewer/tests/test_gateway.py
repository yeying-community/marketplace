"""Only the configured Codex Responses request may leave the internal network."""

import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "assets"))
from router_gateway import text_request


class RouterGatewayTests(unittest.TestCase):
    def test_text_only(self):
        payload = {
            "model": "example",
            "input": [{"type": "message", "content": [{"type": "input_text", "text": "ok"}]}],
            "stream": True,
            "store": False,
            "tools": [{"type": "function"}],
        }
        self.assertTrue(text_request(json.dumps(payload), "example"))
        codex = payload | {"input": [{"type": "additional_tools"}, *payload["input"]]}
        clean = json.loads(text_request(json.dumps(codex), "example"))
        self.assertNotIn("tools", clean)
        self.assertEqual(clean["input"], payload["input"])
        for update in (
            {"model": "other"},
            {"store": True},
            {"previous_response_id": "id"},
            {"tools": [{"type": "web_search"}]},
            {"input": [{"type": "file_search_call"}]},
            {"input": [{"type": "message", "content": [{"type": "input_image"}]}]},
        ):
            self.assertFalse(text_request(json.dumps(payload | update), "example"))
