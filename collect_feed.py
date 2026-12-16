#!/usr/bin/env python3
"""AkuchiS Ripple – feed collector. Emits JSONL to stdout for @ripple.py."""
import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

TIMEOUT = 15
MAX_BYTES = 512_000
USER_AGENT = "AkuchiS-Ripple/1.0"

HOSTS = {
    "github": "https://api.github.com",
    "reddit": "https://oauth.reddit.com",
    "bluesky": "https://public.api.bsky.app",
}

_IG_VERSION_RE = re.compile(r"^v\d{2,3}\.\d{1,2}$")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect)


def _fail(source, msg):
    print(f"error: {source}: {msg}", file=sys.stderr)
    sys.exit(1)


_more=False

def _get(url, headers=None):
    global _more
    hdrs = {"User-Agent": USER_AGENT}
    if headers:
        hdrs.update(headers)
    req = urllib.request.Request(url, headers=hdrs)
    try:
        with _opener.open(req, timeout=TIMEOUT) as resp:
            if resp.status != 200:
                raise RuntimeError(f"HTTP {resp.status}")
            data = resp.read(MAX_BYTES + 1)
            if len(data) > MAX_BYTES:
                raise RuntimeError("response too large")
            body=json.loads(data)
            if not isinstance(body,dict):raise RuntimeError("Bad response")
            _more=bool((body.get("paging") or {}).get("next") or body.get("cursor") or body.get("incomplete_results") or body.get("total_count",0)>len(body.get("items",[])) or (isinstance(body.get("data"),dict) and body["data"].get("after")))
            return body
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"HTTP {exc.code}") from None
    except urllib.error.URLError:
        raise RuntimeError("network error") from None
    except (json.JSONDecodeError, ValueError):
        raise RuntimeError("invalid response") from None


def _to_utc_date(ts):
    """Parse a timestamp to a UTC date string. Accepts ISO-8601 or epoch."""
    if ts is None:
        return ""
    if isinstance(ts, (int, float)):
        return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d")
    ts = str(ts).strip()
    if not ts:
        return ""
    try:
        dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc).strftime("%Y-%m-%d")
    except ValueError:
        return ""


import re

_LABEL = r"[A-Za-z0-9_-]+"
_HANDLE = _LABEL + r"(?:\." + _LABEL + r")*"

_PATTERNS = {
    "reddit": (
        r"https://www\.reddit\.com/(?:r|user)/" + _LABEL
        + r"/comments/" + _LABEL
        + r"(?:/" + _LABEL + r")?/?"
    ),
    "bluesky": r"https://bsky\.app/profile/" + _HANDLE + r"/post/" + _LABEL,
}


def valid_evidence(platform, url) -> bool:
    if type(platform) is not str or type(url) is not str:
        return False
    pattern = _PATTERNS.get(platform)
    if pattern is None:
        return False
    return re.fullmatch(pattern, url) is not None

def _emit(rec):
    print(json.dumps(rec, ensure_ascii=False))


# ── GitHub ──────────────────────────────────────────────────────────────
def collect_github(query):
    q = urllib.parse.quote(query)
    url = f"{HOSTS['github']}/search/issues?q={q}&sort=updated&per_page=30"
    data = _get(url, {"Accept": "application/vnd.github+json"})
    items = data.get("items")
    if not isinstance(items, list):
        raise RuntimeError("unexpected response structure")
    for item in items:
        if not isinstance(item, dict) or "id" not in item:
            raise RuntimeError("Malformed response item")
        yield {
            "platform": "github",
            "id": str(item["id"]),
            "text": (item.get("title") or "") + " " + (item.get("body") or ""),
            "date": _to_utc_date(item.get("created_at")),
            "url": item.get("html_url", ""),
        }


# ── Reddit (OAuth) ─────────────────────────────────────────────────────
def canonical_reddit_url(permalink):
    # The subreddit and post ID identify the story. Drop the optional
    # presentation slug, including Unicode and percent-encoded titles.
    if not isinstance(permalink, str):
        return ""
    if "?" in permalink or "#" in permalink:
        return ""
    match = re.fullmatch(r"(/(?:r|user)/[A-Za-z0-9_-]+/comments/[A-Za-z0-9_-]+)(?:/[^/]*)?/?", permalink)
    return "https://www.reddit.com" + (match[1] if match else permalink)


