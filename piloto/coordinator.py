"""Local HTTP coordinator with a durable, replayable audit and credit ledger."""

import argparse
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from http.client import HTTPConnection
import json
from pathlib import Path
import secrets
import sqlite3
import time
from urllib.parse import urlsplit

from nint_signed_epoch import Rejected, SignedEpoch, canonical, epoch_credits


class Journal:
    def __init__(self, path, manifest):
        self.path = path
        SignedEpoch(manifest)
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS epoch (id INTEGER PRIMARY KEY CHECK(id=1), manifest BLOB NOT NULL, closed INTEGER NOT NULL DEFAULT 0)")
            db.execute("CREATE TABLE IF NOT EXISTS deliveries (seq INTEGER PRIMARY KEY, payload BLOB NOT NULL)")
            db.execute("INSERT OR IGNORE INTO epoch (id, manifest) VALUES (1, ?)", (canonical(manifest),))
            if db.execute("SELECT manifest FROM epoch WHERE id=1").fetchone()[0] != canonical(manifest):
                raise Rejected("database belongs to a different manifest")

    def export_finalized(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("BEGIN")
            raw, closed = db.execute("SELECT manifest, closed FROM epoch WHERE id=1").fetchone()
            if not closed:
                raise Rejected("epoch is still open")
            deliveries = [json.loads(row) for (row,) in db.execute(
                "SELECT payload FROM deliveries ORDER BY seq")]
            return {"manifest": json.loads(raw), "deliveries": deliveries}

    def apply(self, action, payload=None):
        with closing(sqlite3.connect(self.path, timeout=10)) as db, db:
            db.execute("BEGIN IMMEDIATE" if action in ("submit", "close") else "BEGIN")
            raw, closed = db.execute("SELECT manifest, closed FROM epoch WHERE id=1").fetchone()
            manifest = json.loads(raw)
            ledger = SignedEpoch(manifest)
            for (row,) in db.execute("SELECT payload FROM deliveries ORDER BY seq"):
                if ledger.submit(json.loads(row)) != "accepted":
                    raise RuntimeError("invalid persisted delivery sequence")
            if closed:
                state = ledger.finalize()
            if action == "submit":
                decision = ledger.submit(payload)
                if decision == "accepted":
                    if "deadline_unix" in manifest and time.time() >= manifest["deadline_unix"]:
                        raise Rejected("epoch deadline elapsed")
                    db.execute("INSERT INTO deliveries (payload) VALUES (?)", (canonical(payload),))
                return {"decision": decision}
            if action == "close" and not closed:
                db.execute("UPDATE epoch SET closed=1 WHERE id=1")
                closed = True
                state = ledger.finalize()
            if action == "manifest":
                return {"manifest": manifest, "closed": bool(closed)}
            if not closed:
                return {"closed": False, "credits": {}}
            return {"closed": True, "state": state, "credits": epoch_credits(state)}


def make_server(journal, close_token, port=0, phone_bundle=None, wallet_origin=None):
    routes = {("GET", "/manifest"): "manifest", ("GET", "/state"): "state",
              ("POST", "/deliveries"): "submit", ("POST", "/close"): "close"}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.proxy_wallet():
                return
            assets = {"/phone": ("phone.html", "text/html"), "/phone.js": ("phone.js", "text/javascript")}
            assets["/phone_policy.js"] = ("phone_policy.js", "text/javascript")
            assets.update({"/verify": ("phone_verify.html", "text/html"),
                           "/phone_verify.js": ("phone_verify.js", "text/javascript")})
            if self.path == "/phone-bundle.json" and phone_bundle is not None:
                return self.send_body(200, phone_bundle.read_bytes(), "application/json")
            path = urlsplit(self.path).path
            if path in assets:
                name, kind = assets[path]
                return self.send_body(200, Path(__file__).with_name(name).read_bytes(), kind + "; charset=utf-8")
            if self.path.startswith("/tasks/"):
                node = self.path.removeprefix("/tasks/")
                info = journal.apply("manifest")
                manifest = info["manifest"]
                tasks = [] if info["closed"] else SignedEpoch(manifest).tasks_for(node)
                return self.reply(200, {"manifest": manifest, "tasks": tasks})
            self.dispatch()

        def do_POST(self):
            if not self.proxy_wallet():
                self.dispatch()

        def proxy_wallet(self):
            if wallet_origin is None:
                return False
            path = urlsplit(self.path).path
            wallet_assets = {"/wallet-app": "/", "/wallet.js": "/wallet.js", "/wallet.css": "/wallet.css"}
            wallet_posts = {"/wallet/prepare", "/wallet/prepare-referral", "/wallet/prepare-binding", "/wallet/broadcast"}
            rpc_methods = {"status", "health", "abci_info", "abci_query", "block", "tx", "validators", "net_info", "genesis"}
            origin = self.headers.get("Origin")
            data = None
            port = 1317
            target = self.path
            if self.command == "GET" and path in wallet_assets:
                target = wallet_assets[path]
            elif self.command == "GET" and (path.startswith("/cosmos/") or path == "/wallet/referral"):
                pass
            elif self.command == "POST" and path in wallet_posts:
                pass
            elif self.command == "GET" and path.startswith("/rpc/") and path[5:] in rpc_methods:
                port, target = 27657, self.path[4:]
            elif self.command == "POST" and path in ("/rpc", "/rpc/"):
                port, target = 27657, "/"
            else:
                return False
            try:
                if self.command == "POST":
                    if origin != wallet_origin:
                        self.reply(403, {"error": "unexpected wallet origin"})
                        return True
                    length = int(self.headers.get("Content-Length", "0"))
                    if not 0 < length <= 65536:
                        self.reply(413, {"error": "invalid wallet request size"})
                        return True
                    data = self.rfile.read(length)
                    if port == 27657:
                        request = json.loads(data)
                        if not isinstance(request, dict) or request.get("method") not in rpc_methods:
                            self.reply(403, {"error": "RPC method unavailable"})
                            return True
                connection = HTTPConnection("127.0.0.1", port, timeout=22)
                try:
                    headers = {"Content-Type": self.headers.get("Content-Type", "application/json")}
                    if origin:
                        headers["Origin"] = origin
                    connection.request(self.command, target, body=data, headers=headers)
                    response = connection.getresponse()
                    content = response.read(2 << 20)
                    self.send_body(response.status, content,
                        response.getheader("Content-Type", "application/json"),
                        response.getheader("Content-Security-Policy"))
                finally:
                    connection.close()
            except (ValueError, OSError):
                self.reply(502, {"error": "wallet service unavailable"})
            return True

        def dispatch(self):
            action = routes.get((self.command, self.path))
            if action is None:
                return self.reply(404, {"error": "unknown route"})
            if action == "close":
                header = self.headers.get("Authorization", "")
                if not secrets.compare_digest(header.encode(), ("Bearer " + close_token).encode()):
                    return self.reply(403, {"error": "coordinator authorization required"})
            try:
                payload = None
                if action == "submit":
                    length = int(self.headers.get("Content-Length", "0"))
                    if not 0 < length <= 420_000:
                        return self.reply(413, {"error": "invalid request size"})
                    payload = json.loads(self.rfile.read(length))
                return self.reply(200, journal.apply(action, payload))
            except (ValueError, UnicodeError, RecursionError) as exc:
                return self.reply(400, {"error": str(exc)})
            except sqlite3.OperationalError:
                return self.reply(503, {"error": "journal unavailable"})

        def setup(self):
            super().setup()
            self.connection.settimeout(10)

        def reply(self, status, payload):
            self.send_body(status, canonical(payload), "application/json")

        def send_body(self, status, body, content_type, policy=None):
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            if policy:
                self.send_header("Content-Security-Policy", policy)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format, *args):
            pass

    return ThreadingHTTPServer(("127.0.0.1", port), Handler)


if __name__ == "__main__":
    import os

    parser = argparse.ArgumentParser()
    parser.add_argument("database", type=Path)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--phone-bundle", type=Path)
    parser.add_argument("--wallet-origin")
    args = parser.parse_args()
    token = os.environ.get("NINT_CLOSE_TOKEN")
    if not token:
        parser.error("set NINT_CLOSE_TOKEN")
    journal = Journal(args.database, json.loads(args.manifest.read_text(encoding="utf-8")))
    with make_server(journal, token, args.port, args.phone_bundle, args.wallet_origin) as server:
        server.serve_forever()
