"""Local HTTP entry for Mini Jarvis and, later, the watch. Loopback only, with a private token."""
import hmac
import json
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from .config import TRASH

SOURCES = ("mac", "watch")


def make_server(core, port: int, token: str) -> ThreadingHTTPServer:
    class Handler(BaseHTTPRequestHandler):
        timeout = 30

        def allowed(self) -> bool:
            given = self.headers.get("Authorization", "")
            if hmac.compare_digest(given.encode(), f"Bearer {token}".encode()):
                return True
            self.reply(401, {"error": "unauthorized"})
            return False

        def do_GET(self):
            if not self.allowed():
                return None
            parts = urlsplit(self.path)
            if parts.path != "/recent":
                return self.reply(404, {"error": "not_found"})
            try:
                after = int(parse_qs(parts.query).get("after", ["0"])[0])
            except ValueError:
                return self.reply(400, {"error": "bad_request"})
            return self.reply(200, {"messages": core.journal.recent(after, 30), "sections": list(core.sections)})

        def do_POST(self):
            if not self.allowed():
                return None
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= 100_000:
                    raise ValueError
                data = json.loads(self.rfile.read(length))
                if self.path == "/message":
                    return self.reply(200, self.message(data))
                if self.path == "/answer":
                    if type(data["id"]) is not int or not isinstance(data["text"], str):
                        raise ValueError
                    return self.reply(200, {"reply": "ok" if core.answer_project(data["id"], data["text"]) else ""})
                if self.path == "/action":
                    return self.reply(200, {"reply": self.action(data)})
            except (ValueError, KeyError, TypeError, AttributeError):
                return self.reply(400, {"error": "bad_request"})
            except OSError as exc:
                return self.reply(500, {"error": type(exc).__name__})
            return self.reply(404, {"error": "not_found"})

        def message(self, data):
            text, source, projects = data["text"], data.get("source", "mac"), data.get("projects", [])
            key = str(data.get("id") or uuid.uuid4())
            if not isinstance(text, str) or source not in SOURCES or len(key) > 100:
                raise ValueError
            if not isinstance(projects, list) or not all(isinstance(p, str) and len(p) < 120 for p in projects[:40]):
                raise ValueError
            result = core.handle(source, key, text, tuple(projects[:40]))
            return {"reply": result.text, "kind": result.kind, "id": result.message_id}

        def action(self, data):
            message_id = data["id"]
            if type(message_id) is not int:
                raise ValueError
            if data["action"] == "undo":
                return core.move(message_id, TRASH)
            if data["action"] == "move":
                return core.move(message_id, data["section"])
            if data["action"] == "note":
                return core.as_note(message_id)
            raise ValueError

        def reply(self, status: int, data: dict):
            body = json.dumps(data, ensure_ascii=False).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    return ThreadingHTTPServer(("127.0.0.1", port), Handler)
