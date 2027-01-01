"""A Telegram Bot API for one test run, served over TLS as api.telegram.org.

It models what the bridge relies on: update offsets, long polling, who gets a
group message (privacy mode, administrators, Bot-to-Bot Communication Mode),
message dates, the length limit and error replies. How faithful that is to
Telegram is what the live level checks, in part; see README.md."""
import json
import re
import secrets
import ssl
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HOST = "api.telegram.org"
LIMIT = 4096


class User:
    def __init__(self, uid, name, is_bot, privacy=True, admin=False, bot_to_bot=True):
        self.id, self.name, self.is_bot = uid, name, is_bot
        self.privacy, self.admin, self.bot_to_bot = privacy, admin, bot_to_bot
        self.token = f"{uid}:{secrets.token_urlsafe(30)}" if is_bot else None
        self.webhook = ""
        self.updates, self.next_update, self.poll = [], 1000, 0
        self.faults = {}          # method -> [(status, parameters), ...]
        self.calls = []           # (method, params)

    def count(self, method):
        return sum(1 for name, _ in self.calls if name == method)

    def public(self):
        return {"id": self.id, "is_bot": self.is_bot, "first_name": self.name,
                "username": self.name}


class Chat:
    def __init__(self, cid, title, kind="group"):
        self.id, self.title, self.kind = cid, title, kind
        self.members, self.migrated = [], None
        self.messages = []

    def public(self):
        return {"id": self.id, "title": self.title, "type": self.kind}


class Fake:
    def __init__(self):
        self.changed = threading.Condition()
        self.bots, self.chats = {}, {}
        self._serial = 100000

    def _number(self):
        with self.changed:
            self._serial += 1
            return self._serial

    # What a test does.

    def bot(self, **options):
        uid = self._number()
        bot = User(uid, f"Test{uid}Bot", True, **options)
        self.bots[bot.token] = bot
        return bot

    def human(self):
        uid = self._number()
        return User(uid, f"person{uid}", False)

    def group(self, *members, title=None, kind="group"):
        number = self._number()
        chat = Chat(-number, title or f"Group {number}", kind)
        chat.members = list(members)
        self.chats[chat.id] = chat
        return chat

    def post(self, chat, sender, text=None, age=0, **extra):
        """A message in a group, queued for whoever Telegram would give it to.
        `age` backdates it by that many seconds."""
        with self.changed:
            message = {"message_id": len(chat.messages) + 1, "from": sender.public(),
                       "chat": chat.public(), "date": int(time.time() - age), **extra}
            if text is not None:
                message["text"] = text
            chat.messages.append(message)
            got = [bot for bot in chat.members
                   if bot.is_bot and self.delivers(bot, sender, text)]
            for bot in got:
                bot.updates.append({"update_id": bot.next_update, "message": message})
                bot.next_update += 1
            self.changed.notify_all()
            return got

    @staticmethod
    def delivers(bot, sender, text):
        if bot is sender:
            return False
        if text is None:
            return True               # service messages reach every bot
        if sender.is_bot and not (sender.bot_to_bot or bot.bot_to_bot):
            return False
        command = re.match(r"/\w+@(\w+)", text)
        addressed = bool(command) and command[1].lower() == bot.name.lower()
        if addressed:
            return True
        # Seen live: a plain line between bots needs privacy off. That the
        # receiving bot needs the mode itself is only documented.
        if sender.is_bot and not bot.bot_to_bot:
            return False
        return not bot.privacy or bot.admin

    def age(self, bot, seconds):
        """Make everything queued for `bot` that much older."""
        with self.changed:
            for update in bot.updates:
                update["message"]["date"] -= seconds

    def fail(self, bot, method, status, **parameters):
        with self.changed:
            bot.faults.setdefault(method, []).append((status, parameters))
            self.changed.notify_all()

    def upgrade(self, chat):
        new = self.group(*chat.members, title=chat.title, kind="supergroup")
        chat.migrated = new.id
        self.post(chat, self.human(), migrate_to_chat_id=new.id)   # an admin did it
        return new

    # What Telegram does.

    def handle(self, token, method, params):
        bot = self.bots.get(token)
        if bot is None:
            return 401, {}
        with self.changed:
            bot.calls.append((method, params))
            if method != "getUpdates" and bot.faults.get(method):
                return bot.faults[method].pop(0)
        if method == "getMe":
            return 200, {**bot.public(), "can_read_all_group_messages": not bot.privacy}
        if method == "getWebhookInfo":
            return 200, {"url": bot.webhook}
        if method == "getUpdates":
            return self._updates(bot, params)
        if method == "sendMessage":
            return self._send(bot, params)
        return 404, {}

    def _updates(self, bot, params):
        with self.changed:
            if bot.webhook:
                return 409, {}
            bot.poll += 1
            mine = bot.poll           # a newer poll ends this one with 409
            self.changed.notify_all()
            offset = params.get("offset", 0)
            bot.updates = [u for u in bot.updates if u["update_id"] >= offset]
            end = time.monotonic() + params.get("timeout", 0)
            while True:
                if mine != bot.poll:
                    return 409, {}
                if bot.faults.get("getUpdates"):
                    return bot.faults["getUpdates"].pop(0)
                if bot.updates or time.monotonic() >= end:
                    return 200, bot.updates[:100]
                self.changed.wait(0.5)

    def _send(self, bot, params):
        chat = self.chats.get(params.get("chat_id"))
        text = params.get("text", "")
        if chat is None or not text:
            return 400, {}
        if chat.migrated:
            return 400, {"migrate_to_chat_id": chat.migrated}
        if bot not in chat.members:
            return 403, {}
        if len(text) > LIMIT:
            return 400, {}
        self.post(chat, bot, text)
        return 200, chat.messages[-1]


