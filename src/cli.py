"""Command-line administration for headless OpenYuGi servers.

Run from the OpenYuGi root directory (where ``data/`` lives)::

    python -m src.cli api-key create --name mac-agent --scope write [--expires-days 90]
    python -m src.cli api-key list
    python -m src.cli api-key revoke <key-id>
    python -m src.cli backup export [--output FILE] [--no-images] [--no-photos] [--allow-pending-migration]
    python -m src.cli backup verify FILE
    python -m src.cli backup restore FILE [--mode replace|merge] [--yes]   (dry run without --yes)
    python -m src.cli history import-legacy [--dry-run]
    python -m src.cli openapi > web/openapi.json   (the schema the web app's types are made from)

Stop the server before ``backup restore --yes``; start it again afterwards.
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import os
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


def _print_json(value) -> None:
    print(json.dumps(value, indent=2, default=str))


def _cmd_backup_export(_service, args: argparse.Namespace) -> int:
    from src.core.audit import audit
    from src.services import backup_service

    output = args.output or backup_service.default_export_path(args.data_dir)
    try:
        manifest = backup_service.export_bundle(output, args.data_dir, include_images=not args.no_images,
                                                allow_pending_migration=args.allow_pending_migration, include_photos=not args.no_photos)
    except backup_service.BackupError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    audit.record("backup", "export", "export", after=manifest["counts"],
                 summary=f"Exported a backup ({manifest['counts']['files']} files)",
                 metadata={"format_version": manifest["format_version"], "bytes": manifest["total_bytes"],
                           "overlay_migration": manifest.get("overlay_migration"), "left_out": manifest["left_out"][:50]})
    _print_json({"output": output, "bytes": manifest["total_bytes"], "counts": manifest["counts"],
                 "overlay_migration": manifest.get("overlay_migration"), "left_out": manifest["left_out"]})
    return 0


def _cmd_backup_verify(_service, args: argparse.Namespace) -> int:
    from src.services import backup_service

    try:
        result = backup_service.verify_bundle(args.file)
    except backup_service.BackupError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    manifest = result["manifest"]
    _print_json({"ok": True, "files": result["files"], "bytes": result["bytes"],
                 "format_version": manifest["format_version"], "created_at": manifest.get("created_at"),
                 "app_version": manifest.get("app_version"), "counts": manifest.get("counts")})
    return 0


def _cmd_backup_restore(_service, args: argparse.Namespace) -> int:
    from src.services import backup_service

    try:
        if not args.yes:
            plan = backup_service.plan_restore(args.file, args.data_dir, args.mode)
            _print_json({"dry_run": True, **plan})
            print("Dry run only: nothing changed. Stop the server and add --yes to restore.", file=sys.stderr)
            return 0
        report = backup_service.restore_bundle(args.file, args.data_dir, args.mode,
                                               convert_legacy=not args.no_legacy)
    except backup_service.BackupError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    _print_json({k: v for k, v in report.items() if k != "plan"})
    return 0 if report["verified"] else 1


def _cmd_import_legacy(_service, args: argparse.Namespace) -> int:
    from src.core.audit import AuditLog
    from src.services.legacy_history import convert_legacy_history

    report = convert_legacy_history(args.data_dir, AuditLog(os.path.join(args.data_dir, "audit")), args.dry_run)
    _print_json(report if args.verbose else {k: v for k, v in report.items() if k != "files"})
    return 0 if report["ok"] else 1


def _cmd_openapi(_service, _args: argparse.Namespace) -> int:
    from src.web.app import openapi_document

    _print_json(openapi_document())
    return 0


def _cmd_ledger(_service, args: argparse.Namespace) -> int:
    from src.core.audit import audit
    from src.services.ledger import repair
    from src.services.ledger.journal import Journal, JournalError

    audit.set_directory(os.path.join(args.data_dir, "audit"))
    path = os.path.join(args.data_dir, "ledger", "journal.jsonl")
    mode = "cut" if args.cut else "restore"
    try:
        choose = {int(number): operation for number, _, operation in (one.partition(":") for one in args.choose)}
        found = repair.propose(path, mode, include_later=args.include_later, choose=choose)
        shown = {k: v for k, v in dataclasses.asdict(found).items() if k not in ("data", "learn")}
        _print_json(shown)
        if args.accept_missing:
            if found.state != "ok" or not found.later:
                print("Nothing to accept: no entry is missing, or the file needs a repair first.", file=sys.stderr)
                return 1
            if not args.yes:
                print("Nothing changed. Add --yes to go on without the entries listed as later.", file=sys.stderr)
                return 0
            repair.accept_missing(found.later)
            return 0
        if args.action == "check" or found.state != "damaged":
            return 0 if found.state == "ok" and not found.later else 1
        if not args.yes:
            print("Nothing changed. Stop the server and add --yes to save this result.", file=sys.stderr)
            return 0
        kept = repair.save(Journal(path), found.token, mode, accept_lost=args.accept_lost,
                           include_later=args.include_later, choose=choose)
    except (JournalError, ValueError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    print(f"Repaired. The damaged file was kept as {kept}", file=sys.stderr)
    return 0


def _cmd_users(_service: ApiKeyService, args: argparse.Namespace) -> int:
    """The way back in when no administrator can sign in: whoever can run commands on the server may use it."""
    import getpass

    from src.services.users import AccountError, user_store

    if args.action == "list":
        for user in user_store.list():
            print(f"{user.username}\t{user.role}\t{'active' if user.active else 'deactivated'}\t{user.id}")
        return 0
    user = user_store.by_username(args.username)
    if user is None:
        print(f"There is no account {args.username!r}", file=sys.stderr)
        return 1
    try:
        if args.action == "reset-password":
            password = getpass.getpass("New password: ") if sys.stdin.isatty() else sys.stdin.readline().rstrip("\n")
            user_store.set_password(user.id, password, by_admin=True)
        elif args.action == "make-admin":
            user_store.set_role(user.id, "admin")
        elif args.action == "activate":
            user_store.set_active(user.id, True)
    except AccountError as error:
        print(str(error), file=sys.stderr)
        return 1
    print(f"Done: {args.action} {user.username}. Its devices are signed out.", file=sys.stderr)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m src.cli", description="OpenYuGi administration")
    commands = parser.add_subparsers(dest="command", required=True)

    api_key = commands.add_parser("api-key", help="Manage API keys for /api/v1")
    actions = api_key.add_subparsers(dest="action", required=True)

    create = actions.add_parser("create", help="Create a key and print it once")
    create.add_argument("--name", required=True, help="Descriptive name, e.g. the agent or script using it")
    create.add_argument("--scope", required=True, choices=SCOPES, help="suggest: read decks and cards and send suggestions, nothing else; read < write < admin")
    create.add_argument("--expires-days", type=int, default=None, help="Expire after 1-3650 days (default: never)")
    create.set_defaults(handler=_cmd_create)

    list_parser = actions.add_parser("list", help="List keys (never shows key values)")
    list_parser.set_defaults(handler=_cmd_list)

    revoke = actions.add_parser("revoke", help="Revoke a key by id")
    revoke.add_argument("key_id")
    revoke.set_defaults(handler=_cmd_revoke)

    backup = commands.add_parser("backup", help="Export, verify and restore whole-instance backups")
    backup_actions = backup.add_subparsers(dest="action", required=True)
    export = backup_actions.add_parser("export", help="Write a backup bundle (default: data/backups/)")
    export.add_argument("--output", help="Bundle path (.zip)")
    export.add_argument("--no-images", action="store_true", help="Leave out the card image cache")
    export.add_argument("--no-photos", action="store_true", help="Leave out the photos of scanned cards that wait for a look")
    export.add_argument("--allow-pending-migration", action="store_true",
                        help="Export although the catalog overlay migration is not done; "
                             "the instance it is restored on runs it")
    export.set_defaults(handler=_cmd_backup_export)
    verify = backup_actions.add_parser("verify", help="Check a bundle's manifest and checksums")
    verify.add_argument("file")
    verify.set_defaults(handler=_cmd_backup_verify)
    restore = backup_actions.add_parser("restore", help="Dry run (default) or restore a bundle")
    restore.add_argument("file")
    restore.add_argument("--mode", choices=("replace", "merge"), default="replace")
    restore.add_argument("--yes", action="store_true", help="Really restore (stop the server first)")
    restore.add_argument("--no-legacy", action="store_true", help="Skip the legacy changelog conversion")
    restore.set_defaults(handler=_cmd_backup_restore)

    history = commands.add_parser("history", help="Audit history maintenance")
    history_actions = history.add_subparsers(dest="action", required=True)
    legacy = history_actions.add_parser("import-legacy", help="Convert data/changelogs into history (idempotent)")
    legacy.add_argument("--dry-run", action="store_true")
    legacy.add_argument("--verbose", action="store_true", help="Include the per-file report")
    legacy.set_defaults(handler=_cmd_import_legacy)

    accounts = commands.add_parser("users", help="Accounts, for an administrator locked out (multi-user)")
    account_actions = accounts.add_subparsers(dest="action", required=True)
    account_actions.add_parser("list", help="Every account, its role and state").set_defaults(handler=_cmd_users)
    for name, text in (("reset-password", "Set a new password (asked for, or read from standard input)"),
                       ("make-admin", "Give the account the administrator's role"), ("activate", "Activate the account")):
        one = account_actions.add_parser(name, help=text)
        one.add_argument("username")
        one.set_defaults(handler=_cmd_users)

    openapi = commands.add_parser("openapi", help="Print the OpenAPI schema of /api/v1")
    openapi.set_defaults(handler=_cmd_openapi)

    ledger = commands.add_parser("ledger", help="Check and repair the ledger")
    ledger_actions = ledger.add_subparsers(dest="action", required=True)
    check = ledger_actions.add_parser("check", help="Say whether every entry can be read and proven")
    fix = ledger_actions.add_parser("repair", help="Show (default) or save what the history can bring back")
    fix.add_argument("--yes", action="store_true", help="Save the result shown (stop the server first)")
    fix.add_argument("--accept-lost", action="store_true", help="Accept entries that are lost or cannot be proven")
    fix.add_argument("--accept-missing", action="store_true",
                     help="Go on without entries the history knows but the file does not have")
    for one in (check, fix):
        one.add_argument("--choose", action="append", default=[], metavar="NUMBER:OPERATION",
                         help="Take this candidate of the history for an entry the file does not decide")
        one.add_argument("--cut", action="store_true", help="Keep only the entries before the damaged line")
        one.add_argument("--include-later", action="store_true",
                         help="Also add entries the history knows but the file does not have")
        one.set_defaults(handler=_cmd_ledger, yes=False, accept_lost=False, accept_missing=False)

    for sub in (export, verify, restore, legacy, check, fix):
        sub.add_argument("--data-dir", default="data", help=argparse.SUPPRESS)
    return parser


def main(argv: Sequence[str] | None = None, service: ApiKeyService = api_key_service) -> int:
    args = build_parser().parse_args(argv)
    # Changes made from the command line are the owner's, through the "system" channel.
    with acting_as(Actor(kind="user", name="local-user", source="system")):
        return args.handler(service, args)


if __name__ == "__main__":
    sys.exit(main())