def collect_reddit(query):
    token = os.environ.get("REDDIT_TOKEN")
    if not token:
        _fail("reddit", "REDDIT_TOKEN not set")
    q = urllib.parse.quote(query)
    url = f"{HOSTS['reddit']}/search?q={q}&sort=new&limit=25"
    data = _get(url, {"Authorization": f"Bearer {token}"})
    children = data.get("data", {}).get("children")
    if not isinstance(children, list):
        raise RuntimeError("unexpected response structure")
    for child in children:
        d = child.get("data")
        if not isinstance(d, dict) or "id" not in d:
            raise RuntimeError("Malformed response item")
        yield {
            "platform": "reddit",
            "id": str(d["id"]),
            "text": (d.get("title") or "") + " " + (d.get("selftext") or ""),
            "date": _to_utc_date(d.get("created_utc")),
            "url": canonical_reddit_url(d.get("permalink")),
        }


# ── Bluesky ─────────────────────────────────────────────────────────────
def collect_bluesky(query):
    q = urllib.parse.quote(query)
    url = (
        f"{HOSTS['bluesky']}/xrpc/app.bsky.feed.searchPosts"
        f"?q={q}&limit=25&sort=latest"
    )
    data = _get(url)
    posts = data.get("posts")
    if not isinstance(posts, list):
        raise RuntimeError("unexpected response structure")
    for post in posts:
        if not isinstance(post, dict) or "uri" not in post:
            raise RuntimeError("Malformed response item")
        rec = post.get("record") or {}
        handle = (post.get("author") or {}).get("handle", "")
        yield {
            "platform": "bluesky",
            "id": post["uri"],
            "text": rec.get("text", ""),
            "date": _to_utc_date(rec.get("createdAt")),
            "url": f"https://bsky.app/profile/{handle}/post/{post['uri'].rsplit('/', 1)[-1]}",
        }


# ── Instagram (tagged media via Graph API) ─────────────────────────────
def valid_meta(user_id: str, version: str) -> bool:
    if not isinstance(user_id, str) or not isinstance(version, str):
        return False
    if not re.fullmatch(r'[0-9]+', user_id):
        return False
    if not re.fullmatch(r'v[0-9]+\.[0-9]+', version):
        return False
    return True

def collect_instagram(query):
    token = os.environ.get("IG_TOKEN")
    if not token:
        _fail("instagram", "IG_TOKEN not set")
    user_id = os.environ.get("IG_USER_ID")
    version = os.environ.get("IG_GRAPH_VERSION", "")
    if not valid_meta(user_id,version) or not (user_id+version).isascii():
        _fail("instagram", "Check IG_USER_ID and IG_GRAPH_VERSION")
    url = f"https://graph.facebook.com/{version}/{user_id}/tags?fields=id,caption,permalink,timestamp"
    data = _get(url, {"Authorization": f"Bearer {token}"})
    if not isinstance(data, dict):
        raise RuntimeError("unexpected response structure")
    if "error" in data:
        raise RuntimeError(f"API error: {data['error'].get('message', 'unknown')}")
    items = data.get("data")
    if not isinstance(items, list):
        raise RuntimeError("missing data key")
    for item in items:
        if not isinstance(item, dict):
            raise RuntimeError("Malformed response item")
        caption = item.get("caption") or ""
        if not caption.strip():
            print("skipped captionless tagged item",file=sys.stderr)
            continue
        yield {
            "platform": "instagram",
            "id": str(item.get("id", "")),
            "text": caption,
            "date": _to_utc_date(item.get("timestamp")),
            "url": item.get("permalink", ""),
        }


# ── Main ────────────────────────────────────────────────────────────────
COLLECTORS = {
    "bluesky": collect_bluesky,
    "github": collect_github,
    "instagram": collect_instagram,
    "reddit": collect_reddit,
}


def main():
    p = argparse.ArgumentParser(description="AkuchiS Ripple feed collector")
    p.add_argument("--source", required=True, choices=sorted(COLLECTORS))
    p.add_argument("--query", required=True)
    args = p.parse_args()

    collector = COLLECTORS[args.source]
    buf = []
    try:
        for rec in collector(args.query):
            if args.source in ("reddit", "bluesky") and not valid_evidence(args.source, rec.get("url")):
                print("partial-page: invalid evidence URL skipped", file=sys.stderr)
                continue
            for field in ("platform", "id", "text", "date", "url"):
                val = rec.get(field)
                if not isinstance(val, str) or not val.strip():
                    _fail(args.source, "malformed record")
            buf.append(rec)
    except RuntimeError:
        _fail(args.source, "collection failed")
    except Exception:
        _fail(args.source, "unexpected error")

    print(f"{args.source}: one page only, results may be incomplete", file=sys.stderr)
    if args.source=="instagram":print("Tagged media only. Brand matching happens in the report.",file=sys.stderr)
    if _more: print("partial-page", file=sys.stderr)
    if not buf:
        print(f"warning: {args.source}: no results", file=sys.stderr)
    for rec in buf:
        _emit(rec)


if __name__ == "__main__":
    main()