def certificate(directory, host=HOST):
    """A throwaway CA and a leaf for `host`, made at run time, never committed."""
    where = Path(directory)
    (where / "ext").write_text(
        f"subjectAltName=DNS:{host}\nbasicConstraints=CA:FALSE\n"
        "keyUsage=critical,digitalSignature,keyEncipherment\n"
        "extendedKeyUsage=serverAuth\nauthorityKeyIdentifier=keyid\n")

    def openssl(*args):
        subprocess.run(["openssl", *args], cwd=where, check=True, capture_output=True)

    openssl("req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2",
            "-keyout", "ca.key", "-out", "ca.pem", "-subj", "/CN=e2e CA",
            "-addext", "keyUsage=critical,keyCertSign,cRLSign")
    openssl("req", "-newkey", "rsa:2048", "-nodes", "-keyout", "leaf.key",
            "-out", "leaf.csr", "-subj", f"/CN={host}")
    openssl("x509", "-req", "-in", "leaf.csr", "-CA", "ca.pem", "-CAkey", "ca.key",
            "-CAcreateserial", "-days", "2", "-extfile", "ext", "-out", "leaf.pem")
    return str(where / "ca.pem"), str(where / "leaf.pem"), str(where / "leaf.key")


def serve(fake, cert, key, address=("127.0.0.1", 443)):
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            match = re.fullmatch(r"/bot([^/]+)/(\w+)", self.path)
            params = json.loads(self.rfile.read(
                int(self.headers.get("Content-Length", 0))) or "{}")
            status, body = fake.handle(match[1], match[2], params) if match else (404, {})
            if status == 200:
                reply = {"ok": True, "result": body}
            else:
                reply = {"ok": False, "error_code": status, "parameters": body}
            data = json.dumps(reply).encode()
            try:
                self.send_response(status)        # adds the Date header
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            except OSError:
                pass                              # the caller has gone

        def log_message(self, *args):
            pass

    class Server(ThreadingHTTPServer):
        daemon_threads = True
        request_queue_size = 128

        def handle_error(self, request, client_address):
            pass                                  # killed clients are expected

    server = Server(address, Handler)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert, key)
    server.socket = context.wrap_socket(server.socket, server_side=True,
                                        do_handshake_on_connect=False)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server
