import argparse, json, os, re, sys, tempfile
from collections import defaultdict
from datetime import date, timedelta
from pathlib import Path

def parse_args():
    p = argparse.ArgumentParser(description="AkuchiS Ripple brand monitor")
    p.add_argument("--input", required=True, help="JSONL input file")
    p.add_argument("--brand", action="append", required=True, help="Brand phrase (repeatable)")
    p.add_argument("--days", type=int, choices=[1, 7], default=1)
    p.add_argument("--as-of", required=True, help="ISO date inclusive (YYYY-MM-DD)")
    p.add_argument("--output", required=True, help="Output directory")
    p.add_argument("--require-platform", action="append", default=[],
                   help="Require platform presence (repeatable)")
    p.add_argument("--allow-empty",action="store_true",help="Accept a confirmed successful empty feed")
    return p.parse_args()

def _valid_str(v):
    return isinstance(v, str) and v.strip() != ""

from urllib.parse import urlparse
def valid_url(value: str) -> bool:
    if not isinstance(value, str) or not value:
        return False
    if any(c in value for c in ('\\', ' ', '\t', '\n', '\r')):
        return False
    if any(ord(c) < 0x20 or ord(c) == 0x7F for c in value):
        return False
    try:
        parsed = urlparse(value)
    except Exception:
        return False
    if parsed.scheme not in ('http', 'https'):
        return False
    if parsed.username or parsed.password:
        return False
    if not parsed.hostname:
        return False
    try:
        if parsed.port is not None and not (0 < parsed.port <= 65535):
            return False
    except ValueError:
        return False
    return True

def load_posts(path):
    seen, posts, errors = set(), [], []
    with open(path, "rb") as f:
        for lineno, line in enumerate(f, 1):
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line.decode("utf-8"))
            except (json.JSONDecodeError,UnicodeDecodeError) as e:
                errors.append({"line": lineno, "error": f"JSON parse: {e}"})
                continue
            if not isinstance(rec, dict):
                errors.append({"line": lineno, "error": "Not a JSON object"})
                continue
            required = {"platform", "id", "text", "date", "url"}
            missing = required - rec.keys()
            if missing:
                errors.append({"line": lineno, "error": f"Missing fields: {sorted(missing)}"})
                continue
            bad = [k for k in required if not _valid_str(rec[k])]
            if not valid_url(rec["url"]):bad.append("url")
            if bad:
                errors.append({"line": lineno, "error": f"Blank/non-string fields: {bad}"})
                continue
            try:
                date.fromisoformat(rec["date"])
            except (ValueError, TypeError):
                errors.append({"line": lineno, "error": f"Invalid date: {rec['date']}"})
                continue
            key = (rec["platform"], rec["id"])
            if key in seen:
                continue
            seen.add(key)
            posts.append(rec)
    return posts, errors

def build_window(as_of, days):
    end = date.fromisoformat(as_of)
    start = end - timedelta(days=days - 1)
    return start, end

def match_brand(text, brand):
    """Match brand phrase in text using Unicode word boundaries."""
    pattern = r"(?<!\w)" + re.escape(brand.casefold()) + r"(?!\w)"
    return re.search(pattern, text.casefold()) is not None

def extract_hashtags(text):
    return set(m.group(0).casefold() for m in re.finditer(r"(?<![\w/&])#(?!\d+\b)\w+", text))

def _count_by_platform(posts):
    counts = defaultdict(int)
    for p in posts:
        counts[p["platform"]] += 1
    return counts

