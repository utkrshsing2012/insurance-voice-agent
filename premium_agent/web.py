"""Talk or type to the agent in your browser:  python -m premium_agent.web

Online, set PUBLIC_HOST to the site's name (Render sets its own). That lets other
people in, and turns on the limits that protect the free AI allowance.
"""
import json
import os
import re
import secrets
import signal
import sys
import tempfile
import threading
import time
from collections import Counter
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .call import Heard, Kind, Step
from .scenarios import AMOUNT, DUE, LAST, NOW
from .provider import AI, ModelUnavailable, Problem
from .store import SavedCall, add_case, connect, create_tables
from .understand import Listener, quick
from .voice import FOLDER, recordings
from .wording import to_text

PORT = 8321
PAGE = Path(__file__).with_name("page.html")
HEADERS = {
    "Content-Security-Policy": "default-src 'none'; media-src 'self' data:; style-src 'unsafe-inline'; script-src 'unsafe-inline'; "
                               "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "same-origin",
    "Cache-Control": "no-store",
}


class Chat:
    """One visitor's practice call, on made-up data and a made-up date."""

    def __init__(self, db, ai, db_lock=None):
        self.db, self.ai, self.call, self.case = db, ai, None, None
        self.turn = threading.Lock()                 # one reply at a time
        self.db_lock = db_lock or threading.Lock()   # visitors share one connection

    def new(self, before=None) -> dict:
        with self.turn, self.db_lock:
            self.case = add_case(self.db, "Asha Rao", AMOUNT, DUE, LAST)
            if before:                               # an earlier call, for the replays
                before(self.db, self.case)
            self.call = SavedCall(self.db, self.case, NOW)
            self.last = to_text(self.call.start())
            return self.state(self.last)

    def say(self, words: str) -> dict:
        with self.turn:
            if self.call is None or self.call.call.step is Step.ENDED:
                return self.locked_state(None, note="This call has ended. Start a new one.")
            try:                                     # slow, so other visitors aren't kept waiting
                got = self.ai.understand(self.call.call.step, self.last, words, NOW)
            except ModelUnavailable as error:
                soon = error.problem in (Problem.FAULT, Problem.MINUTE)     # otherwise asking again is pointless
                state = self.locked_state("Sorry, I didn't catch that. Could you say it again?" if soon else None,
                                          note=f"The AI is unavailable. {error}. Nothing in the call was changed.")
                return state | {"show_recordings": True}
            with self.db_lock:
                reply = self.call.hear(got.heard, words)
                self.last = to_text(reply) if reply else self.last
                return self.state(to_text(reply) if reply else None, got)

    def hang_up(self) -> dict:
        with self.turn, self.db_lock:
            if self.call and self.call.call.step is not Step.ENDED:
                self.call.hear(Heard(Kind.HUNG_UP), "(hangs up)")
            return self.state(None)

    def forget(self) -> None:
        """Delete everything this visitor said."""
        with self.turn, self.db_lock, self.db.transaction():
            self.db.execute("DELETE FROM turns WHERE call_id IN (SELECT id FROM calls WHERE case_id = %s)",
                            (self.case,))
            for table in ("promises", "payment_links", "staff_queue", "calls"):
                self.db.execute(f"DELETE FROM {table} WHERE case_id = %s", (self.case,))
            case = self.db.execute("DELETE FROM cases WHERE id = %s RETURNING policy_id", (self.case,)).fetchone()
            if case:
                policy = self.db.execute("DELETE FROM policies WHERE id = %s RETURNING customer_id",
                                         (case["policy_id"],)).fetchone()
                self.db.execute("DELETE FROM customers WHERE id = %s", (policy["customer_id"],))
            self.call = None

    def locked_state(self, *args, **kwargs) -> dict:
        with self.db_lock:
            return self.state(*args, **kwargs)

    def state(self, reply, got=None, note="") -> dict:
        def rows(table, columns):                    # the newest one, as a case can have earlier calls
            return self.db.execute(f"SELECT {columns} FROM {table} WHERE case_id = %s ORDER BY id DESC LIMIT 1",
                                   (self.case,)).fetchall()
        c = self.call.call if self.call else None
        return {
            "reply": reply, "voice": recordings(reply), "note": note,
            "step": c.step.value if c else None, "name_confirmed": bool(c and c.name_confirmed),
            "ended": not c or c.step is Step.ENDED,
            "understood": [{k: str(v) for k, v in vars(h).items() if v} | {"kind": h.kind.value}
                           for h in got.heard] if got else None,
            "model": got.model if got else None, "seconds": round(got.seconds, 1) if got else None,
            "saved": {
                "call": rows("calls", "step, name_confirmed, reason, outcome, next_step") if c else [],
                "promise": rows("promises", "pay_by, status") if c else [],
                "payment link": rows("payment_links", "status") if c else [],
                "staff queue": rows("staff_queue", "reason, summary") if c else [],
            },
        }


