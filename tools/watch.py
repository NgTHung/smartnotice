"""Forward local mail or selected web snapshots to a loopback tracker session."""

import argparse
import getpass
import time
from pathlib import Path

import httpx
from smartnotice.app.watchers import WebWatcher, mail_snapshots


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
    token = getpass.getpass("Local session token: ").strip()
    with (
        httpx.Client(trust_env=False, timeout=15) as external,
        httpx.Client(
            base_url="http://127.0.0.1:8000",
            trust_env=False,
            headers={"Authorization": "Bearer " + token},
            timeout=30,
        ) as local,
    ):
        watcher = WebWatcher(external, args.url, args.selector) if args.url else None
        while True:
            snapshots = (
                [watcher.snapshot()] if watcher else mail_snapshots(args.mail, args.consent_ref)
            )
            for item in snapshots:
                response = local.post("/v1/notices", json=item.model_dump(mode="json"))
                response.raise_for_status()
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
        raise SystemExit(f"Poll rejected (HTTP {exc.response.status_code}).") from None
    except (ValueError, OSError, httpx.HTTPError, LookupError):
        raise SystemExit("Poll failed. Check the selected source, consent and format.") from None
