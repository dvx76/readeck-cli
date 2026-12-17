"""Command implementations for the Readeck CLI."""

from __future__ import annotations

import argparse
import collections
import datetime
import getpass
import itertools
import json
import os
import re
import sys
import urllib.parse
from collections.abc import Callable
from pathlib import Path
from typing import Any

from readeck_cli import pretty, reader, tui
from readeck_cli.api import Api, CliError, fail
from readeck_cli.config import (
    DEFAULT_CONFIG_PATH,
    clear_settings,
    read_config_file,
    resolve_settings,
    save_settings,
)
from readeck_cli.utils import (
    bool_param,
    dump_json,
    mask_token,
    slugify,
    summarize,
    time_token,
)


def build_filter_params(args: argparse.Namespace) -> dict[str, Any]:
    """Map parsed filter arguments to Readeck query parameters."""
    params: dict[str, Any] = {
        "search": args.query,
        "title": args.title,
        "author": args.author,
        "site": args.site,
        "lang": args.lang,
        "labels": args.labels,
        "type": args.type or None,
        "read_status": args.read_status or None,
        "is_marked": bool_param(args.marked),
        "is_archived": bool_param(args.archived),
        "has_notes": bool_param(args.has_notes),
        "collection": args.collection,
        "range_start": time_token(args.since),
        "range_end": time_token(args.until),
        "sort": args.sort,
    }
    return {k: v for k, v in params.items() if v is not None}


def describe_filters(args: argparse.Namespace) -> str:
    """One-line human summary of the active search filters (pretty output)."""
    parts = [f'"{args.query}"'] if args.query else []
    for name in ("since", "until", "title", "author", "site", "lang", "labels", "collection"):
        if getattr(args, name):
            parts.append(f"{name} {getattr(args, name)}")
    for name in ("type", "read_status"):
        if getattr(args, name):
            parts.append(",".join(getattr(args, name)))
    for name, yes, no in (
        ("marked", "favorites", "not favorites"),
        ("archived", "archived", "not archived"),
        ("has_notes", "with notes", "without notes"),
    ):
        if getattr(args, name) is not None:
            parts.append(yes if getattr(args, name) else no)
    return " · ".join(parts)


def emit(args: argparse.Namespace, payload: Any, render: Callable[[Any], None]) -> None:
    """Print ``payload`` as JSON or through its pretty renderer, per ``-o/--output``."""
    if args.output == "json":
        dump_json(payload)
    else:
        render(payload)


def fetch_page(api: Api, args: argparse.Namespace, limit: int, offset: int) -> tuple[list[dict], int]:
    params = build_filter_params(args)
    params["limit"] = limit
    params["offset"] = offset
    headers, data = api.json("GET", "/bookmarks", params)
    total = int(headers.get("Total-Count", len(data)))
    return data, total


def fetch_every(api: Api, path: str) -> list[dict]:
    """Every item of a paginated list endpoint (no filters, no cap)."""
    collected: list[dict] = []
    while True:
        headers, page = api.json("GET", path, {"limit": 100, "offset": len(collected)})
        collected.extend(page)
        if not page or len(collected) >= int(headers.get("Total-Count", 0) or 0):
            return collected


def confirm(args: argparse.Namespace, question: str) -> bool:
    """Ask before a write. ``--force`` skips the question; without a terminal nothing is written."""
    if args.force:
        return True
    if not sys.stdin.isatty():
        raise CliError("refusing to write without confirmation; rerun with --force", 2)
    print(f"  {question} [y/N] ", end="", file=sys.stderr, flush=True)
    try:
        answer = input()
    except EOFError, KeyboardInterrupt:
        print(file=sys.stderr)
        return False
    return answer.strip().lower() in ("y", "yes")


def fetch_all(api: Api, args: argparse.Namespace, max_items: int) -> tuple[list[dict], int]:
    collected: list[dict] = []
    total = 0
    offset = 0
    while len(collected) < max_items:
        page, total = fetch_page(api, args, min(100, max_items - len(collected)), offset)
        collected.extend(page)
        offset += len(page)
        if not page or offset >= total:
            break
    return collected[:max_items], total


