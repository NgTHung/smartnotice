"""Forward school notices, local mail or a selected web page to a timeline.

--school follows a listing of the service, which can run on another computer. The
service reads the pages itself. --mail and --url work only with a service on this
computer, because they submit text that nobody has checked.

The hidden prompt takes the token that the dashboard copies from the Account menu. A
login token works for 12 hours after the login. The script then stops, and a new token
starts it again.
"""

import argparse
import getpass
import re
import time
from collections import Counter
from datetime import datetime
from functools import partial
from pathlib import Path

import httpx
from smartnotice.app.watchers import (
    WebWatcher,
    forward_mail,
    mail_snapshots,
    service_address,
    submit,
    sync_school,
)

LOCAL = "http://127.0.0.1:8000"


def _counts(outcomes: Counter[str]) -> str:
    return ", ".join(f"{code}: {count}" for code, count in sorted(outcomes.items()))


def _temporary(exc: httpx.HTTPError) -> bool:
    if isinstance(exc, httpx.HTTPStatusError):
        return exc.response.status_code in (502, 503, 504)
    return isinstance(exc, httpx.TransportError)


def main() -> None:
    """Poll one source until stopped, or run a single pass with --once."""
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--mail", type=Path)
    source.add_argument("--url")
    source.add_argument("--school", help="ID of a school that the service follows")
    parser.add_argument("--service", default=LOCAL, help="Service address for --school")
    parser.add_argument("--selector", default="article")
    parser.add_argument("--consent-ref")
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--interval", type=int, default=60)
    args = parser.parse_args()
    if args.interval < 10 or (args.mail and not args.consent_ref):
        parser.error("Use at least ten seconds and supply --consent-ref for mail")
    if args.school is not None and not re.fullmatch("[a-z0-9-]+", args.school):
        parser.error("Invalid school ID")
    if args.service != LOCAL and not args.school:
        parser.error("--service works only with --school")
    try:
        service = service_address(args.service)
    except ValueError as exc:
        parser.error(str(exc))
    token = getpass.getpass("Token from the Account menu: ").strip()
    with (
        httpx.Client(trust_env=False, timeout=15) as external,
        # Extraction can take ten minutes.
        httpx.Client(base_url=service, trust_env=False, timeout=660) as tracker,
    ):
        tracker.headers["Authorization"] = "Bearer " + token
        watcher = WebWatcher(external, args.url, args.selector) if args.url else None
        rejected: set[str] = set()
        seen: dict[str, tuple[int, datetime]] = {}
        while True:
            if args.school:
                try:
                    outcomes = sync_school(tracker, args.school, seen)
                    print(_counts(outcomes) or "No new notice")
                except httpx.HTTPError as exc:
                    if args.once or not _temporary(exc):
                        raise
                    print("The service or the worker is unavailable. The next poll tries again.")
            elif watcher:
                submit(tracker, watcher.snapshot())
            else:
                skipped: Counter[str] = Counter()
                mail = mail_snapshots(args.mail, args.consent_ref, skipped=skipped)
                outcomes = forward_mail(mail, partial(submit, tracker), rejected) + skipped
                print(_counts(outcomes) or "No new mail")
            print("Poll complete. Refresh the timeline.")
            if args.once:
                return
            time.sleep(args.interval)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code == 401:
            raise SystemExit("The token ended. Copy a new one from the Account menu.") from None
        raise SystemExit(f"Poll rejected (HTTP {exc.response.status_code}).") from None
    except (ValueError, OSError, httpx.HTTPError, LookupError):
        raise SystemExit("Poll failed. Check the selected source, consent and format.") from None
