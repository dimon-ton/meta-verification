#!/usr/bin/env python3
"""Read-only Meta Graph API checker for the sport_graphic Facebook Page.

Standard library only. Never prints, logs, or saves access tokens.
No posting or mutation endpoints exist in this script.
"""

from __future__ import annotations

import argparse
import datetime as dt
import getpass
import html
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

DEFAULT_GRAPH_VERSION = "v26.0"
GRAPH_BASE = "https://graph.facebook.com"
REPO_ROOT = Path(__file__).resolve().parent.parent
REPORTS_DIR = REPO_ROOT / "reports"

DESKTOP_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)


def redact(text: str, token: str) -> str:
    """Remove any occurrence of the raw or URL-encoded token from text."""
    if not text or not token:
        return text
    cleaned = text.replace(token, "[REDACTED]")
    encoded = urllib.parse.quote(token, safe="")
    if encoded != token:
        cleaned = cleaned.replace(encoded, "[REDACTED]")
    return cleaned


def redact_obj(obj: Any, token: str) -> Any:
    """Recursively redact the token from strings inside JSON-like structures."""
    if isinstance(obj, str):
        return redact(obj, token)
    if isinstance(obj, list):
        return [redact_obj(item, token) for item in obj]
    if isinstance(obj, dict):
        return {k: redact_obj(v, token) for k, v in obj.items()}
    return obj


def read_token() -> str:
    """Read the Page Access Token from env or a hidden terminal prompt."""
    env_token = os.environ.get("FB_PAGE_ACCESS_TOKEN", "").strip()
    if env_token:
        print("Using token from environment variable FB_PAGE_ACCESS_TOKEN (value hidden).")
        return env_token
    if not sys.stdin.isatty():
        print(
            "Error: No TTY available for hidden prompt. "
            "Run this script interactively or set FB_PAGE_ACCESS_TOKEN.",
            file=sys.stderr,
        )
        sys.exit(2)
    token = getpass.getpass("Paste Facebook Page Access Token (input hidden): ").strip()
    if not token:
        print("Error: Empty token provided.", file=sys.stderr)
        sys.exit(2)
    return token