def generate_report(args):
    posts, errors = load_posts(args.input)
    cur_start, cur_end = build_window(args.as_of, args.days)
    prev_end = cur_start - timedelta(days=1)
    prev_start = prev_end - timedelta(days=args.days - 1)

    cur_posts = [p for p in posts if cur_start <= date.fromisoformat(p["date"]) <= cur_end]
    prev_posts = [p for p in posts if prev_start <= date.fromisoformat(p["date"]) <= prev_end]

    brands = [b.casefold() for b in args.brand]
    report = {"meta": {"as_of": args.as_of, "days": args.days,
                       "current_window": [str(cur_start), str(cur_end)],
                       "previous_window": [str(prev_start), str(prev_end)],
                       "total_input_posts": len(posts),
                       "malformed_records": errors,
                       "disclaimer": "Coverage limited to provided input. No network calls."}}

    for brand in brands:
        matched_cur = [p for p in cur_posts if match_brand(p["text"], brand)]
        matched_prev = [p for p in prev_posts if match_brand(p["text"], brand)]

        platform_counts = defaultdict(int)
        platform_urls = defaultdict(list)
        for p in matched_cur:
            platform_counts[p["platform"]] += 1
            platform_urls[p["platform"]].append(p["url"])

        cur_tags = defaultdict(int)
        prev_tags = defaultdict(int)
        for p in matched_cur:
            for t in extract_hashtags(p["text"]):
                cur_tags[t] += 1
        for p in matched_prev:
            for t in extract_hashtags(p["text"]):
                prev_tags[t] += 1

        baseline_available = len(matched_prev) > 0
        emerging = []
        if baseline_available:
            for tag, count in cur_tags.items():
                prev_count = prev_tags.get(tag, 0)
                if count >= 2 and count > prev_count:
                    emerging.append({"hashtag": tag, "current_count": count,
                                     "previous_count": prev_count})

        brand_report = {
            "brand": brand,
            "current_period": {"total_posts": len(matched_cur),
                               "by_platform": dict(platform_counts),
                               "evidence_urls": dict(platform_urls)},
            "previous_period": {"total_posts": len(matched_prev),
                                "by_platform": dict(_count_by_platform(matched_prev))},
            "hashtag_comparison": {"current": dict(cur_tags),
                                   "previous": dict(prev_tags)},
            "emerging_hashtags": emerging,
            "baseline_available": baseline_available,
        }
        if not baseline_available:
            brand_report["caution"] = ("No previous-period data; emerging detection suppressed.")
        report["meta"].setdefault("brands", []).append(brand_report)

    report["meta"]["segment_totals"] = {
        "current_window_posts": len(cur_posts),
        "previous_window_posts": len(prev_posts),
        "unique_platforms_current": sorted(set(p["platform"] for p in cur_posts)),
    }
    return report

def atomic_write(path, data):
    fd, tmp = tempfile.mkstemp(dir=str(Path(path).parent), suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
            f.write("\n")
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise

def main():
    args = parse_args()

    # --- Input validation (pre-report) ---
    for b in args.brand:
        if not b.strip():
            print("Error: blank brand rejected", file=sys.stderr)
            sys.exit(1)

    if not Path(args.input).is_file():
        print(f"Error: input file not found: {args.input}", file=sys.stderr)
        sys.exit(1)

    try:
        date.fromisoformat(args.as_of)
    except (ValueError, TypeError):
        print(f"Error: invalid date format: {args.as_of}", file=sys.stderr)
        sys.exit(1)

    # --- Generate report (always produces a file, even on malformed data) ---
    report = generate_report(args)

    # --- Determine status BEFORE writing ---
    malformed = report["meta"]["malformed_records"]
    available_platforms = set(report["meta"]["segment_totals"]["unique_platforms_current"])
    missing_platforms = [p for p in args.require_platform if p not in available_platforms]

    status = "sample"
    if malformed or missing_platforms or (not args.allow_empty and not report["meta"]["total_input_posts"]):
        status = "incomplete"

    # --- Enrich metadata ---
    report["meta"]["status"] = status
    report["meta"]["collection_limitation_warning"] = (
        "One-page collection limitation: this report covers only the supplied "
        "input file. No network calls were made. Coverage is inherently "
        "truncated; unknown platforms, posts, and sources outside the input "
        "are not represented. State truncated unknown."
    )
    report["meta"]["state_truncated_unknown"] = True

    if missing_platforms:
        report["meta"]["missing_required_platforms"] = missing_platforms

    # --- Write report atomically (always, regardless of status) ---
    out_dir = Path(args.output)
    out_dir.mkdir(parents=True, exist_ok=True)
    filename = f"ripple_{args.as_of}_{args.days}d.json"
    atomic_write(out_dir / filename, report)
    print(f"Report written: {out_dir / filename}")

    # --- Post-write exit logic ---
    if not args.allow_empty and report["meta"]["total_input_posts"] == 0:
        print("Error: empty input after validation", file=sys.stderr)
        sys.exit(1)

    if missing_platforms:
        print(
            f"Error: required platforms missing: {missing_platforms}",
            file=sys.stderr,
        )
        sys.exit(1)

    if malformed:
        print(
            f"Warning: {len(malformed)} malformed record(s) encountered",
            file=sys.stderr,
        )
        sys.exit(1)

if __name__ == "__main__":
    main()
