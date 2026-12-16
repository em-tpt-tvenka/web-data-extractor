"""Operator CLI for the centralized CAPTCHA system: list challenges waiting on
a human, mark one resolved/failed, and review Layer 2/3 anomaly events --
without going through the HTTP API.

Usage::

    python -m app.tools.captcha_review list
    python -m app.tools.captcha_review resolve <challenge_id> [--note "..."]
    python -m app.tools.captcha_review fail <challenge_id> [--reason "..."]
    python -m app.tools.captcha_review anomalies [--platform NAME] [--status open]
    python -m app.tools.captcha_review ack <event_id>
"""

from __future__ import annotations

import argparse
import asyncio
import json

from app.captcha.anomaly_repository import anomaly_repository
from app.captcha.human_handler import human_handler


async def _list() -> int:
    pending = await human_handler.list_pending()
    if not pending:
        print("No CAPTCHA challenges are currently waiting on a human.")
        return 0
    for c in pending:
        waiting = f"{c['waiting_seconds']:.0f}s" if c.get("waiting_seconds") is not None else "?"
        print(f"- {c['challenge_id']}  platform={c['platform']}  job_id={c['job_id']}  "
              f"state={c['state']}  type={c['challenge_type']}/{c['sub_type']}  waiting={waiting}")
        print(f"  reason: {c['reason']}")
        print(f"  access: {c['access'].get('instructions')}")
    return 0


async def _resolve(challenge_id: str, note: str | None) -> int:
    challenge = await human_handler.resolve(challenge_id, note=note)
    print(json.dumps(challenge.to_doc(), indent=2, default=str))
    print("Marked as operator-confirmed; the waiting job will re-verify the live "
          "page before actually resuming.")
    return 0


async def _fail(challenge_id: str, reason: str | None) -> int:
    challenge = await human_handler.fail(challenge_id, reason=reason)
    print(json.dumps(challenge.to_doc(), indent=2, default=str))
    return 0


async def _anomalies(platform: str | None, status: str | None) -> int:
    events = await anomaly_repository.list(platform=platform, status=status)
    if not events:
        print("No anomaly events match that filter.")
        return 0
    for e in events:
        print(f"- {e.event_id}  [{e.severity}] platform={e.platform}  job_id={e.job_id}  "
              f"type={e.anomaly_type}  status={e.status}  at={e.created_at}")
        print(f"  expected={e.expected_value!r}  observed={e.observed_value!r}")
        print(f"  evidence: {e.evidence}")
        print(f"  recommended: {e.recommended_action}")
    return 0


async def _ack(event_id: str) -> int:
    await anomaly_repository.set_status(event_id, "acknowledged")
    event = await anomaly_repository.get(event_id)
    if event is None:
        print(f"No anomaly event '{event_id}' found.")
        return 1
    print(json.dumps(event.to_doc(), indent=2, default=str))
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("list", help="List challenges waiting on a human")

    p_resolve = sub.add_parser("resolve", help="Mark a challenge as operator-resolved")
    p_resolve.add_argument("challenge_id")
    p_resolve.add_argument("--note", default=None)

    p_fail = sub.add_parser("fail", help="Give up on a challenge")
    p_fail.add_argument("challenge_id")
    p_fail.add_argument("--reason", default=None)

    p_anomalies = sub.add_parser("anomalies", help="List Layer 2/3 anomaly events")
    p_anomalies.add_argument("--platform", default=None)
    p_anomalies.add_argument("--status", default=None, help="e.g. open, acknowledged")

    p_ack = sub.add_parser("ack", help="Acknowledge an anomaly event")
    p_ack.add_argument("event_id")

    args = parser.parse_args()
    if args.command == "list":
        raise SystemExit(asyncio.run(_list()))
    if args.command == "resolve":
        raise SystemExit(asyncio.run(_resolve(args.challenge_id, args.note)))
    if args.command == "fail":
        raise SystemExit(asyncio.run(_fail(args.challenge_id, args.reason)))
    if args.command == "anomalies":
        raise SystemExit(asyncio.run(_anomalies(args.platform, args.status)))
    if args.command == "ack":
        raise SystemExit(asyncio.run(_ack(args.event_id)))


if __name__ == "__main__":
    main()
