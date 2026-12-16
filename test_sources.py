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

class RecoveryTests(unittest.TestCase):
    def test_links(self):
        self.assertTrue(feeds.valid_evidence("reddit","https://www.reddit.com/r/test/comments/id/title/"))
        self.assertTrue(feeds.valid_evidence("bluesky","https://bsky.app/profile/user.test/post/a"))
        for value in (None, 3, "https://www.reddit.com@evil.test/r/a/comments/id","https://www.reddit.com/r/a/comments/١","https://bsky.app/profile/../post/a","https://bsky.app/profile/user/post/id?x=1"):
            for source in ("reddit","bluesky"):
                self.assertFalse(feeds.valid_evidence(source,value))

    def test_recovery(self):
        import os
        for step in range(1,5):
            with tempfile.TemporaryDirectory() as tmp:
                root=Path(tmp)
                stage=root/"stage"
                stage.mkdir()
                (root/"reports").mkdir()
                names=["history.jsonl","coverage.json","ripple_1d.json","ripple_7d.json"]
                targets=[root/name if i<2 else root/"reports"/name for i,name in enumerate(names)]
                for i,name in enumerate(names):
                    (stage/name).write_text("new")
                    targets[i].write_text("old")
                replaced=[]
                replace=os.replace
                def simulate(src,dst):
                    replace(src,dst)
                    if Path(dst) in targets:
                        replaced.append(Path(dst))
                        if len(replaced)==step:
                            raise SystemExit("interrupted")
                with patch.object(os,"replace",simulate), self.assertRaises(SystemExit):
                    monitor.durable_publish(stage,root,dt.datetime.now(dt.timezone.utc).date())
                self.assertTrue((root/".pending").is_dir())
                if step==4:
                    self.assertEqual(replaced[-1],root/"coverage.json")
                monitor.recover(root)
                monitor.recover(root)
                self.assertFalse((root/".pending").exists())
                self.assertEqual([x.read_text() for x in targets],["new"]*4)

    def test_stage_cannot_be_live_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            for stage in (root, root/"reports", root/".pending"):
                with self.assertRaisesRegex(ValueError,"separate staging"):
                    monitor.durable_publish(stage,root,dt.datetime.now(dt.timezone.utc).date())

    def test_abandoned_journal(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            removed=[".journal_z1b2_456",".done_"+"0"*32]
            kept=[".pending",".done_foo","reports",".journal_keep"]
            for name in removed+kept:
                (root/name).mkdir()
            (root/".journal_12345678").symlink_to(root/"reports")
            monitor._recovery.cleanup(root)
            for name in removed:
                self.assertFalse((root/name).exists())
            for name in kept+[".journal_12345678"]:
                self.assertTrue((root/name).exists())

    def test_stale_day_stops(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            stage=root/"stage"
            stage.mkdir()
            (root/"reports").mkdir()
            for name in ["history.jsonl","coverage.json","ripple_1d.json","ripple_7d.json"]:
                (stage/name).write_text("new")
            with self.assertRaises(ValueError):
                monitor.durable_publish(stage,root,dt.date(2001,1,1))
            self.assertFalse((root/".pending").exists())

    def test_midnight_during_rename(self):
        import os
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            stage=root/"stage"
            stage.mkdir()
            (root/"reports").mkdir()
            for name in ["history.jsonl","coverage.json","ripple_1d.json","ripple_7d.json"]:
                (stage/name).write_text("new")
            today=dt.date(2026,5,1)
            clock=[0]
            class Clock(dt.datetime):
                @classmethod
                def now(cls,tz):
                    return cls(2026,5,1+clock[0],tzinfo=tz)
            replace=os.replace
            def advance(src,dst):
                replace(src,dst)
                if Path(dst).name==".pending":
                    clock[0]=1
            with patch.object(os,"replace",advance),patch.object(dt,"datetime",Clock):
                with self.assertRaises(ValueError):
                    monitor.durable_publish(stage,root,today)
                with self.assertRaises(SystemExit):
                    monitor._recovery.confirm_sample_day(today)
            self.assertFalse((root/".pending").exists())
            self.assertFalse((root/"history.jsonl").exists())

    def test_uncommitted_rename_is_never_replayed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            (root/"reports").mkdir()
            pending=root/".pending"
            pending.mkdir()
            (root/"history.jsonl").write_text("live")
            for name in ("history.jsonl","coverage.json","ripple_1d.json","ripple_7d.json"):
                (pending/name).write_text("uncommitted")
            monitor.recover(root)
            self.assertFalse(pending.exists())
            self.assertEqual((root/"history.jsonl").read_text(),"live")
            self.assertFalse((root/"coverage.json").exists())
            self.assertEqual(list((root/"reports").iterdir()),[])

    def test_empty_sample_is_covered(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            today=dt.date(2026,3,15)
            sample={"example":{"count":0,"empty":True,"truncated":False}}
            monitor.atomic_write(root/"coverage.json",{"2026-03-14":sample})
            for days in (1,7):
                monitor.atomic_write(root/f"ripple_2026-03-14_{days}d.json",{"meta":{"brands":[]}})
            monitor.annotate(root,root,today,sample)
            meta=json.loads((root/"ripple_2026-03-14_1d.json").read_text())["meta"]
            self.assertEqual(meta["sample_day_utc"],"2026-03-15")
            self.assertTrue(meta["history_ready"])

    def test_restart_after_midnight_marker(self):
        import os
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            pending=root/".pending"
            pending.mkdir()
            marker=pending/".committed-2026-05-01"
            marker.touch()
            stamp=dt.datetime(2026,5,2,tzinfo=dt.timezone.utc).timestamp()
            os.utime(marker,(stamp,stamp))
            monitor.recover(root)  # Stale preparation must not abort the new run.
            self.assertFalse(pending.exists())
            self.assertFalse((root/"history.jsonl").exists())

    def test_valid_previous_day_replay_completes(self):
        import os
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            (root/"reports").mkdir()
            pending=root/".pending"
            pending.mkdir()
            marker=pending/".committed-2020-05-01"
            marker.touch()
            stamp=dt.datetime(2020,5,1,12,tzinfo=dt.timezone.utc).timestamp()
            os.utime(marker,(stamp,stamp))
            for name in ("history.jsonl","coverage.json","ripple_1d.json","ripple_7d.json"):
                (pending/name).write_text("saved")
            (root/"coverage.json").write_text("old")
            monitor.recover(root)
            self.assertFalse(pending.exists())
            self.assertEqual((root/"coverage.json").read_text(),"saved")
            self.assertEqual((root/"reports"/"ripple_1d.json").read_text(),"saved")

    def test_canonical_reddit(self):
        self.assertFalse(feeds.canonical_reddit_url("/r/test/comments/abc/slug/?utm_source=share"))
        self.assertTrue(feeds.valid_evidence("reddit",feeds.canonical_reddit_url("/user/example/comments/abc123/a_story/")))
        for slug in ("caf%C3%A9","café","story"):
            url=feeds.canonical_reddit_url("/r/france/comments/abc123/"+slug+"/")
            self.assertEqual(url,"https://www.reddit.com/r/france/comments/abc123")
            self.assertTrue(feeds.valid_evidence("reddit",url))
