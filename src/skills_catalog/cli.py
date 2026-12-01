"""Command-line access to the catalog.

Publishing (PRD FR-01) is Developer 1's act and the PRD does not require it to
go through an assistant, so it is available as a command. The CLI is also a
second adapter over the service layer, which keeps working if the assistant
access path changes (PRD section 9).
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .db import ENV_VAR, default_database_url
from .errors import CatalogError, ValidationError
from .service import Catalog


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="skills-catalog",
        description="Publish, discover and retrieve reusable AI-assistant skills.",
        epilog=f"The catalog database is chosen by {ENV_VAR} (default: {default_database_url()}).",
    )
    parser.add_argument(
        "--db-url",
        default=None,
        help=f"Database URL, overriding {ENV_VAR}.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    publish = sub.add_parser("publish", help="Publish a skill directory, or a new version of it.")
    publish.add_argument("source_dir", help="Directory containing SKILL.md.")

    search = sub.add_parser("search", help="Find published skills matching a need.")
    search.add_argument("query", nargs="+", help="What you need, in your own words.")
    search.add_argument("--limit", type=int, default=10)

    sub.add_parser("list", help="List every skill in the catalog.")

    get = sub.add_parser("get", help="Print a published skill.")
    get.add_argument("name")
    get.add_argument("--version", type=int, default=None, help="An earlier version.")
    get.add_argument(
        "--manifest-only", action="store_true", help="Print just SKILL.md, nothing else."
    )

    history = sub.add_parser("history", help="Show a skill's version history.")
    history.add_argument("name")

    diff = sub.add_parser("diff", help="Show what changed between two versions.")
    diff.add_argument("name")
    diff.add_argument(
        "--from", dest="from_version", type=int, default=None,
        help="The earlier version (default: the one before --to).",
    )
    diff.add_argument(
        "--to", dest="to_version", type=int, default=None,
        help="The later version (default: the latest).",
    )

    install = sub.add_parser("install", help="Write a skill to disk, ready to use.")
    install.add_argument("name")
    install.add_argument("destination", help="Directory to install into.")
    install.add_argument("--version", type=int, default=None)
    install.add_argument("--overwrite", action="store_true")
    install.add_argument(
        "--flat",
        action="store_true",
        help="Write into the destination itself instead of a subdirectory named after the skill.",
    )

    sub.add_parser("serve", help="Run the MCP server on stdio for an AI assistant.")
    sub.add_parser("migrate", help="Apply database migrations and exit.")

    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    if args.command == "serve":
        # Imported lazily so the rest of the CLI does not pay for the MCP stack.
        from .mcp_server import create_server

        create_server(Catalog.open(args.db_url)).run("stdio")
        return 0

    try:
        with Catalog.open(args.db_url) as catalog:
            return _dispatch(args, catalog)
    except CatalogError as exc:
        # Domain errors are expected outcomes, so print the message without a
        # traceback.
        print(f"error: {exc}", file=sys.stderr)
        return 2


def _dispatch(args: argparse.Namespace, catalog: Catalog) -> int:
    if args.command == "migrate":
        print(f"Schema is up to date at {catalog.engine.url}.")
        return 0

    if args.command == "publish":
        result = catalog.publish(Path(args.source_dir))
        if not result.created:
            print(
                f"{result.name} is already published at v{result.version} with identical "
                f"content; no new version created."
            )
        elif result.previous_version is None:
            print(f"Published {result.name} v1 ({result.file_count} file(s)).")
        else:
            print(
                f"Published {result.name} v{result.version} ({result.file_count} file(s)). "
                f"v{result.previous_version} remains available."
            )
        print(f"  digest {result.content_digest}")
        return 0

    if args.command == "search":
        query = " ".join(args.query)
        hits = catalog.search(query, args.limit)
        if not hits:
            print(f"No skills match {query!r}.")
            return 1
        for hit in hits:
            print(f"{hit.name}  (v{hit.latest_version})")
            print(f"    {hit.description}")
        return 0

    if args.command == "list":
        hits = catalog.list_skills()
        if not hits:
            print("The catalog is empty.")
            return 0
        for hit in hits:
            print(f"{hit.name}  (v{hit.latest_version})  {hit.published_at:%Y-%m-%d}")
            print(f"    {hit.description}")
        return 0

    if args.command == "get":
        payload = catalog.get(args.name, args.version)
        if args.manifest_only:
            print(payload.manifest_text, end="")
            return 0
        marker = "" if payload.is_latest else f"  (latest is v{payload.latest_version})"
        print(f"# {payload.name} v{payload.version}{marker}")
        print(f"# published {payload.published_at:%Y-%m-%d %H:%M:%S %Z}")
        print(f"# digest {payload.content_digest}")
        for path in sorted(payload.files):
            print(f"\n----- {path} -----")
            try:
                sys.stdout.write(payload.files[path].decode("utf-8"))
            except UnicodeDecodeError:
                print(f"<{len(payload.files[path])} bytes of binary content>")
        return 0

    if args.command == "history":
        for entry in catalog.history(args.name):
            change = "initial version" if entry.changes is None else entry.changes.describe()
            print(
                f"v{entry.version}  {entry.published_at:%Y-%m-%d %H:%M:%S %Z}  "
                f"{entry.file_count} file(s)  {entry.content_digest[:12]}"
            )
            print(f"    {change}")
        return 0

    if args.command == "diff":
        result = catalog.diff(args.name, args.from_version, args.to_version)
        print(f"# {result.name} v{result.from_version} -> v{result.to_version}")
        print(result.text or "No content differences.")
        return 0

    if args.command == "install":
        result = catalog.install(
            args.name,
            args.destination,
            args.version,
            overwrite=args.overwrite,
            into_subdirectory=not args.flat,
        )
        print(f"Installed {result.name} v{result.version} to {result.destination}")
        for path in result.files:
            print(f"  {path}")
        for note in result.notes():
            print(note)
        print(f"Verified against published digest {result.content_digest[:12]}.")
        return 0

    raise ValidationError(f"Unknown command {args.command!r}.")


if __name__ == "__main__":
    raise SystemExit(main())