def cmd_search(api: Api, base_url: str, args: argparse.Namespace) -> None:
    if not 1 <= args.limit <= 100:
        fail("--limit must be between 1 and 100", 2)
    if args.offset < 0:
        fail("--offset must be >= 0", 2)
    if args.all:
        bookmarks, total = fetch_all(api, args, args.max)
    else:
        bookmarks, total = fetch_page(api, args, args.limit, args.offset)
    payload = {
        "total": total,
        "count": len(bookmarks),
        "offset": args.offset,
        "bookmarks": [summarize(b, base_url) for b in bookmarks],
    }
    by_created = (args.sort or "-created").split(",")[0].lstrip("-") == "created"
    emit(
        args,
        payload,
        lambda p: pretty.bookmark_list(p["bookmarks"], total, args.offset, describe_filters(args), by_created),
    )


def cmd_browse(api: Api, base_url: str, args: argparse.Namespace) -> None:
    tui.ensure_terminal()  # fail before fetching anything
    bookmarks, total = fetch_all(api, args, args.max)
    chosen = tui.browse([summarize(b, base_url) for b in bookmarks], total, describe_filters(args), api)
    if chosen is None:
        raise SystemExit(130)
    emit(args, chosen, pretty.bookmark)


def cmd_show(api: Api, base_url: str, args: argparse.Namespace) -> None:
    _, data = api.json("GET", f"/bookmarks/{args.id}")
    emit(args, summarize(data, base_url), pretty.bookmark)


def cmd_read(api: Api, base_url: str, args: argparse.Namespace) -> None:
    _, body = api.request("GET", f"/bookmarks/{args.id}/article.md", accept="text/markdown")
    text = body.decode("utf-8", "replace")
    if args.out:
        path = Path(args.out).expanduser()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        receipt = {
            "id": args.id,
            "path": str(path),
            "bytes": len(body),
            "readeck_url": f"{base_url}/bookmarks/{args.id}",
        }
        emit(args, receipt, pretty.record)
    elif args.output == "pretty" and not args.raw:
        _, data = api.json("GET", f"/bookmarks/{args.id}")
        reader.show(text, summarize(data, base_url), api, paging="never" if args.no_pager else "auto")
    else:
        sys.stdout.write(text)
        if text and not text.endswith("\n"):
            sys.stdout.write("\n")


def cmd_highlights(api: Api, base_url: str, args: argparse.Namespace) -> None:
    if args.id:
        _, data = api.json("GET", f"/bookmarks/{args.id}/annotations")
    else:
        _, data = api.json("GET", "/bookmarks/annotations", {"limit": args.limit, "offset": args.offset})
    keys = ("id", "text", "created", "bookmark_id", "bookmark_title", "bookmark_url", "bookmark_site_name")
    highlights = [{k: h[k] for k in keys if h.get(k) not in (None, "")} for h in data]
    emit(args, highlights, pretty.highlights)


def cmd_labels(api: Api, base_url: str, args: argparse.Namespace) -> None:
    _, data = api.json("GET", "/bookmarks/labels")
    labels = [{"name": x.get("name", ""), "count": x.get("count", 0)} for x in data]
    labels.sort(key=lambda x: (-x["count"], x["name"]))
    emit(args, labels, pretty.labels)


def cmd_collections(api: Api, base_url: str, args: argparse.Namespace) -> None:
    _, data = api.json("GET", "/bookmarks/collections")
    keys = (
        "id",
        "name",
        "search",
        "title",
        "author",
        "site",
        "labels",
        "type",
        "read_status",
        "is_marked",
        "is_archived",
        "range_start",
        "range_end",
        "is_pinned",
    )
    collections = [{k: c[k] for k in keys if c.get(k) not in (None, "", [])} for c in data]
    emit(args, collections, pretty.collections)


def cmd_info(api: Api, base_url: str, args: argparse.Namespace) -> None:
    _, data = api.json("GET", "/info")
    emit(args, data, pretty.record)


