"""Connect a mail source, preview redacted mail and upload it to the tracker."""

import argparse
import getpass
import re
import socket
import sys
import time
from collections import Counter
from collections.abc import Callable
from contextlib import suppress
from datetime import date, timedelta
from functools import partial
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

from smartnotice.app.contracts import MailUpload

from .delivery import deliver, read_upload
from .errors import AgentError, MailRejected, NotPaired, PassEnded, SourceUnavailable, Unpaired
from .messages import send_mail_title
from .secrets import SecretStore, system_backend
from .service import Service, check_address
from .sources import FolderSource, GmailSource, MailItem, MailSource
from .state import RECONNECT, AgentState, DamagedState, default_path, state_lock

FIRST_DAYS = 30
PREVIEW_LIMIT = 10
WAIT_SECONDS = 300


def open_store() -> SecretStore:
    """Open the credential store of the operating system."""
    return SecretStore(system_backend())


def open_service(url: str, token: str = "") -> Service:
    """Open a tracker client for this service address and optional token."""
    return Service(url, token)


def add_parser(commands: argparse._SubParsersAction) -> None:
    """Add the `agent` command to the main parser."""
    agent = commands.add_parser("agent", help="Read school mail on this computer")
    agent.add_argument("--state", type=Path, default=default_path(), help="State file to use")
    actions = agent.add_subparsers(dest="action", required=True)
    connect = actions.add_parser("connect", help="Choose the mail to read")
    connectors = connect.add_subparsers(dest="connector", required=True)
    folder = connectors.add_parser("folder", help="Read exported .eml files")
    folder.add_argument("path", type=Path)
    gmail = connectors.add_parser("gmail", help="Read one label with an app password")
    gmail.add_argument("--label", default="SmartNotice")
    preview = actions.add_parser("preview", help="Print the redacted text of waiting mail")
    preview.add_argument(
        "--limit", type=int, default=PREVIEW_LIMIT, help="Messages to print, oldest first"
    )
    upload = actions.add_parser("run", help="Send redacted mail to the paired tracker")
    upload.add_argument("--once", action="store_true", help="Stop after one pass")
    since = actions.add_parser("since", help="Change the start date and keep the connection")
    since.add_argument("date", type=date.fromisoformat, help="First day to read, YYYY-MM-DD")
    pair = actions.add_parser("pair", help="Pair this computer with the tracker")
    pair.add_argument("address", help="Tracker service address")
    pair.add_argument("--name", help="Computer name shown in the dashboard")
    actions.add_parser("status", help="Show the mail and tracker connections")
    actions.add_parser("disconnect", help="Delete the mailbox credential and the state")


def _source(state: AgentState, store: SecretStore) -> MailSource:
    if state.connection_id is None:
        raise AgentError(RECONNECT)
    if state.connector == "folder":
        return FolderSource(Path(state.target), state.since)
    return GmailSource(*store.mailbox(state.connection_id), state.target, state.since)


def _connect(args: argparse.Namespace) -> None:
    _require_disconnected(args.state)
    connection_id = uuid4().hex
    since = date.today() - timedelta(days=FIRST_DAYS)
    store = open_store()
    if args.connector == "folder":
        target = str(args.path.resolve())
        with FolderSource(Path(target), since):
            pass
    else:
        target = args.label
        address = input("Gmail address: ").strip()
        if not address.isascii() or not re.fullmatch(r"[^\s@\"\\]+@[^\s@\"\\]+", address):
            raise AgentError("Enter a complete email address")
        # Google shows the app password in four groups, but the spaces are not part of it.
        password = "".join(getpass.getpass("App password: ").split())
        # imaplib quotes a character that it cannot encode in its error message.
        if not re.fullmatch(r"[A-Za-z0-9]{16}", password):
            raise AgentError(
                "An app password has 16 letters without accents. Check the keyboard language"
            )
        with GmailSource(address, password, target, since):
            pass
    state = AgentState(
        connector=args.connector, target=target, since=since, connection_id=connection_id
    )
    with state_lock():
        _require_disconnected(args.state)
        state.save(args.state, create=True)
        if args.connector == "gmail":
            try:
                store.save_mailbox(address, password, connection_id)
            except AgentError:
                args.state.unlink()
                raise
    print(f"Connected {args.connector} for mail since {since}. Run `smartnotice agent preview`.")


def _require_disconnected(path: Path) -> None:
    if path.exists():
        raise AgentError("Mail is already connected. Run `smartnotice agent disconnect` first")


def _preview(args: argparse.Namespace) -> None:
    if args.limit < 1:
        raise AgentError("--limit must be at least 1")
    store = open_store()
    with state_lock():
        state = AgentState.load(args.state)
        source = _source(state, store)
        key = store.stream_key()

    def check_connection() -> None:
        with state_lock():
            _current_connection(args.state, state, store)

    _show_preview(source, state, key, args.limit, check_connection)