def graph_get(
    version: str,
    path: str,
    token: str,
    params: dict[str, str] | None = None,
    *,
    include_input_token: bool = False,
) -> tuple[int, dict[str, Any]]:
    """Perform a read-only HTTPS GET against the Graph API using Bearer auth."""
    query = dict(params or {})
    if include_input_token:
        # The single documented exception where the token is sent as a query parameter
        # over HTTPS for /debug_token. The URL is never printed or logged.
        query["input_token"] = token
    qs = urllib.parse.urlencode(query)
    clean_path = path.lstrip("/")
    url = f"{GRAPH_BASE}/{urllib.parse.quote(version, safe='')}/{clean_path}"
    if qs:
        url = f"{url}?{qs}"

    req = urllib.request.Request(
        url,
        method="GET",
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return resp.status, redact_obj(json.loads(raw), token)
    except urllib.error.HTTPError as err:
        raw = err.read().decode("utf-8", errors="replace")
        try:
            body = redact_obj(json.loads(raw), token)
        except json.JSONDecodeError:
            body = {"error": {"message": redact(raw[:500], token)}}
        return err.code, body
    except urllib.error.URLError as err:
        return 0, {"error": {"message": redact(str(err.reason), token)}}


def format_epoch(value: Any) -> str:
    if value in (None, "", 0, "0"):
        return "never / 0" if value in (0, "0") else "n/a"
    try:
        ts = int(value)
        return dt.datetime.fromtimestamp(ts, tz=dt.timezone.utc).isoformat()
    except (TypeError, ValueError):
        return str(value)


def truncate_one_line(text: Any, limit: int = 80) -> str:
    if not text:
        return ""
    flat = re.sub(r"\s+", " ", str(text)).strip()
    if len(flat) <= limit:
        return flat
    return flat[: limit - 3] + "..."


def print_posts_table(posts: list[dict[str, Any]]) -> None:
    if not posts:
        print("No posts returned.")
        return
    print()
    print(f"{'CREATED_TIME':<25} | {'PUB':<5} | {'POST_ID':<32} | MESSAGE (max 80 chars)")
    print("-" * 120)
    for post in posts:
        created = str(post.get("created_time", ""))[:24]
        is_pub = str(post.get("is_published", "n/a"))
        post_id = str(post.get("id", ""))
        msg = truncate_one_line(post.get("message", ""), 80)
        print(f"{created:<25} | {is_pub:<5} | {post_id:<32} | {msg}")
        permalink = post.get("permalink_url")
        if permalink:
            print(f"  permalink: {permalink}")
        app = post.get("application")
        if isinstance(app, dict) and app.get("name"):
            print(f"  application: {app.get('name')} (id={app.get('id', 'n/a')})")


def cmd_check(args: argparse.Namespace) -> int:
    version = args.version
    token = read_token()
    timestamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    report: dict[str, Any] = {
        "checked_at_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
        "graph_api_version": version,
        "me": None,
        "debug_token": None,
        "posts_fields_used": None,
        "posts": None,
        "errors": [],
    }

    # 1. GET /me?fields=id,name,category,link
    print(f"\n[1/3] Checking /me (Graph API {version})...")
    me_status, me_body = graph_get(
        version,
        "me",
        token,
        params={"fields": "id,name,category,link"},
    )
    report["me"] = {"http_status": me_status, "body": me_body}
    if me_status != 200 or "error" in me_body:
        err = me_body.get("error", {})
        print(f"  ERROR (HTTP {me_status}): {err.get('message', 'Unknown error')}")
        report["errors"].append({"step": "me", "http_status": me_status, "error": err})
        save_report(report, timestamp, token)
        return 1

    page_id = str(me_body.get("id", ""))
    print(f"  Page ID  : {page_id}")
    print(f"  Name     : {me_body.get('name', 'n/a')}")
    print(f"  Category : {me_body.get('category', 'n/a')}")
    print(f"  Link     : {me_body.get('link', 'n/a')}")
    if not me_body.get("category"):
        print("  WARNING  : No 'category' field returned — token may belong to a User, not a Page.")

    # 2. GET /debug_token?input_token=<token> (non-fatal)
    print("\n[2/3] Checking /debug_token...")
    dbg_status, dbg_body = graph_get(
        version,
        "debug_token",
        token,
        include_input_token=True,
    )
    report["debug_token"] = {"http_status": dbg_status, "body": dbg_body}
    if dbg_status == 200 and isinstance(dbg_body.get("data"), dict):
        data = dbg_body["data"]
        print(f"  is_valid              : {data.get('is_valid')}")
        print(f"  type                  : {data.get('type')}")
        print(f"  app_id                : {data.get('app_id')}")
        print(f"  application           : {data.get('application')}")
        print(f"  expires_at            : {format_epoch(data.get('expires_at'))}")
        print(f"  data_access_expires_at: {format_epoch(data.get('data_access_expires_at'))}")
        print(f"  scopes                : {data.get('scopes')}")
        print(f"  granular_scopes       : {json.dumps(data.get('granular_scopes'), ensure_ascii=False)}")
    else:
        err = dbg_body.get("error", {})
        print(
            f"  NOTE (non-fatal, HTTP {dbg_status}): debug_token unavailable — "
            f"{err.get('message', 'Unknown error')}"
        )
        report["errors"].append({"step": "debug_token", "http_status": dbg_status, "error": err})

    # 3. GET /{page_id}/posts
    print(f"\n[3/3] Fetching latest {args.limit} posts for Page {page_id}...")
    primary_fields = "id,message,is_published,permalink_url,created_time,application"
    fallback_fields = "id,message,is_published,permalink_url,created_time"
    posts_status, posts_body = graph_get(
        version,
        f"{page_id}/posts",
        token,
        params={"fields": primary_fields, "limit": str(args.limit)},
    )
    fields_used = primary_fields
    if posts_status != 200 or "error" in posts_body:
        err_msg = str(posts_body.get("error", {}).get("message", ""))
        print(f"  Retrying without 'application' field ({err_msg or f'HTTP {posts_status}'})...")
        fields_used = fallback_fields
        posts_status, posts_body = graph_get(
            version,
            f"{page_id}/posts",
            token,
            params={"fields": fallback_fields, "limit": str(args.limit)},
        )

    report["posts_fields_used"] = fields_used
    report["posts"] = {"http_status": posts_status, "body": posts_body}

    if posts_status == 200 and isinstance(posts_body.get("data"), list):
        print(f"  Fields used: {fields_used}")
        print_posts_table(posts_body["data"])
    else:
        err = posts_body.get("error", {})
        print(f"  ERROR (HTTP {posts_status}): {err.get('message', 'Unknown error')}")
        report["errors"].append({"step": "posts", "http_status": posts_status, "error": err})

    save_report(report, timestamp, token)
    return 0 if (posts_status == 200 and "error" not in posts_body) else 1


def save_report(report: dict[str, Any], timestamp: str, token: str) -> None:
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    out_path = REPORTS_DIR / f"graph_check_{timestamp}.json"
    safe = redact_obj(report, token)
    text = redact(json.dumps(safe, ensure_ascii=False, indent=2), token)
    out_path.write_text(text + "\n", encoding="utf-8")
    print(f"\nSaved sanitized report (no token) to: {out_path}")


def extract_meta_content(page_html: str, prop: str) -> str | None:
    patterns = [
        rf'<meta[^>]+property=["\']{re.escape(prop)}["\'][^>]+content=["\']([^"\']*)["\']',
        rf'<meta[^>]+content=["\']([^"\']*)["\'][^>]+property=["\']{re.escape(prop)}["\']',
    ]
    for pat in patterns:
        match = re.search(pat, page_html, flags=re.IGNORECASE | re.DOTALL)
        if match:
            return html.unescape(match.group(1)).strip()
    return None


def cmd_public_check(args: argparse.Namespace) -> int:
    url = args.permalink_url.strip()
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ("http", "https"):
        print("Error: permalink_url must start with http:// or https://", file=sys.stderr)
        return 2

    req = urllib.request.Request(
        url,
        method="GET",
        headers={
            "User-Agent": DESKTOP_USER_AGENT,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "th,en;q=0.9",
        },
    )

    print(f"Unauthenticated check (HEURISTIC ONLY): {url}")
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            status = resp.status
            final_url = resp.geturl()
            body = resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as err:
        status = err.code
        final_url = err.geturl() or url
        body = err.read().decode("utf-8", errors="replace")
    except urllib.error.URLError as err:
        print(f"  Network error: {err.reason}")
        return 1

    final_lower = final_url.lower()
    redirected_login = any(
        marker in final_lower for marker in ("/login", "login.php", "/checkpoint", "/recover")
    )
    og_title = extract_meta_content(body, "og:title")
    og_description = extract_meta_content(body, "og:description")

    print(f"  HTTP status            : {status}")
    print(f"  Final URL              : {final_url}")
    print(f"  Redirected to login    : {redirected_login}")
    print(f"  og:title present       : {bool(og_title)}" + (f" ({truncate_one_line(og_title, 80)})" if og_title else ""))
    print(
        f"  og:description present : {bool(og_description)}"
        + (f" ({truncate_one_line(og_description, 80)})" if og_description else "")
    )

    if redirected_login or status >= 400:
        verdict = "HEURISTIC: likely blocked/login-walled or inaccessible without login."
    elif og_title or og_description:
        verdict = "HEURISTIC: metadata visible without authentication (appears publicly reachable)."
    else:
        verdict = "HEURISTIC: HTTP 200 without Open Graph metadata (inconclusive — Facebook may hide content)."

    print(f"  Result                 : {verdict}")
    print(
        "  IMPORTANT              : This check is a heuristic only. "
        "Confirm real public visibility in an Incognito window using a non-admin, non-tester account."
    )
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Read-only Meta Graph API validator and unauthenticated post visibility "
            "heuristic checker for sport_graphic. Has no posting capability."
        )
    )
    parser.add_argument(
        "--version",
        default=DEFAULT_GRAPH_VERSION,
        help=f"Graph API version (default: {DEFAULT_GRAPH_VERSION})",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_check = sub.add_parser(
        "check",
        help="Read-only check of /me, /debug_token, and /{page_id}/posts",
    )
    p_check.add_argument(
        "--limit",
        type=int,
        default=25,
        help="Number of posts to fetch (default: 25)",
    )
    p_check.set_defaults(func=cmd_check)

    p_pub = sub.add_parser(
        "public-check",
        help="Unauthenticated heuristic check of a Facebook post permalink URL",
    )
    p_pub.add_argument("permalink_url", help="Facebook post permalink URL to inspect")
    p_pub.set_defaults(func=cmd_public_check)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
