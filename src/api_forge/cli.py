"""Command-line interface: init, scan, openapi, serve, and credits."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from .connectors.registry import default_registry
from .credits import CreditLedger
from .errors import ApiForgeError
from .starter import create_starter_database
from .openapi import generate_openapi
from .server import make_server


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="api-forge", description="Forge a real API from a scanned source.")
    subparsers = parser.add_subparsers(dest="command", required=True)

    init = subparsers.add_parser(
        "init", help="create a starter SQLite database with sample data"
    )
    init.add_argument("--db", default="starter.db", help="database path to create")

    for name, help_text in (
        ("scan", "scan and print the normalized schema as JSON"),
        ("openapi", "generate an OpenAPI 3.1 document"),
        ("serve", "serve the real CRUD API over HTTP"),
    ):
        command = subparsers.add_parser(name, help=help_text)
        command.add_argument(
            "--connector",
            default=os.environ.get("API_FORGE_CONNECTOR", "sqlite"),
            help="registered connector name (env: API_FORGE_CONNECTOR)",
        )
        command.add_argument(
            "--db",
            default=os.environ.get("API_FORGE_DB"),
            required="API_FORGE_DB" not in os.environ,
            help="connector target; SQLite database path (env: API_FORGE_DB)",
        )
        if name == "openapi":
            command.add_argument("--out", help="write to this file instead of stdout")
        if name == "serve":
            # argparse converts string defaults only when they are used, so
            # explicit flags and unrelated subcommands ignore invalid defaults.
            command.add_argument(
                "--host",
                default=os.environ.get("API_FORGE_HOST", "127.0.0.1"),
                help="bind host (env: API_FORGE_HOST)",
            )
            command.add_argument(
                "--port",
                type=int,
                default=os.environ.get("API_FORGE_PORT", os.environ.get("PORT", "8000")),
                help="bind port (env: API_FORGE_PORT or PORT)",
            )
            command.add_argument(
                "--schema-refresh-seconds",
                type=float,
                default=os.environ.get("API_FORGE_SCHEMA_REFRESH_SECONDS", "1.0"),
                help="schema cache TTL before rescanning; 0 rescans every request",
            )
            command.add_argument(
                "--credits-ledger",
                default=os.environ.get("API_FORGE_CREDITS_LEDGER"),
                help="append-only credit ledger path (env: API_FORGE_CREDITS_LEDGER)",
            )

    credits = subparsers.add_parser(
        "credits", help="internal routing-credit ledger (not provider credits)"
    )
    credits.add_argument(
        "--ledger",
        default=os.environ.get("API_FORGE_CREDITS_LEDGER", "api-forge-credits.jsonl"),
        help="ledger path (env: API_FORGE_CREDITS_LEDGER)",
    )
    credit_sub = credits.add_subparsers(dest="credits_command", required=True)
    for name in ("earn", "spend"):
        item = credit_sub.add_parser(name, help=f"{name} credits")
        item.add_argument("account")
        item.add_argument("amount", type=int)
        item.add_argument("--reason", required=True)
        item.add_argument("--task")
        if name == "earn":
            item.add_argument("--origin", required=True, choices=[
                "official_reward", "referral", "marketplace",
                "verified_savings", "official_balance",
            ], help="real verifiable credit origin")
            item.add_argument("--evidence-id", required=True, help="provider receipt/event id")
            item.add_argument("--evidence-url", help="https receipt/event URL")
            item.add_argument("--rule", required=True, help="official rule/mechanism")
            item.add_argument("--idempotency-key", required=True)
    balance = credit_sub.add_parser("balance", help="show balances and low alerts")
    balance.add_argument("--threshold", type=int, default=0)
    history = credit_sub.add_parser("history", help="show ledger history")
    history.add_argument("--account")
    history.add_argument("--limit", type=int, default=100)
    credit_sub.add_parser("verify", help="verify hash chain and balances")
    route = credit_sub.add_parser("route", help="advise cheapest affordable route")
    route.add_argument(
        "--candidate",
        action="append",
        required=True,
        metavar="ACCOUNT:COST[:THRESHOLD]",
        help="repeat for each connector/provider budget",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    # Hidden backward-compatible aliases; `init` is the documented command.
    if argv is None:
        argv = sys.argv[1:]
    argv = list(argv)
    if argv and argv[0] in ("sample", "demo"):
        argv[0] = "init"
    args = build_parser().parse_args(argv)
    if args.command == "credits":
        try:
            return _run_credits(args)
        except (ApiForgeError, ValueError) as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
    if args.command == "init":
        path = create_starter_database(args.db)
        print(f"Starter database created: {path}")
        return 0

    connector = default_registry().create(args.connector, args.db)
    if args.command == "scan":
        print(json.dumps(connector.scan().to_dict(), indent=2, ensure_ascii=False))
        return 0
    if args.command == "openapi":
        document = json.dumps(generate_openapi(connector.scan()), indent=2, ensure_ascii=False)
        if args.out:
            Path(args.out).write_text(document + "\n", encoding="utf-8")
            print(f"OpenAPI document written: {args.out}")
        else:
            print(document)
        return 0
    if args.command == "serve":
        server = make_server(
            connector,
            args.host,
            args.port,
            schema_refresh_interval=args.schema_refresh_seconds,
            credit_ledger=CreditLedger(args.credits_ledger) if args.credits_ledger else None,
        )
        host, port = server.server_address[:2]
        print(f"API Forge serving on http://{host}:{port} (Ctrl+C to stop)", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            print("\nStopped.", file=sys.stderr)
        finally:
            server.server_close()
        return 0
    return 2


def _run_credits(args: argparse.Namespace) -> int:
    ledger = CreditLedger(args.ledger)
    if args.credits_command in ("earn", "spend"):
        evidence = {}
        if args.credits_command == "earn":
            evidence = {
                "origin": args.origin,
                "evidence_id": args.evidence_id,
                "evidence_url": args.evidence_url,
                "rule": args.rule,
                "idempotency_key": args.idempotency_key,
            }
        entry = ledger.append(
            account=args.account,
            kind=args.credits_command,
            amount=args.amount,
            reason=args.reason,
            task=args.task,
            **evidence,
        )
        print(json.dumps(entry.to_dict(), indent=2, ensure_ascii=False))
    elif args.credits_command == "balance":
        print(json.dumps({
            "unit": "api_forge_credits",
            "balances": ledger.balances(),
            "alerts": ledger.alerts(threshold=args.threshold),
            "note": "Balances come only from evidenced earn entries; see docs/CREDITS.md.",
        }, indent=2, ensure_ascii=False))
    elif args.credits_command == "history":
        print(json.dumps(
            [e.to_dict() for e in ledger.history(account=args.account, limit=args.limit)],
            indent=2, ensure_ascii=False,
        ))
    elif args.credits_command == "verify":
        print(json.dumps(ledger.verify(), indent=2, ensure_ascii=False))
    elif args.credits_command == "route":
        candidates = []
        for raw in args.candidate:
            parts = raw.split(":")
            if len(parts) not in (2, 3):
                raise ValueError("candidate must be ACCOUNT:COST[:THRESHOLD]")
            try:
                candidate = {"account": parts[0], "cost": int(parts[1])}
                if len(parts) == 3:
                    candidate["threshold"] = int(parts[2])
            except ValueError:
                raise ValueError("candidate cost/threshold must be integers") from None
            candidates.append(candidate)
        print(json.dumps(ledger.route(candidates), indent=2, ensure_ascii=False))
    return 0
