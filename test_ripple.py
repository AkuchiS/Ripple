import unittest
#!/usrusr/bin/env python3
"""Tests for ripple.py – offline, subprocess-driven, temp-dir based."""
import json, os, subprocess, sys, tempfile, textwrap
from pathlib import Path

SCRIPT = Path(__file__).parent / "ripple.py"

def run(args, input_lines):
    with tempfile.TemporaryDirectory() as tmp:
        inp = Path(tmp) / "in.jsonl"
        out = Path(tmp) / "out"
        inp.write_text("\n".join(input_lines), encoding="utf-8")
        r = subprocess.run(
            [sys.executable, str(SCRIPT),
             "--input", str(inp), "--output", str(out),
             *args],
            capture_output=True, text=True, timeout=30)
        report_file = out / f"ripple_{args[args.index('--as-of')+1]}_{args[args.index('--days')+1]}d.json"
        data = json.loads(report_file.read_text()) if report_file.exists() else None
        return r, data

def post(platform, pid, text, d, url="http://x"):
    return json.dumps({"platform": platform, "id": pid, "text": text,
                       "date": d, "url": url})

class TestRipple(unittest.TestCase):

    def test_duplicate_suppression(self):
        lines = [post("tw", "1", "AkuchiS is great", "2025-01-10"),
                 post("tw", "1", "AkuchiS is great", "2025-01-10")]
        r, data = run(["--brand", "AkuchiS", "--as-of", "2025-01-10",
                        "--days", "1"], lines)
        self.assertEqual(r.returncode, 0)
        brand = data["meta"]["brands"][0]
        self.assertEqual(brand["current_period"]["total_posts"], 1)

    def test_counts_by_platform(self):
        lines = [post("tw", "1", "AkuchiS rocks", "2025-01-10"),
                 post("ig", "2", "AkuchiS rocks", "2025-01-10"),
                 post("tw", "3", "AkuchiS rocks", "2025-01-10")]
        r, data = run(["--brand", "AkuchiS", "--as-of", "2025-01-10",
                        "--days", "1"], lines)
        bp = data["meta"]["brands"][0]["current_period"]["by_platform"]
        self.assertEqual(bp["tw"], 2)
        self.assertEqual(bp["ig"], 1)

    def test_rolling_daily_window(self):
        lines = [post("tw", "1", "AkuchiS", "2025-01-10"),
                 post("tw", "2", "AkuchiS", "2025-01-09")]
        r, data = run(["--brand", "AkuchiS", "--as-of", "2025-01-10",
                        "--days", "1"], lines)
        self.assertEqual(data["meta"]["brands"][0]["current_period"]["total_posts"], 1)
        self.assertEqual(data["meta"]["brands"][0]["previous_period"]["total_posts"], 1)

    def test_rolling_weekly_window(self):
        lines = [post("tw", str(i), "AkuchiS", f"2025-01-{d:02d}")
                 for i, d in enumerate(range(4, 11), 1)]
        r, data = run(["--brand", "AkuchiS", "--as-of", "2025-01-10",
                        "--days", "7"], lines)
        self.assertEqual(data["meta"]["brands"][0]["current_period"]["total_posts"], 7)

    def test_malformed_input(self):
        lines = ["not json",
                 json.dumps({"platform": "tw", "id": "1"}),
                 post("tw", "2", "AkuchiS", "2025-01-10")]
        r, data = run(["--brand", "AkuchiS", "--as-of", "2025-01-10",
                        "--days", "1"], lines)
        self.assertEqual(len(data["meta"]["malformed_records"]), 2)
        self.assertEqual(data["meta"]["total_input_posts"], 1)

    def test_hashtag_trends(self):
        lines = [post("tw", str(i), f"AkuchiS #greenwave", "2025-01-10")
                 for i in range(3)]
        lines += [post("tw", "10", "AkuchiS #greenwave", "2025-01-09")]
        r, data = run(["--brand", "AkuchiS", "--as-of", "2025-01-10",
                        "--days", "1"], lines)
        emerging = data["meta"]["brands"][0]["emerging_hashtags"]
        self.assertTrue(any(e["hashtag"] == "#greenwave" for e in emerging))

    def test_literal_brand_no_partial(self):
        lines = [post("tw", "1", "AkuchiSoft is not us", "2025-01-10"),
                 post("tw", "2", "AkuchiS is us", "2025-01-10")]
        r, data = run(["--brand", "AkuchiS", "--as-of", "2025-01-10",
                        "--days", "1"], lines)
        self.assertEqual(data["meta"]["brands"][0]["current_period"]["total_posts"], 1)

if __name__ == "__main__":
    unittest.main()
