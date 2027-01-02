"""Optional single-model Codex relay for a dedicated internal Docker bridge."""

import http.client
import json
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer

LIMIT = 2_000_000


def text_request(payload, model):
    body = json.loads(payload)
    if (
        not isinstance(body, dict)
        or body.get("model") != model
        or body.get("store") is not False
        or not isinstance(body.get("input"), list)
        or body.get("stream") is not True
    ):
        return False
    # Reject remote references, attachments, provider-side tools and background jobs.
    if any(body.get(k) for k in ("background", "previous_response_id", "conversation", "prompt")):
        return False
    if any(tool.get("type") not in ("function", "custom", "namespace") for tool in body.get("tools", [])):
        return False
    # Codex may advertise its local tools as a separate developer input.
    # Never forward tool definitions or a tool invocation to the backend.
    body["input"] = [v for v in body["input"] if v.get("type") != "additional_tools"]
    if not body["input"]:
        return False
    for field in ("tools", "tool_choice", "parallel_tool_calls"):
        body.pop(field, None)
    for item in body["input"]:
        if item.get("type") != "message" or any(
            part.get("type") not in ("input_text", "output_text") for part in item["content"]
        ):
            return False
    return json.dumps(body, ensure_ascii=False).encode()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass  # No request or response logs.

    def do_POST(self):
        self.connection.settimeout(260)
        if self.path != "/v1/responses" or self.headers.get("Transfer-Encoding"):
            self.send_error(403)
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= LIMIT:
                self.send_error(413)
                return
            payload = self.rfile.read(length)
            payload = text_request(payload, self.server.model)
            if not payload:
                self.send_error(403)
                return
        except (ValueError, KeyError, TypeError, AttributeError):
            self.send_error(400)
            return
        conn = http.client.HTTPSConnection("router.yeying.pub", timeout=250)
        try:
            conn.request(
                "POST",
                "/v1/responses",
                body=payload,
                headers={
                    "Authorization": "Bearer " + self.server.credential,
                    "Content-Type": "application/json",
                    "Accept": "text/event-stream",
                },
            )
            response = conn.getresponse()
            if response.status != 200:
                self.send_error(response.status if 400 <= response.status < 600 else 502)
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            while data := response.read1(16384):
                self.wfile.write(data)
        finally:
            conn.close()


if __name__ == "__main__":
    address, port, model = sys.argv[1:]
    key = sys.stdin.readline().strip()
    if not key or not key.isascii() or not key.isprintable():
        sys.exit("Invalid gateway credential")
    with HTTPServer((address, int(port)), Handler) as server:
        server.credential = key
        server.model = model
        server.serve_forever()