def cmd_mirror(api: Api, base_url: str, args: argparse.Namespace) -> None:
    root = Path(args.dir).expanduser()
    root.mkdir(parents=True, exist_ok=True)
    index_path = root / "_index.json"
    index: dict[str, Any] = {"version": 1, "bookmarks": {}}
    if index_path.exists() and not args.refresh:
        try:
            index = json.loads(index_path.read_text(encoding="utf-8"))
            index.setdefault("bookmarks", {})
        except (OSError, json.JSONDecodeError) as exc:
            raise CliError(f"cannot read mirror index {index_path}: {exc}") from exc

    if args.sort is None:
        args.sort = "-created"
    bookmarks, total = fetch_all(api, args, args.max)
    added: list[str] = []
    skipped = 0
    failed: list[dict[str, str]] = []
    for bookmark in bookmarks:
        bid = bookmark["id"]
        recorded = index["bookmarks"].get(bid)
        if recorded and not args.refresh and (root / recorded["file"]).exists():
            skipped += 1
            continue
        try:
            _, body = api.request("GET", f"/bookmarks/{bid}/article.md", accept="text/markdown")
        except CliError as exc:
            failed.append({"id": bid, "title": bookmark.get("title", ""), "error": str(exc)})
            continue
        created = (bookmark.get("created") or "")[:10]
        name = f"{created}-{slugify(bookmark.get('title') or 'untitled')}-{bid}.md"
        (root / name).write_text(body.decode("utf-8", "replace"), encoding="utf-8")
        index["bookmarks"][bid] = {
            "file": name,
            "title": bookmark.get("title", ""),
            "created": bookmark.get("created", ""),
            "url": bookmark.get("url", ""),
        }
        added.append(name)

    index["updated"] = datetime.datetime.now().astimezone().isoformat(timespec="seconds")
    index_path.write_text(json.dumps(index, ensure_ascii=False, indent=1), encoding="utf-8")
    summary = {"dir": str(root), "matched": total, "added": len(added), "skipped": skipped, "failed": failed}
    emit(args, summary, pretty.record)


DEDUP_LABEL = "dedup"
WORD_RX = re.compile(r"[^\W_]+")


def dedup_key(url: str) -> str:
    """The link a bookmark saves, ignoring the scheme, ``www.``, a trailing slash, the fragment and
    tracking parameters (``utm_*``, ``fbclid``, ``gclid``). Other query parameters still count."""
    parts = urllib.parse.urlsplit(url.strip())
    query = [
        (k, v)
        for k, v in urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
        if not k.lower().startswith("utm_") and k.lower() not in ("fbclid", "gclid")
    ]
    host = parts.netloc.lower().removeprefix("www.")
    return host + parts.path.rstrip("/") + ("?" + urllib.parse.urlencode(query) if query else "")


def title_words(bookmark: dict[str, Any]) -> set[str]:
    words = set(WORD_RX.findall((bookmark.get("title") or "").lower()))
    site = set(WORD_RX.findall(f"{bookmark.get('site_name') or ''} {bookmark.get('site') or ''}".lower()))
    return words - site or words


def same_article(copies: list[dict[str, Any]]) -> bool:
    """Whether the copies' titles agree: every pair shares more than half the words of the shorter
    title, leaving out the site's name. Old saves of different pages that now redirect to one URL
    keep their own titles and fail this check."""
    sets = [words for words in map(title_words, copies) if words]
    return all(len(a & b) / min(len(a), len(b)) > 0.5 for a, b in itertools.combinations(sets, 2))


