"""Serve synthetic mail over plain IMAP on localhost so tests use the real client."""

import re
import socketserver
import threading
from datetime import datetime


class FakeImap:
    """Hold labels of (uid, raw bytes) and record every command the client sends."""

    def __init__(self, labels, *, user="student@example.invalid", password="abcdefghijklmnop"):
        self.labels, self.user, self.password = labels, user, password
        self.uidvalidity = 7
        self.arrived = {}  # Dates by UID; other messages match every search.
        self.vanished = set()  # UIDs that are listed but no longer returned.
        self.unsolicited = {}  # Extra lines sent before an answer, by "SIZE" or "BODY".
        self.uid_after_body = False
        self.commands = []
        self.refusals = {}
        outer = self

        class Handler(socketserver.StreamRequestHandler):
            def handle(self):
                outer._serve(self.rfile, self.wfile)

        self._server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), Handler)
        self._server.daemon_threads = True
        self.port = self._server.server_address[1]

    def __enter__(self):
        threading.Thread(target=self._server.serve_forever, args=(0.01,), daemon=True).start()
        return self

    def __exit__(self, *_):
        self._server.shutdown()
        self._server.server_close()

    def _serve(self, reader, writer):
        def say(data):
            writer.write(data + b"\r\n")

        say(b"* OK ready")
        mail = {}
        while line := reader.readline():
            tag, _, command = line.rstrip(b"\r\n").partition(b" ")
            text = command.decode("ascii")
            name = " ".join(text.upper().split()[:2]) if text.startswith("UID") else text.split()[0]
            self.commands.append("LOGIN" if name == "LOGIN" else text)
            status = b"OK done"
            if name in self.refusals:
                status = self.refusals[name]
            elif name == "CAPABILITY":
                say(b"* CAPABILITY IMAP4rev1")
            elif name == "LOGIN":
                if text.replace('"', "") != f"LOGIN {self.user} {self.password}":
                    status = b"NO [AUTHENTICATIONFAILED] Invalid credentials for " + tag
            elif name in {"EXAMINE", "SELECT"}:
                label = text.split(" ", 1)[1].strip('"')
                if label in self.labels:
                    mail = dict(self.labels[label])
                    say(b"* %d EXISTS" % len(mail))
                    say(b"* OK [UIDVALIDITY %d] stable" % self.uidvalidity)
                else:
                    status = b"NO unknown mailbox"
            elif name == "UID SEARCH":
                since = datetime.strptime(text.split()[-1], "%d-%b-%Y").date()
                found = [uid for uid in mail if self.arrived.get(uid, since) >= since]
                say(b"* SEARCH " + b" ".join(b"%d" % uid for uid in sorted(found, reverse=True)))
            elif name == "UID FETCH":
                uid = int(re.match(r"UID FETCH (\d+)", text)[1])
                raw = None if uid in self.vanished else mail.get(uid)
                for extra in self.unsolicited.get("SIZE" if "SIZE" in text else "BODY", ()):
                    say(extra)
                if raw is not None and "RFC822.SIZE" in text:
                    size = len(raw) if isinstance(raw, bytes) else raw
                    say(b"* 1 FETCH (UID %d RFC822.SIZE %d)" % (uid, size))
                elif raw is not None:
                    before, after = b"UID %d " % uid, b""
                    if self.uid_after_body:
                        before, after = b"", b" UID %d" % uid
                    say(b"* 1 FETCH (%sBODY[] {%d}" % (before, len(raw)))
                    writer.write(raw)
                    say(after + b")")
            elif name == "LOGOUT":
                say(b"* BYE")
            say(tag + b" " + status)
            if name == "LOGOUT":
                return
