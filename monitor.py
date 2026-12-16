#!/usr/bin/env python3
"""AkuchiS Ripple – daily collect, deduplicate, score, report."""
import argparse, fcntl, json, os, re, subprocess, sys, tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import importlib.util

_spec = importlib.util.spec_from_file_location("recovery", Path(__file__).resolve().with_name("recovery.py"))
_recovery = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_recovery)
recover = _recovery.recover


def durable_publish(stage, state, today):
    # Every run uses a separate temporary child of the locked state directory.
    if stage.resolve().parent != state.resolve() or stage.resolve().name in ("reports", ".pending"):
        raise ValueError("Use a separate staging directory")
    _recovery.durable_publish(stage, state, today)

RETENTION = 21
HERE = Path(__file__).resolve().parent
COLLECT = str(HERE / "collect_feed.py")
REPORT = str(HERE / "ripple.py")
PY = [sys.executable, "-I"]
TIMEOUT = 120
REQUIRED = ("platform", "id", "text", "date", "url")
ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

os.umask(0o077)


from datetime import date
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
    if "@" in parsed.netloc:
        return False
    if not parsed.hostname:
        return False
    try:
        if parsed.port is not None and not (0 < parsed.port <= 65535):
            return False
    except ValueError:
        return False
    return True

def restrict_days(coverage: dict, today: str) -> dict:
    if not isinstance(coverage, dict) or not isinstance(today, str):
        return {}
    try:
        ref = date.fromisoformat(today)
    except ValueError:
        return {}
    cutoff = ref - timedelta(days=20)
    result = {}
    for key, val in coverage.items():
        if not isinstance(key, str):
            continue
        try:
            d = date.fromisoformat(key)
        except ValueError:
            continue
        if cutoff <= d <= ref:
            result[key] = val
    return result

def _validate(rec, label):
    if not isinstance(rec, dict):
        sys.exit(f"{label}: not an object")
    for k in REQUIRED:
        v = rec.get(k)
        if not isinstance(v, str) or not v.strip():
            sys.exit(f"{label}: key '{k}' missing or blank")
    if not valid_url(rec["url"]):sys.exit("Invalid evidence URL")
    if not ISO_DATE.fullmatch(rec["date"]):
        sys.exit(f"{label}: date not ISO format: {rec['date']}")
    try:
        datetime.strptime(rec["date"], "%Y-%m-%d")
    except ValueError:
        sys.exit(f"{label}: invalid calendar date: {rec['date']}")


def _load_history(path, cutoff):
    records = []
    if not path.exists():
        return records
    with open(path, encoding="utf-8") as f:
        for i, line in enumerate(f, 1):
            if not line.strip():
                continue
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                sys.exit(f"malformed history at line {i}")
            _validate(rec, f"history line {i}")
            if rec["date"] >= cutoff:
                records.append(rec)
    return records


def _atomic_write(path, records):
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            for rec in records:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, str(path))
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def collect_sources(sources, brand):
    records, manifest = [], {}
    for src in sources:
        try:
            r = subprocess.run(
                PY + [COLLECT, "--source", src, "--query="+brand],
                capture_output=True, text=True, timeout=TIMEOUT,
            )
        except subprocess.TimeoutExpired:
            print(f"source '{src}': timed out", file=sys.stderr)
            sys.exit(1)
        except OSError as e:
            print(f"source '{src}': {e.__class__.__name__}", file=sys.stderr)
            sys.exit(1)
        if r.returncode != 0:
            print(f"source '{src}': exit {r.returncode}", file=sys.stderr)
            sys.exit(1)
        recs = []
        for line in r.stdout.splitlines():
            if not line.strip():
                continue
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                print(f"source '{src}': invalid JSON", file=sys.stderr)
                sys.exit(1)
            _validate(rec, src)
            recs.append(rec)
        records.extend(recs)
        manifest[src] = {"status": "ok", "count": len(recs), "empty": not recs,
                         "limited_to_one_page": True, "oldest_date": min((x["date"] for x in recs),default=None), "truncated": "partial-page" in r.stderr or len(recs)>=(30 if src=="github" else 25), "captionless": r.stderr.count("skipped captionless")}
    return records, manifest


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