def dedup_plan(bookmarks: list[dict], highlights: collections.Counter, base_url: str) -> dict[str, Any]:
    """Group bookmarks saved more than once and decide, per group, which copy stays and what it gains."""
    groups: dict[str, list[dict]] = collections.defaultdict(list)
    for bookmark in bookmarks:
        if not bookmark.get("is_deleted"):
            groups[dedup_key(bookmark.get("url") or "")].append(bookmark)
    merges: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    for copies in groups.values():
        if len(copies) < 2:
            continue
        copies.sort(key=lambda b: b.get("created") or "")
        entries = [
            {
                "id": b["id"],
                "title": b.get("title") or "",
                "url": b.get("url") or "",
                "created": b.get("created") or "",
                "labels": b.get("labels") or [],
                "is_marked": bool(b.get("is_marked")),
                "is_archived": bool(b.get("is_archived")),
                "read_progress": b.get("read_progress") or 0,
                "highlights": highlights[b["id"]],
                "has_note": bool(b.get("note")),
                "loaded": b.get("loaded", True),
                "readeck_url": f"{base_url}/bookmarks/{b['id']}",
            }
            for b in copies
        ]
        annotated = [e for e in entries if e["highlights"] or e["has_note"]]
        if not same_article(copies):
            skipped.append({"reason": "different_titles", "bookmarks": entries})
            continue
        if len(annotated) > 1:
            skipped.append({"reason": "several_annotated", "bookmarks": entries})
            continue
        loaded = [e for e in entries if e["loaded"]]
        if annotated:
            keep, reason = annotated[0], "has highlights or a note"
        elif loaded and loaded[0] is not entries[0]:
            keep, reason = loaded[0], "oldest that loaded"
        else:
            keep, reason = entries[0], "oldest"
        changes: dict[str, Any] = {}
        labels = dict.fromkeys([*(name for e in entries for name in e["labels"]), DEDUP_LABEL])
        added = [name for name in labels if name not in keep["labels"]]
        if added:
            changes["add_labels"] = added
        if not keep["is_marked"] and any(e["is_marked"] for e in entries):
            changes["is_marked"] = True
        if keep["is_archived"] and not all(e["is_archived"] for e in entries):
            changes["is_archived"] = False
        merges.append(
            {"keep": keep | {"reason": reason}, "delete": [e for e in entries if e is not keep], "changes": changes}
        )
    merges.sort(key=lambda g: (-len(g["delete"]), g["keep"]["title"].casefold()))
    return {
        "bookmarks": len(bookmarks),
        "groups": merges,
        "delete_count": sum(len(g["delete"]) for g in merges),
        "skipped": skipped,
    }


def cmd_dedup(api: Api, base_url: str, args: argparse.Namespace) -> None:
    bookmarks = fetch_every(api, "/bookmarks")
    highlights = collections.Counter(h.get("bookmark_id") for h in fetch_every(api, "/bookmarks/annotations"))
    plan = dedup_plan(bookmarks, highlights, base_url)
    emit(args, plan, pretty.dedup_plan)
    groups = plan["groups"]
    if not groups:
        return
    if not confirm(args, "Apply these changes?"):
        print("  Nothing changed.", file=sys.stderr)
        return
    for index, group in enumerate(groups, 1):
        keep = group["keep"]
        try:
            if group["changes"]:
                api.request("PATCH", f"/bookmarks/{keep['id']}", body=group["changes"])
            for copy in group["delete"]:
                api.request("DELETE", f"/bookmarks/{copy['id']}")
        except (CliError, KeyboardInterrupt) as exc:
            pretty.dedup_step(index, len(groups), group, failed=True)
            reason = "interrupted" if isinstance(exc, KeyboardInterrupt) else str(exc)
            raise CliError(
                f"stopped at group {index} of {len(groups)} ({keep['title'] or keep['id']}): {reason}. "
                f"{index - 1} groups were merged; run `readeck dedup` again to finish",
                130 if isinstance(exc, KeyboardInterrupt) else exc.code,
            ) from exc
        pretty.dedup_step(index, len(groups), group)
    print(f"  Merged {len(groups)} groups and deleted {plan['delete_count']} bookmarks.", file=sys.stderr)


def cmd_delete(api: Api, base_url: str, args: argparse.Namespace) -> None:
    _, data = api.json("GET", f"/bookmarks/{args.id}")
    bookmark = summarize(data, base_url)
    emit(args, bookmark, pretty.bookmark)
    if not confirm(args, "Delete this bookmark permanently?"):
        print("  Nothing changed.", file=sys.stderr)
        return
    api.request("DELETE", f"/bookmarks/{args.id}")
    print(f"  Deleted {bookmark.get('title') or args.id}.", file=sys.stderr)


