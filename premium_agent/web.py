"""Chat with the agent in your browser:  python -m premium_agent.web"""
import json
import signal
import sys
import tempfile
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from .call import Heard, Kind, Step
from .scenarios import AMOUNT, BORN, DUE, LAST, NOW
from .store import SavedCall, add_case, connect, create_tables
from .understand import Gemini, ModelUnavailable
from .wording import to_text

PORT = 8321
PAGE = Path(__file__).with_name("page.html")


class Chat:
    """One practice call at a time, on made-up data and a made-up date."""

    def __init__(self, db, ai):
        self.db, self.ai, self.call = db, ai, None

    def new(self) -> dict:
        self.case = add_case(self.db, "Asha Rao", BORN, AMOUNT, DUE, LAST)
        self.call = SavedCall(self.db, self.case, NOW)
        self.last = to_text(self.call.start())
        return self.state(self.last)

    def say(self, words: str) -> dict:
        if self.call is None or self.call.call.step is Step.ENDED:
            return self.state(None, note="This call has ended. Start a new one.")
        try:
            got = self.ai.understand(self.call.call.step, self.last, words, NOW)
        except ModelUnavailable as error:
            return self.state("Sorry, I didn't catch that. Could you say it again?",
                              note=f"The AI model was unavailable ({error}). Nothing was changed.")
        reply = self.call.hear(got.heard, words)
        self.last = to_text(reply) if reply else self.last
        return self.state(to_text(reply) if reply else None, got)

    def hang_up(self) -> dict:
        if self.call and self.call.call.step is not Step.ENDED:
            self.call.hear(Heard(Kind.HUNG_UP), "(hangs up)")
        return self.state(None)

    def state(self, reply, got=None, note="") -> dict:
        def rows(table, columns):
            return self.db.execute(f"SELECT {columns} FROM {table} WHERE case_id = %s", (self.case,)).fetchall()
        c = self.call.call if self.call else None
        return {
            "reply": reply, "note": note,
            "step": c.step.value if c else None, "verified": bool(c and c.verified),
            "ended": not c or c.step is Step.ENDED,
            "understood": [{k: str(v) for k, v in vars(h).items() if v} | {"kind": h.kind.value}
                           for h in got.heard] if got else None,
            "model": got.model if got else None, "seconds": round(got.seconds, 1) if got else None,
            "saved": {
                "call": rows("calls", "step, verified, reason, outcome, next_step") if c else [],
                "promise": rows("promises", "pay_by, status") if c else [],
                "payment link": rows("payment_links", "status") if c else [],
                "staff queue": rows("staff_queue", "reason, summary") if c else [],
            },
        }


def make_handler(chat: Chat, port: int):
    class Handler(BaseHTTPRequestHandler):
        def send(self, status, kind, body: bytes):
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def allowed(self) -> bool:
            # Only this computer's own page may talk to the server.
            hosts = {f"localhost:{port}", f"127.0.0.1:{port}"}
            origin = self.headers.get("Origin")
            return self.headers.get("Host") in hosts and (
                origin is None or origin.removeprefix("http://") in hosts)

        def do_GET(self):
            if not self.allowed() or self.path != "/":
                return self.send(404, "text/plain", b"not found")
            self.send(200, "text/html; charset=utf-8", PAGE.read_bytes())

        def do_POST(self):
            if not self.allowed():
                return self.send(403, "text/plain", b"not allowed")
            try:
                size = int(self.headers.get("Content-Length", 0))
                data = json.loads(self.rfile.read(min(size, 20000)) or b"{}")
                words = str(data.get("words", "")).strip()
            except (ValueError, AttributeError):
                return self.send(400, "text/plain", b"bad request")
            if self.path == "/new":
                result = chat.new()
            elif self.path == "/say" and words:
                result = chat.say(words)
            elif self.path == "/hangup":
                result = chat.hang_up()
            else:
                return self.send(400, "text/plain", b"bad request")
            self.send(200, "application/json", json.dumps(result, default=str).encode())

        def log_message(self, *args):
            pass
    return Handler


def stop(*_):
    raise KeyboardInterrupt


def main():
    # However it is stopped, close the temporary database too.
    signal.signal(signal.SIGINT, stop)
    signal.signal(signal.SIGTERM, stop)
    port = int(sys.argv[1]) if len(sys.argv) > 1 else PORT
    ai = Gemini()
    with tempfile.TemporaryDirectory() as folder:
        db = connect(Path(folder))
        create_tables(db)
        server = HTTPServer(("127.0.0.1", port), make_handler(Chat(db, ai), port))
        print(f"Open http://localhost:{port} in your browser. Press Control-C here to stop.", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            print("\nStopped.")
        finally:
            server.server_close()
            db.close()


if __name__ == "__main__":
    main()