class Allowance:
    """Stops one visitor, or one busy day, from using up the free AI limit."""

    def __init__(self, per_day=300, per_visitor=60, clock=lambda: datetime.now(timezone.utc)):
        self.per_day, self.per_visitor, self.clock = per_day, per_visitor, clock
        self.lock, self.day, self.used = threading.Lock(), None, Counter()

    def spend(self, visitor: str) -> None:
        with self.lock:
            today = self.clock().date()
            if today != self.day:
                self.day, self.used = today, Counter()
            if self.used.total() >= self.per_day:
                raise ModelUnavailable("today's demo limit is used up")
            if self.used[visitor] >= self.per_visitor:
                raise ModelUnavailable("you've used today's share of the demo")
            self.used[visitor] += 1


class LimitedAI:
    def __init__(self, ai, allowance: Allowance, visitor: str):
        self.ai, self.allowance, self.visitor = ai, allowance, visitor

    def understand(self, step, agent_said, words, now):
        if simple := quick(step, words):             # free, so it isn't counted
            return simple
        self.allowance.spend(self.visitor)
        return self.ai.understand(step, agent_said, words, now)


class Full(Exception):
    pass


class Lobby:
    """Gives every visitor their own call, and forgets calls left idle."""

    def __init__(self, db, ai, allowance: Allowance | None = None, most=50, idle=900, clock=time.monotonic):
        self.db, self.ai, self.allowance = db, ai, allowance
        self.most, self.idle, self.clock = most, idle, clock
        self.lock, self.db_lock = threading.Lock(), threading.Lock()
        self.chats: dict[str, tuple[Chat, float]] = {}

    def new(self, visitor: str, old_id: str = "") -> dict:
        self.clear(old_id)
        ai = LimitedAI(self.ai, self.allowance, visitor) if self.allowance else self.ai
        chat, chat_id = Chat(self.db, ai, self.db_lock), secrets.token_urlsafe(24)
        with self.lock:
            if len(self.chats) >= self.most:
                raise Full
            self.chats[chat_id] = chat, self.clock()
        return chat.new() | {"id": chat_id}

    def find(self, chat_id: str) -> Chat | None:
        with self.lock:
            if chat_id not in self.chats:
                return None
            chat = self.chats[chat_id][0]
            self.chats[chat_id] = chat, self.clock()
            return chat

    def clear(self, old_id: str = "") -> None:
        now = self.clock()
        with self.lock:
            gone = [i for i, (_, used) in self.chats.items() if i == old_id or now - used > self.idle]
            chats = [self.chats.pop(i)[0] for i in gone]
        for chat in chats:
            chat.forget()

    def healthy(self) -> bool:
        with self.db_lock:
            return self.db.execute("SELECT 1 AS ok").fetchone()["ok"] == 1