def annotate(state_dir, reports_dir, today, manifest):
    """Annotate staged ripple reports with coverage history and sample status."""
    import json, os
    from datetime import date, timedelta

    coverage_path = os.path.join(state_dir, "coverage.json")
    try:
        with open(coverage_path) as f:
            coverage = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        coverage = {}

    today=today.isoformat()
    coverage[today] = manifest
    coverage=restrict_days(coverage,today)

    for days in (1, 7):
        path = os.path.join(reports_dir, f"ripple_{date.fromisoformat(today)-timedelta(days=1)}_{days}d.json")
        if not os.path.exists(path):
            raise RuntimeError("Missing report")
        with open(path) as f:
            report = json.load(f)

        meta = report.get("meta", {})
        brands = meta.get("brands", [])

        # Suppress emerging hashtags unless full coverage window is met
        # A run on day X reports the last completed UTC day X-1.
        window_start = date.fromisoformat(today) - timedelta(days=2 * days - 1)
        window_dates = [
            (window_start + timedelta(days=i)).isoformat()
            for i in range((date.fromisoformat(today) - window_start).days + 1)
        ]
        baseline_available = True
        for d in window_dates:
            entry = coverage.get(d)
            if entry is None:
                baseline_available = False
                break
            # A confirmed zero is a completed sample. Missing or truncated runs are not.
            if any(row.get("truncated",True) for row in entry.values()):
                baseline_available = False
                break
            # Require identical source set across window
            if set(entry) != set(manifest):
                baseline_available = False
                break

        if not baseline_available:
            for brand in brands:
                brand["emerging_hashtags"] = []
                brand["baseline_available"] = False

        meta["sample_day_utc"] = today
        meta["collection_manifest"] = manifest
        meta["status"] = "sample"
        meta["history_ready"] = baseline_available
        meta["coverage_complete"] = False  # public feeds are always partial

        report["meta"] = meta
        atomic_write(Path(path), report)

    return coverage


def main():
    p = argparse.ArgumentParser(description="AkuchiS Ripple daily")
    p.add_argument("--brand", required=True)
    p.add_argument("--source", action="append", required=True)
    p.add_argument("--state", required=True)
    args = p.parse_args()

    args.brand=args.brand.strip()
    if not args.brand:
        sys.exit("brand must not be blank")

    state_dir = Path(args.state).resolve()
    state_dir.mkdir(parents=True, exist_ok=True)
    brand_file = state_dir / "brand"

    lock_fd = open(state_dir / ".lock", "w")
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print("another instance running", file=sys.stderr)
        sys.exit(1)

    try:
        if brand_file.exists():
            prev = brand_file.read_text(encoding="utf-8").strip()
            if prev != args.brand:
                sys.exit(f"state dir bound to brand '{prev}', not '{args.brand}'")
        else:
            brand_file.write_text(args.brand, encoding="utf-8")

        _recovery.cleanup(state_dir)
        recover(state_dir)
        today = datetime.now(timezone.utc).date()
        cutoff = (today - timedelta(days=RETENTION)).isoformat()

        new_records,manifest=collect_sources(list(dict.fromkeys(args.source)),args.brand)
        existing = _load_history(state_dir / "history.jsonl", cutoff)

        merged = {}
        for rec in existing + new_records:
            if rec["date"] < cutoff:continue
            key = (rec["platform"], rec["id"])
            prev = merged.get(key)
            if prev is None or rec["date"] >= prev["date"]:
                merged[key] = rec



        reports_dir = state_dir / "reports"
        reports_dir.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix=".journal_",dir=state_dir) as stage:
            _atomic_write(Path(stage)/"history.jsonl", list(merged.values()))
            for days in (1, 7):
                subprocess.run(
                    PY + [REPORT, "--allow-empty", "--input", str(Path(stage) / "history.jsonl"),
                          "--brand="+args.brand, "--as-of", (today - timedelta(days=1)).isoformat(), "--days", str(days),
                          "--output", stage],
                    check=True, env={},
                )

            coverage=annotate(state_dir,Path(stage),today,manifest)
            atomic_write(Path(stage)/"coverage.json",coverage)
            durable_publish(Path(stage), state_dir, today)
        _recovery.confirm_sample_day(today)
        print(f"Sample {today} UTC: {len(merged)} records, {len(new_records)} new")
    finally:
        lock_fd.close()


if __name__ == "__main__":
    main()