def _waiting(source: MailSource, state: AgentState) -> tuple[list[MailItem], int]:
    listed = list(source.items())
    return [item for item in listed if item.key not in state.finished], source.total() - len(listed)


def _print_upload(upload: MailUpload) -> None:
    print(f"Date: {upload.reference_date or 'missing'}")
    print(f"Replaced identifiers: {upload.redaction_count}\n")
    if upload.notice_title:
        print(upload.notice_title)
    print(upload.text)


def _preview_summary(waiting: int, older: int, since: date) -> None:
    print(f"--- {waiting} waiting. The filter can miss names, so check the text above.")
    if older > 0:
        print(f"Skipped {older} older messages before {since}.")
        print("Run `smartnotice agent since YYYY-MM-DD` to include them.")


def _show_preview(
    source: MailSource,
    state: AgentState,
    key: bytes,
    limit: int,
    check_connection: Callable[[], None],
) -> None:
    with source:
        waiting, older = _waiting(source, state)
        for number, item in enumerate(waiting[:limit], 1):
            try:
                upload = read_upload(item, key)
            except MailRejected as exc:
                print(f"--- Message {number} of {len(waiting)}")
                print(f"Not sent: {exc.code}")
            else:
                check_connection()
                print(f"--- Message {number} of {len(waiting)}")
                _print_upload(upload)
    _preview_summary(len(waiting), older, state.since)


def _has_terminal() -> bool:
    return (
        sys.stdin is not None
        and sys.stdout is not None
        and (sys.stdin.isatty() and sys.stdout.isatty())
    )


def _confirmation_preview(
    source: MailSource, state: AgentState, key: bytes, path: Path, store: SecretStore
) -> bool:
    interactive = _has_terminal()
    readable: list[tuple[int, MailUpload]] = []
    rejected: Counter[str] = Counter()
    try:
        with source:
            waiting, older = _waiting(source, state)
            for number, item in enumerate(waiting, 1):
                try:
                    upload = read_upload(item, key)
                except MailRejected as exc:
                    rejected[exc.code] += 1
                    state.finished.add(item.key)
                else:
                    readable.append((number, upload))
                    if not interactive:
                        break
                if readable and number >= PREVIEW_LIMIT:
                    break
    except SourceUnavailable as exc:
        if interactive:
            raise
        print(exc)
    finally:
        if rejected:
            _save_finished(path, state, store)
            print(_counts(rejected))
    if not interactive:
        raise AgentError("Run `smartnotice agent run` in a terminal once to confirm uploads")
    if not readable:
        return False
    with state_lock():
        _current_connection(path, state, store)
    for number, upload in readable:
        print(f"--- Message {number} of {len(waiting)}")
        _print_upload(upload)
    _preview_summary(len(waiting), older, state.since)
    return True


def _since(args: argparse.Namespace) -> None:
    with state_lock():
        state = AgentState.load(args.state)
        if state.connection_id is None:
            raise AgentError(RECONNECT)
        state.since = args.date
        state.save(args.state)
    print(f"The agent reads mail since {state.since}.")


def _pair(args: argparse.Namespace) -> None:
    url = check_address(args.address)
    name = args.name if args.name is not None else socket.gethostname()[:40] or "Computer"
    store = open_store()
    code = getpass.getpass("Pairing code: ").strip()
    token = open_service(url).pair(code, name)
    with state_lock():
        store.save_service(url, token)
    print(f"Paired {name} with {url}.")


def _status(args: argparse.Namespace) -> None:
    store = open_store()
    with state_lock():
        if args.state.exists():
            state = AgentState.load(args.state)
            print(f"Connector: {state.connector}\nFolder or label: {state.target}")
            print(f"Mail since: {state.since}\nFinished messages: {len(state.finished)}")
            if state.connection_id is None:
                raise AgentError(RECONNECT)
            if state.connector == "gmail":
                store.mailbox(state.connection_id)
        try:
            url, token = store.service()
        except NotPaired as exc:
            print(exc)
            return
    url = check_address(url)
    print(f"Service: {url}")
    try:
        status = open_service(url, token).status()
    except Unpaired:
        _clear_pairing(store, (url, token))
        raise
    except PassEnded as exc:
        raise AgentError(f"Service connection failed ({exc.code})") from None
    print("Service connected.")
    if status.deletes_on is not None:
        print(f"Workspace deletion date: {status.deletes_on}")


def _ask_to_send(target: str, address: str) -> None:
    if send_mail_title():
        print("The tracker will also receive redacted email subjects for inbox display.")
    print(
        f"Redacted mail from {target} and later messages there will go to {address}. "
        "A computer of the SmartNotice team reads the text. "
        "If it cannot answer, Hugging Face reads it. "
        "Nothing is used for research or training."
    )
    try:
        answer = input("Type yes to send: ")
    except (EOFError, OSError, RuntimeError):
        answer = ""
    if answer != "yes":
        raise AgentError("Nothing was sent. Run `smartnotice agent run` to confirm.")


