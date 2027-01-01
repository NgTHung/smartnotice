"""Connect a mail source, preview redacted mail and upload it to the tracker."""

import argparse
import getpass
import re
import socket
import time
from collections import Counter
from contextlib import suppress
from datetime import date, timedelta
from functools import partial
from hashlib import sha256
from pathlib import Path

from smartnotice.app.contracts import MailUpload

from .delivery import deliver
from .errors import AgentError, MailRejected, NotPaired, PassEnded, SourceUnavailable, Unpaired
from .messages import prepare_upload
from .secrets import SecretStore, system_backend
from .service import Service, check_address
from .sources import FolderSource, GmailSource, MailSource
from .state import AgentState, default_path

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
    if state.connector == "folder":
        return FolderSource(Path(state.target), state.since)
    return GmailSource(*store.mailbox(), state.target, state.since)


def _connect(args: argparse.Namespace) -> None:
    if args.state.exists():
        raise AgentError("Mail is already connected. Run `smartnotice agent disconnect` first")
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
        store.save_mailbox(address, password)
    AgentState(connector=args.connector, target=target, since=since).save(args.state)
    print(f"Connected {args.connector} for mail since {since}. Run `smartnotice agent preview`.")


def _preview(args: argparse.Namespace) -> None:
    if args.limit < 1:
        raise AgentError("--limit must be at least 1")
    state = AgentState.load(args.state)
    store = open_store()
    _show_preview(_source(state, store), state, store.stream_key(), args.limit)


def _show_preview(
    source: MailSource, state: AgentState, key: bytes, limit: int, *, for_confirmation: bool = False
) -> bool:
    readable = False
    rejected = []
    with source:
        listed = list(source.items())
        older = source.total() - len(listed)
        waiting = [item for item in listed if item.key not in state.finished]
        for number, item in enumerate(waiting, 1):
            show_header = readable or not for_confirmation
            if number > limit and show_header:
                break
            header = f"--- Message {number} of {len(waiting)}"
            if show_header:
                print(header)
            try:
                upload = prepare_upload(item.read(), key)
            except MailRejected as exc:
                reason = f"Not sent: {exc.code}"
                if show_header:
                    print(reason)
                elif number <= limit:
                    rejected.extend((header, reason))
                continue
            if not show_header:
                for line in rejected:
                    print(line)
                print(header)
            readable = True
            print(f"Date: {upload.reference_date or 'missing'}")
            print(f"Replaced identifiers: {upload.redaction_count}\n")
            print(upload.text)
    if for_confirmation and not readable:
        return False
    print(f"--- {len(waiting)} waiting. The filter can miss names, so check the text above.")
    if older > 0:
        print(f"Skipped {older} older messages that arrived before {state.since}.")
        print("Run `smartnotice agent since YYYY-MM-DD` to include them.")
    return readable


def _since(args: argparse.Namespace) -> None:
    state = AgentState.load(args.state)
    state.since = args.date
    state.save(args.state)
    print(f"The agent reads mail since {state.since}.")


def _pair(args: argparse.Namespace) -> None:
    url = check_address(args.address)
    name = args.name if args.name is not None else socket.gethostname()[:40] or "Computer"
    store = open_store()
    code = getpass.getpass("Pairing code: ").strip()
    token = open_service(url).pair(code, name)
    store.save_service(url, token)
    print(f"Paired {name} with {url}.")


def _status(args: argparse.Namespace) -> None:
    if args.state.exists():
        state = AgentState.load(args.state)
        print(f"Connector: {state.connector}\nFolder or label: {state.target}")
        print(f"Mail since: {state.since}\nFinished messages: {len(state.finished)}")
    store = open_store()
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
        store.delete_service()
        raise
    except PassEnded as exc:
        raise AgentError(f"Service connection failed ({exc.code})") from None
    print("Service connected.")
    if status.deletes_on is not None:
        print(f"Workspace deletion date: {status.deletes_on}")


def _ask_to_send(target: str, address: str) -> None:
    print(
        f"Redacted mail from {target} and later messages there will go to {address}. "
        "A computer of the SmartNotice team reads the text. If it is off, Hugging Face reads it. "
        "Nothing is used for research or training."
    )
    try:
        answer = input("Type yes to send: ")
    except (EOFError, OSError, RuntimeError):
        answer = ""
    if answer != "yes":
        raise AgentError("Nothing was sent. Run `smartnotice agent run` to confirm.")


def _current_connection(path: Path, state: AgentState) -> AgentState:
    current = AgentState.load(path)
    if (current.connector, current.target, current.confirmed) != (
        state.connector,
        state.target,
        state.confirmed,
    ):
        raise AgentError("The mail connection changed. Run `smartnotice agent run` again")
    return current


def _require_pairing(store: SecretStore, credentials: tuple[str, str]) -> None:
    if store.service() != credentials:
        raise AgentError("The pairing changed. Run `smartnotice agent run` again")


def _send_current(
    path: Path,
    state: AgentState,
    store: SecretStore,
    credentials: tuple[str, str],
    service: Service,
    upload: MailUpload,
) -> None:
    _current_connection(path, state)
    _require_pairing(store, credentials)
    service.send(upload)


def _save_finished(path: Path, state: AgentState) -> None:
    # A separate `agent since` can change the start date while the service reads a message.
    current = _current_connection(path, state)
    current.finished.update(state.finished)
    current.save(path)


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
        state = AgentState.load(path)
        credentials = store.service()
        address, token = credentials
        address = check_address(address)
        pairing = sha256(f"{address}\0{token}".encode()).hexdigest()
        outcomes: Counter[str] = Counter()
        details = []
        reading_mail = False
        try:
            source = _source(state, store)
            key = store.stream_key()
            if state.confirmed != pairing:
                if not _show_preview(source, state, key, PREVIEW_LIMIT, for_confirmation=True):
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
                _require_pairing(store, credentials)
                state = _current_connection(path, state)
                state.confirmed = pairing
                state.save(path)
            service = open_service(address, token)
            status = service.status()
            if status.deletes_on is not None and status.deletes_on != previous_deletion:
                details.append(f"Workspace deletion date: {status.deletes_on}")
            previous_deletion = status.deletes_on
            reading_mail = True
            _current_connection(path, state)
            send = partial(_send_current, path, state, store, credentials, service)
            save = partial(_save_finished, path, state)
            with source:
                deliver(source, state, key, send, save, outcomes)
        except PassEnded as exc:
            details.append(_pass_ended(exc, reading_mail))
        except SourceUnavailable as exc:
            details.append(str(exc))
        except Unpaired:
            with suppress(NotPaired):
                if store.service() == credentials:
                    store.delete_service()
            raise
        counts = ", ".join(f"{count} {code}" for code, count in sorted(outcomes.items()))
        line = ". ".join(part for part in (counts, *details) if part)
        if line and line != previous_line:
            print(line)
            previous_line = line
        if once:
            return
        time.sleep(WAIT_SECONDS)


def _disconnect(args: argparse.Namespace) -> None:
    open_store().delete_mailbox()
    args.state.unlink(missing_ok=True)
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
