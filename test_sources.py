import datetime as dt
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import monitor
import collect_feed as feeds


class SourceTests(unittest.TestCase):
    def test_utc(self):
        self.assertEqual(feeds._to_utc_date("2026-12-15T03:00:00+10:00"), "2026-12-14")

    def test_invalid_date(self):
        with self.assertRaises(SystemExit):
            monitor._validate(dict(platform="p", id="1", text="a", url="x", date="2026-02-31"), "sample")

    def test_reddit(self):
        post=dict(id="1", title="example", created_utc=100, permalink="/comments/1")
        with patch.dict("os.environ", REDDIT_TOKEN="fixture"), patch.object(feeds,"_get",return_value={"data":{"children":[{"data":post}]}}):
            self.assertEqual(next(feeds.collect_reddit("example"))["url"],"https://www.reddit.com/comments/1")

    def test_ig(self):
        with patch.dict("os.environ", IG_TOKEN="fixture", IG_USER_ID="100", IG_GRAPH_VERSION="v25.0"), patch.object(feeds,"_get",return_value={"data":[]}) as fetch:
            self.assertEqual(list(feeds.collect_instagram("example")),[])
            self.assertNotIn("fixture",fetch.call_args.args[0])
            self.assertEqual(fetch.call_args.args[1]["Authorization"],"Bearer fixture")

    def test_coverage(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            today=dt.date(2026,3,15)
            sample={"example":{"count":2,"truncated":False}}
            for day in range(14):
                now=today+dt.timedelta(days=day)
                for days in (1,7):
                    path=root/f"ripple_{now-dt.timedelta(days=1)}_{days}d.json"
                    monitor.atomic_write(path,{"meta":{"brands":[{"emerging_hashtags":["#demo"]}]}})
                state=monitor.annotate(root,root,now,sample)
                monitor.atomic_write(root/"coverage.json",state)
                meta=json.loads(path.read_text())["meta"]
                self.assertEqual(meta["history_ready"],day==13)
                self.assertEqual(bool(meta["brands"][0]["emerging_hashtags"]),day==13)
                self.assertFalse(meta["coverage_complete"])