def make_handler(lobby: Lobby, port: int, public_host: str = ""):
    hosts = {f"localhost:{port}", f"127.0.0.1:{port}"}
    origins = {f"http://{h}" for h in hosts}
    if public_host:
        hosts, origins = {public_host}, {f"https://{public_host}"}

    clips = {f"/voice/{p.name}": p for p in FOLDER.glob("*.m4a")}      # only these exact files are served

    class Handler(BaseHTTPRequestHandler):
        timeout = 20                                 # drop connections that stall

        def send(self, status, kind, body: bytes, **extra):
            self.send_response(status)
            for name, value in ({"Content-Type": kind, "Content-Length": str(len(body))} | HEADERS | extra).items():
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(body)

        def allowed(self) -> bool:
            # Only our own page may talk to the server.
            origin = self.headers.get("Origin")
            return self.headers.get("Host") in hosts and (origin is None or origin in origins)

        def visitor(self) -> str:
            # Best effort: the address can be faked, so the daily limit is the real cap.
            forwarded = self.headers.get("X-Forwarded-For", "") if public_host else ""
            return forwarded.split(",")[0].strip()[:60] or self.client_address[0]

        def do_GET(self):
            if self.path == "/health":               # the host's own check, by any name
                try:
                    lobby.clear()
                    ok = lobby.healthy()
                except Exception:
                    ok = False
                return self.send(200 if ok else 503, "text/plain", b"ok" if ok else b"down")
            if self.allowed() and self.path in clips:
                return self.send_clip(clips[self.path])
            if not self.allowed() or self.path != "/":
                return self.send(404, "text/plain", b"not found")
            self.send(200, "text/html; charset=utf-8", PAGE.read_bytes())

        def send_clip(self, path: Path):
            """Safari asks for sound in parts, and won't play it from a server that can't do that."""
            body, always = path.read_bytes(), {"Accept-Ranges": "bytes", "Cache-Control": "max-age=86400"}
            part = re.fullmatch(r"bytes=(\d+)-(\d*)", self.headers.get("Range", ""))
            if not part:
                return self.send(200, "audio/mp4", body, **always)
            first, last = int(part[1]), min(int(part[2] or len(body)), len(body) - 1)
            if first > last:
                return self.send(416, "text/plain", b"no such part")
            self.send(206, "audio/mp4", body[first:last + 1],
                      **always, **{"Content-Range": f"bytes {first}-{last}/{len(body)}"})

        def do_POST(self):
            if not self.allowed():
                return self.send(403, "text/plain", b"not allowed")
            try:
                size = int(self.headers.get("Content-Length", 0))
                if not 0 <= size <= 20000:
                    raise ValueError
                data = json.loads(self.rfile.read(size) or b"{}")
                words, chat_id = (str(data.get(k, "")).strip() for k in ("words", "id"))
            except (ValueError, AttributeError):
                return self.send(400, "text/plain", b"bad request")
            if self.path == "/new":
                try:
                    result = lobby.new(self.visitor(), chat_id)
                except Full:
                    return self.send(503, "text/plain", b"busy")
            elif self.path == "/hangup" or self.path == "/say" and words:
                chat = lobby.find(chat_id)
                if chat is None:
                    return self.send(410, "text/plain", b"expired")
                result = chat.say(words[:1000]) if self.path == "/say" else chat.hang_up()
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
    port = int(sys.argv[1] if len(sys.argv) > 1 else os.environ.get("PORT", PORT))
    public_host = os.environ.get("PUBLIC_HOST") or os.environ.get("RENDER_EXTERNAL_HOSTNAME", "")
    allowance = Allowance(int(os.environ.get("AI_REPLIES_PER_DAY", 300))) if public_host else None
    ai = Listener(AI(timeout=5))
    with tempfile.TemporaryDirectory() as folder:
        db = connect(Path(folder))
        create_tables(db)
        server = ThreadingHTTPServer(("0.0.0.0" if public_host else "127.0.0.1", port),
                                     make_handler(Lobby(db, ai, allowance), port, public_host))
        server.daemon_threads = True
        where = f"https://{public_host}" if public_host else f"http://localhost:{port}"
        print(f"Open {where} in your browser. Press Control-C here to stop.", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            print("\nStopped.")
        finally:
            server.server_close()
            db.close()


if __name__ == "__main__":
    main()