def cmd_auth(args: argparse.Namespace) -> None:
    """Entry point for the ``auth`` subcommand (runs before configuration is loaded)."""
    action = args.action or "login"
    if action == "login":
        _auth_login(args)
    elif action == "status":
        _auth_status(args)
    else:
        _auth_logout(args)


def _auth_login(args: argparse.Namespace) -> None:
    stored = read_config_file()
    url = (args.url or "").strip().rstrip("/")
    token = (args.token or "").strip()

    if not url or not token:
        if not sys.stdin.isatty():
            fail("auth needs a terminal to prompt; pass --url and --token for non-interactive setup", 2)
        try:
            if not url:
                default_url = (
                    os.environ.get("READECK_URL", "").strip().rstrip("/") or str(stored.get("url") or "").strip()
                )
                prompt = f"Readeck URL [{default_url}]: " if default_url else "Readeck URL: "
                while True:
                    url = input(prompt).strip() or default_url
                    if url.startswith(("http://", "https://")):
                        url = url.rstrip("/")
                        break
                    print("Please enter a valid http(s) URL.", file=sys.stderr)
            if not token:
                default_token = os.environ.get("READECK_TOKEN", "").strip() or str(stored.get("token") or "").strip()
                prompt = "API token (Enter to keep the stored one): " if default_token else "API token (input hidden): "
                entered = getpass.getpass(prompt).strip()
                token = entered or default_token
                if not token:
                    fail("no token provided", 2)
        except EOFError, KeyboardInterrupt:
            print(file=sys.stderr)
            fail("auth cancelled", 130)
    if not url.startswith(("http://", "https://")):
        fail(f"invalid Readeck URL {url!r}: must start with http:// or https://", 2)

    path = save_settings(url, token)
    verified = False
    instance: Any = None
    error: str | None = None
    if not args.no_verify:
        try:
            _, instance = Api(url, token, insecure=args.insecure, timeout=args.timeout).json("GET", "/info")
            verified = True
        except CliError as exc:
            error = str(exc)
            print(f"readeck: warning: credentials saved, but verification failed: {exc}", file=sys.stderr)
    result = {
        "config": str(path),
        "url": url,
        "token": mask_token(token),
        "verified": verified,
        "instance": instance,
        "error": error,
    }
    emit(args, result, pretty.record)


def _auth_status(args: argparse.Namespace) -> None:
    resolved = resolve_settings(args)
    report: dict[str, Any] = {
        "configured": resolved.configured,
        "config_file": str(DEFAULT_CONFIG_PATH),
        "url": resolved.url or None,
        "url_source": resolved.url_source or None,
        "token": mask_token(resolved.token) or None,
        "token_source": resolved.token_source or None,
        "reachable": False,
        "instance": None,
        "error": None,
    }
    if resolved.configured:
        try:
            _, instance = Api(resolved.url, resolved.token, insecure=args.insecure, timeout=args.timeout).json(
                "GET", "/info"
            )
            report["reachable"] = True
            report["instance"] = instance
        except CliError as exc:
            report["error"] = str(exc)
    emit(args, report, pretty.record)
    if not resolved.configured:
        raise SystemExit(3)


def _auth_logout(args: argparse.Namespace) -> None:
    removed = clear_settings()
    result = {
        "config": str(DEFAULT_CONFIG_PATH),
        "removed": removed,
        "note": "READECK_URL/READECK_TOKEN environment variables and --url/--token flags are not affected",
    }
    emit(args, result, pretty.record)


COMMANDS: dict[str, Callable[[Api, str, argparse.Namespace], None]] = {
    "search": cmd_search,
    "browse": cmd_browse,
    "show": cmd_show,
    "read": cmd_read,
    "highlights": cmd_highlights,
    "labels": cmd_labels,
    "collections": cmd_collections,
    "mirror": cmd_mirror,
    "dedup": cmd_dedup,
    "delete": cmd_delete,
    "info": cmd_info,
}