def _current_connection(path: Path, state: AgentState, store: SecretStore) -> AgentState:
    current = AgentState.load(path)
    if (current.connection_id, current.confirmed) != (state.connection_id, state.confirmed):
        raise AgentError("The mail connection changed. Run `smartnotice agent run` again")
    if current.connection_id is None:
        raise AgentError(RECONNECT)
    if current.connector == "gmail":
        store.mailbox(current.connection_id)
    return current


def _require_pairing(store: SecretStore, credentials: tuple[str, str]) -> None:
    if store.service() != credentials:
        raise AgentError("The pairing changed. Run `smartnotice agent run` again")


def _clear_pairing(store: SecretStore, credentials: tuple[str, str]) -> None:
    with state_lock():
        try:
            current = store.service()
        except NotPaired:
            return
        if current == credentials:
            store.delete_service()


def _send_current(
    path: Path,
    state: AgentState,
    store: SecretStore,
    credentials: tuple[str, str],
    service: Service,
    upload: MailUpload,
) -> None:
    with state_lock():
        _current_connection(path, state, store)
        _require_pairing(store, credentials)
    service.send(upload)


def _save_finished(path: Path, state: AgentState, store: SecretStore) -> None:
    # A separate agent can change the start date while the service reads a message.
    with state_lock():
        current = _current_connection(path, state, store)
        current.finished.update(state.finished)
        current.save(path)


def _counts(outcomes: Counter[str]) -> str:
    return ", ".join(f"{count} {code}" for code, count in sorted(outcomes.items()))


def _pass_ended(exc: PassEnded, reading_mail: bool) -> str:
    reason = f"Pass ended ({exc.code})"
    if reading_mail:
        reason += f" for mail dated {exc.reference_date or 'missing'}"
    if exc.code == "session_full":
        reason += ". Remove tasks in the dashboard"
    return reason


def _upload(args: argparse.Namespace) -> None:
    with suppress(KeyboardInterrupt):
        _upload_loop(args.state, args.once)


def _upload_loop(path: Path, once: bool) -> None:
    store = open_store()
    previous_line = ""
    previous_deletion = None
    waiting_notice_shown = False
    while True:
        with state_lock():
            state = AgentState.load(path)
            source = _source(state, store)
            credentials = store.service()
            key = store.stream_key()
        address, token = credentials
        address = check_address(address)
        scope = f"{address}\0{token}\0{state.connection_id}"
        if send_mail_title():
            scope += "\0notice_title"
        confirmation = sha256(scope.encode()).hexdigest()
        outcomes: Counter[str] = Counter()
        details = []
        reading_mail = False
        try:
            if state.confirmed != confirmation:
                if not _confirmation_preview(source, state, key, path, store):
                    if not waiting_notice_shown:
                        print(
                            "No readable mail is waiting. "
                            "The agent asks for confirmation when mail arrives."
                        )
                        waiting_notice_shown = True
                    if once:
                        return
                    time.sleep(WAIT_SECONDS)
                    continue
                _ask_to_send(state.target, address)
                with state_lock():
                    _require_pairing(store, credentials)
                    state = _current_connection(path, state, store)
                    state.confirmed = confirmation
                    state.save(path)
            service = open_service(address, token)
            status = service.status()
            if status.deletes_on is not None and status.deletes_on != previous_deletion:
                details.append(f"Workspace deletion date: {status.deletes_on}")
            previous_deletion = status.deletes_on
            reading_mail = True
            with state_lock():
                _current_connection(path, state, store)
            send = partial(_send_current, path, state, store, credentials, service)
            save = partial(_save_finished, path, state, store)
            with source:
                deliver(source, state, key, send, save, outcomes)
        except PassEnded as exc:
            details.append(_pass_ended(exc, reading_mail))
        except SourceUnavailable as exc:
            details.append(str(exc))
        except Unpaired:
            _clear_pairing(store, credentials)
            raise
        line = ". ".join(part for part in (_counts(outcomes), *details) if part)
        if line and line != previous_line:
            print(line)
            previous_line = line
        if once:
            return
        time.sleep(WAIT_SECONDS)


def _disconnect(args: argparse.Namespace) -> None:
    with state_lock():
        if args.state.exists():
            try:
                state = AgentState.load(args.state)
            except DamagedState:
                print("The damaged state could not identify a mailbox credential.")
            else:
                if state.connector == "gmail":
                    open_store().delete_mailbox(state.connection_id)
            args.state.unlink()
    print("Disconnected. Revoke the app password in the Google account if you created one.")


def run(args: argparse.Namespace) -> None:
    """Run one agent action. Raise AgentError with a message that is safe to show."""
    {
        "connect": _connect,
        "preview": _preview,
        "run": _upload,
        "since": _since,
        "pair": _pair,
        "status": _status,
        "disconnect": _disconnect,
    }[args.action](args)
