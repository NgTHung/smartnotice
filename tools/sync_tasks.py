"""Connect the existing WebFeed or approved mail agent to a local ML timeline."""

import argparse
import getpass
import re
import time

import httpx
from smartnotice.agent.state import default_path
from smartnotice.app.watch_client import poll_mail, poll_school


def main() -> None:
    """Sync one selected source to localhost until interrupted or the login expires."""
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--school", help="Configured school ID")
    source.add_argument(
        "--approved-mail", help="Exact approved Gmail label or absolute folder path"
    )
    parser.add_argument(
        "--consent-ref", help="Local consent reference covering every selected message"
    )
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--interval", type=int, default=60)
    args = parser.parse_args()
    if args.interval < 10:
        parser.error("The minimum interval is ten seconds")
    if args.school is not None and not re.fullmatch("[a-z0-9-]+", args.school):
        parser.error("Invalid school ID")
    if args.approved_mail is not None and not (args.consent_ref or "").strip():
        parser.error("Supply --consent-ref for approved mail")
    token = getpass.getpass("Token from the Account menu: ").strip()
    if not token:
        parser.error("Missing timeline token")
    seen: dict[str, tuple] = {}
    with httpx.Client(
        base_url="http://127.0.0.1:8000",
        trust_env=False,
        timeout=660,
        headers={"Authorization": "Bearer " + token},
    ) as client:
        while True:
            try:
                counts = (
                    poll_school(client, args.school, seen)
                    if args.school
                    else poll_mail(client, default_path(), args.approved_mail)
                )
                print(dict(counts) or "No new items")
            except httpx.HTTPError as exc:
                if args.once or (
                    isinstance(exc, httpx.HTTPStatusError)
                    and exc.response.status_code not in (429, 502, 503, 504)
                ):
                    raise
                print("Temporary failure. Retrying next poll.")
            if args.once:
                return
            time.sleep(args.interval)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
    except httpx.HTTPStatusError as exc:
        raise SystemExit(
            f"Sync refused (HTTP {exc.response.status_code}). Check login and models."
        ) from None
    except (ValueError, OSError, httpx.HTTPError, LookupError):
        raise SystemExit("Check the source, approval and local service.") from None
