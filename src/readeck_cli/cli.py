"""Command-line interface definition for ``readeck``."""

from __future__ import annotations

import argparse
import sys

from readeck_cli import __version__
from readeck_cli.api import Api, CliError
from readeck_cli.commands import COMMANDS, cmd_auth
from readeck_cli.config import load_settings


def add_common_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--url", help="Readeck base URL (env: READECK_URL)")
    parser.add_argument("--token", help="Readeck API token (env: READECK_TOKEN)")
    parser.add_argument("--insecure", action="store_true", help="skip TLS certificate verification")
    parser.add_argument("--timeout", type=float, default=30.0, help="HTTP timeout in seconds (default 30)")
    parser.add_argument(
        "-o",
        "--output",
        choices=["pretty", "json"],
        help="output format (default: pretty on a terminal, json when piped)",
    )


def add_filter_args(parser: argparse.ArgumentParser) -> None:
    group = parser.add_argument_group("filters")
    group.add_argument("-q", "--query", help="full-text search string (see README for syntax)")
    group.add_argument("--since", metavar="WHEN", help="saved at or after WHEN (6m, 30d, 2w, 1y, 2026-01-01)")
    group.add_argument("--until", metavar="WHEN", help="saved at or before WHEN")
    group.add_argument("--title", help="filter by title")
    group.add_argument("--author", help="filter by author")
    group.add_argument("--site", help="filter by site name or domain")
    group.add_argument("--lang", help="filter by language code")
    group.add_argument("--labels", help="filter by labels (comma separated)")
    group.add_argument("--type", action="append", choices=["article", "photo", "video"])
    group.add_argument("--read-status", action="append", choices=["unread", "reading", "read"], dest="read_status")
    group.add_argument(
        "--marked",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="only favorites (--no-marked: only non-favorites)",
    )
    group.add_argument(
        "--archived",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="--archived: archived only; --no-archived: active only",
    )
    group.add_argument(
        "--has-notes",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="only bookmarks with a note and/or highlights",
    )
    group.add_argument("--collection", help="collection ID")
    group.add_argument("--sort", help="comma separated sort keys, e.g. -created,title")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="readeck",
        description="CLI for a self-hosted Readeck instance.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    search = sub.add_parser("search", help="search bookmarks", description="Search bookmarks.")
    add_common_args(search)
    add_filter_args(search)
    search.add_argument("--limit", type=int, default=20, help="page size, 1-100 (default 20)")
    search.add_argument("--offset", type=int, default=0)
    search.add_argument("--all", action="store_true", help="fetch all matching pages (up to --max)")
    search.add_argument("--max", type=int, default=500, help="cap for --all (default 500)")

    browse = sub.add_parser(
        "browse",
        help="pick a bookmark interactively (arrow keys, type to filter, live preview)",
        description="Browse matching bookmarks in a full-screen picker; Enter prints the selected bookmark.",
    )
    add_common_args(browse)
    add_filter_args(browse)
    browse.add_argument("--max", type=int, default=500, help="maximum number of bookmarks to load (default 500)")

    show = sub.add_parser("show", help="show one bookmark's metadata")
    add_common_args(show)
    show.add_argument("id")

    read = sub.add_parser(
        "read",
        help="read a bookmark's article (rendered on a terminal, Markdown when piped)",
        description="Show a bookmark's article: rendered with inline images on a terminal (in a "
        "pager when it is taller than the screen), the Markdown source when stdout is piped, with "
        "--raw, or with -o json.",
    )
    add_common_args(read)
    read.add_argument("id")
    read.add_argument("--out", help="write Markdown to this file instead of stdout")
    read.add_argument("--raw", action="store_true", help="print the Markdown source even on a terminal")
    read.add_argument("--no-pager", action="store_true", help="print the rendered article instead of paging it")

    highlights = sub.add_parser("highlights", help="list highlights, for the whole library or one bookmark")
    add_common_args(highlights)
    highlights.add_argument("id", nargs="?", help="bookmark ID (omit for the whole library)")
    highlights.add_argument("--limit", type=int, default=50)
    highlights.add_argument("--offset", type=int, default=0)

    labels = sub.add_parser("labels", help="list labels with counts")
    add_common_args(labels)

    collections = sub.add_parser("collections", help="list saved collections (saved searches)")
    add_common_args(collections)

    mirror = sub.add_parser("mirror", help="export matching articles as Markdown files (incremental)")
    add_common_args(mirror)
    add_filter_args(mirror)
    mirror.add_argument("--dir", required=True, help="destination directory")
    mirror.add_argument("--max", type=int, default=500, help="maximum number of bookmarks (default 500)")
    mirror.add_argument("--refresh", action="store_true", help="re-download already mirrored bookmarks")

    dedup = sub.add_parser(
        "dedup",
        help="merge bookmarks saved more than once (asks before changing anything)",
        description="Find links saved more than once and merge each group into one bookmark: keep the "
        "copy with highlights or a note, else the oldest; give it every copy's labels plus 'dedup', "
        "favorite it if any copy was, unarchive it if any copy was unarchived; delete the other copies. "
        "Groups whose titles differ (different pages that now redirect to one URL) or with highlights "
        "on several copies are listed and left alone. Shows the plan and asks before writing.",
    )
    add_common_args(dedup)
    dedup.add_argument("-f", "--force", action="store_true", help="apply the plan without asking")

    delete = sub.add_parser(
        "delete",
        help="delete one bookmark permanently (asks first)",
        description="Show a bookmark, ask, then delete it permanently (Readeck has no trash).",
    )
    add_common_args(delete)
    delete.add_argument("id")
    delete.add_argument("-f", "--force", action="store_true", help="delete without asking")

    info = sub.add_parser("info", help="show instance information")
    add_common_args(info)

    auth = sub.add_parser("auth", help="save or inspect Readeck credentials")
    add_common_args(auth)
    auth.add_argument(
        "action",
        nargs="?",
        choices=["login", "status", "logout"],
        default="login",
        help="login (default): prompt and save; status: show/verify config; logout: delete config file",
    )
    auth.add_argument("--no-verify", action="store_true", help="skip the connection check after login")

    return parser


def main(argv: list[str] | None = None) -> None:
    args = build_parser().parse_args(argv)
    if args.output is None:
        args.output = "pretty" if sys.stdout.isatty() else "json"
    try:
        if args.command == "auth":
            cmd_auth(args)
        else:
            settings = load_settings(args)
            api = Api(settings.url, settings.token, insecure=settings.insecure, timeout=settings.timeout)
            COMMANDS[args.command](api, settings.url, args)
    except CliError as exc:
        print(f"readeck: {exc}", file=sys.stderr)
        raise SystemExit(exc.code) from exc
