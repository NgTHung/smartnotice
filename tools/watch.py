"""Forward local mail or selected web snapshots to a timeline on this computer.

The hidden prompt takes the token that the dashboard copies from the Account menu. A
login token works for 12 hours after the login. The script then stops, and a new token
starts it again.
"""

import argparse
import getpass
import time
from collections import Counter
from functools import partial
from pathlib import Path

import httpx
from smartnotice.app.watchers import WebWatcher, forward_mail, mail_snapshots, submit


def main() -> None:
    """Poll one source until stopped, or run a single pass with --once."""
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--mail", type=Path)
    source.add_argument("--url")
    parser.add_argument("--selector", default="article")
    parser.add_argument("--consent-ref")
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--interval", type=int, default=60)
    args = parser.parse_args()
    if args.interval < 10 or (args.mail and not args.consent_ref):
        parser.error("Use at least ten seconds and supply --consent-ref for mail")
    token = getpass.getpass("Token from the Account menu: ").strip()
    with (
        httpx.Client(trust_env=False, timeout=15) as external,
        httpx.Client(
            base_url="http://127.0.0.1:8000", trust_env=False, timeout=660
        ) as local,  # Extraction can take ten minutes.
    ):
        local.headers["Authorization"] = "Bearer " + token
        watcher = WebWatcher(external, args.url, args.selector) if args.url else None
        rejected: set[str] = set()
        while True:
            if watcher:
                submit(local, watcher.snapshot())
            else:
                skipped: Counter[str] = Counter()
                mail = mail_snapshots(args.mail, args.consent_ref, skipped=skipped)
                outcomes = forward_mail(mail, partial(submit, local), rejected) + skipped
                print(", ".join(f"{k}: {n}" for k, n in sorted(outcomes.items())) or "No new mail")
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
