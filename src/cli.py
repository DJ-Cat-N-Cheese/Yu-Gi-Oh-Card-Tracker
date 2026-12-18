"""Command-line administration for headless OpenYuGi servers.

Run from the OpenYuGi root directory (where ``data/`` lives)::

    python -m src.cli api-key create --name mac-agent --scope write [--expires-days 90]
    python -m src.cli api-key list
    python -m src.cli api-key revoke <key-id>
"""

from __future__ import annotations

import argparse
import sys
from typing import Sequence

from src.core.actor_context import Actor, acting_as
from src.services.api_key_service import SCOPES, ApiKeyService, ApiKeyStoreUnavailable, api_key_service


def _cmd_create(service: ApiKeyService, args: argparse.Namespace) -> int:
    try:
        created = service.create_key(args.name, args.scope, args.expires_days)
    except ValueError as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    except ApiKeyStoreUnavailable as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    record = created.record
    print(f"Created API key {record.prefix} (id {record.id}, name {record.name!r}, scope {record.scope}).", file=sys.stderr)
    if record.expires_at:
        print(f"Expires: {record.expires_at}", file=sys.stderr)
    print("Store this key now; it will not be shown again:", file=sys.stderr)
    # The key alone goes to stdout so it can be captured: KEY=$(python -m src.cli api-key create ...)
    print(created.key)
    return 0


def _cmd_list(service: ApiKeyService, _args: argparse.Namespace) -> int:
    records = service.list_keys()
    if not records:
        print("No API keys.")
        return 0
    rows = [("ID", "NAME", "SCOPE", "STATUS", "CREATED", "LAST USED", "EXPIRES")]
    for record in records:
        rows.append(
            (
                record.id,
                record.name,
                record.scope,
                record.status,
                record.created_at or "-",
                record.last_used_at or "-",
                record.expires_at or "never",
            )
        )
    widths = [max(len(str(row[index])) for row in rows) for index in range(len(rows[0]))]
    for row in rows:
        print("  ".join(str(value).ljust(width) for value, width in zip(row, widths)).rstrip())
    return 0


def _cmd_revoke(service: ApiKeyService, args: argparse.Namespace) -> int:
    try:
        record = service.revoke_key(args.key_id)
    except KeyError:
        print(f"error: no API key with id {args.key_id!r}", file=sys.stderr)
        return 1
    except ApiKeyStoreUnavailable as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    print(f"Revoked API key {record.id} ({record.name!r}).")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m src.cli", description="OpenYuGi administration")
    commands = parser.add_subparsers(dest="command", required=True)

    api_key = commands.add_parser("api-key", help="Manage API keys for /api/v1")
    actions = api_key.add_subparsers(dest="action", required=True)

    create = actions.add_parser("create", help="Create a key and print it once")
    create.add_argument("--name", required=True, help="Descriptive name, e.g. the agent or script using it")
    create.add_argument("--scope", required=True, choices=SCOPES, help="read < write < admin")
    create.add_argument("--expires-days", type=int, default=None, help="Expire after 1-3650 days (default: never)")
    create.set_defaults(handler=_cmd_create)

    list_parser = actions.add_parser("list", help="List keys (never shows key values)")
    list_parser.set_defaults(handler=_cmd_list)

    revoke = actions.add_parser("revoke", help="Revoke a key by id")
    revoke.add_argument("key_id")
    revoke.set_defaults(handler=_cmd_revoke)
    return parser


def main(argv: Sequence[str] | None = None, service: ApiKeyService = api_key_service) -> int:
    args = build_parser().parse_args(argv)
    # Changes made from the command line are the owner's, through the "system" channel.
    with acting_as(Actor(kind="user", name="local-user", source="system")):
        return args.handler(service, args)


if __name__ == "__main__":
    sys.exit(main())
