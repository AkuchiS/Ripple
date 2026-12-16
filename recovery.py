"""Ripple: durable publish with write-ahead redo journal and crash recovery."""
import os
import shutil
import datetime
import pathlib
import uuid
import tempfile


def _validate(stage: pathlib.Path, state: pathlib.Path, today: datetime.date):
    if not isinstance(today, datetime.date):
        raise TypeError("today must be a datetime.date")
    if datetime.datetime.now(datetime.timezone.utc).date() != today:
        raise ValueError("Current UTC date does not match today")
    if not stage.is_dir() or not state.is_dir():
        raise ValueError("stage and state must be directories")
    if not (state / "reports").is_dir():
        raise ValueError("state/reports must exist")
    names = {p.name for p in stage.iterdir() if p.is_file()}
    if not {"history.jsonl", "coverage.json"}.issubset(names):
        raise ValueError("stage missing history.jsonl or coverage.json")
    ripple = sorted(n for n in names if n.startswith("ripple_") and n.endswith(".json"))
    if len(ripple) != 2:
        raise ValueError("stage must contain exactly two ripple_*.json files")
    return ripple


def recover(state: pathlib.Path, *, publishing=False):
    """Replay .pending journal via fresh copies; coverage.json is written last."""
    pending = state / ".pending"
    if not pending.is_dir():
        return
    # Until the date check succeeds, no live file has changed. A process
    # interruption during the rename leaves an uncommitted preparation.
    # A process can pause across midnight between a clock read and
    # creation. Compare the actual marker timestamp on every replay.
    markers = list(pending.glob(".committed-*"))
    valid = False
    if len(markers) == 1:
        marker = markers[0]
        created = datetime.datetime.fromtimestamp(
            marker.stat().st_mtime_ns // 1_000_000_000, datetime.timezone.utc
        ).date()
        # Compare two historical facts only. A valid journal from any prior
        # day must complete. The current clock is irrelevant during replay.
        valid = marker.name == ".committed-" + created.isoformat()
    if not valid:
        abandoned = state / f".done_{uuid.uuid4().hex}"
        os.replace(pending, abandoned)
        shutil.rmtree(abandoned)
        if publishing and markers:
            raise ValueError("Journal marker date mismatch. Retry today's sample.")
        return
    ripple = sorted(pending.glob("ripple_*.json"))
    history = pending / "history.jsonl"
    coverage = pending / "coverage.json"
    temps = []
    try:
        for src in ripple:
            dst_dir = state / "reports"
            fd, tmp = tempfile.mkstemp(dir=pending)
            os.close(fd)
            temps.append(tmp)
            shutil.copy2(src, tmp)
            os.replace(tmp, dst_dir / src.name)
        fd, tmp = tempfile.mkstemp(dir=pending)
        os.close(fd)
        temps.append(tmp)
        shutil.copy2(history, tmp)
        os.replace(tmp, state / "history.jsonl")
        fd, tmp = tempfile.mkstemp(dir=pending)
        os.close(fd)
        temps.append(tmp)
        shutil.copy2(coverage, tmp)
        os.replace(tmp, state / "coverage.json")
    except BaseException:
        for t in temps:
            try:
                os.unlink(t)
            except OSError:
                pass
        raise
    done = state / f".done_{uuid.uuid4().hex}"
    os.replace(pending, done)
    shutil.rmtree(done)


def durable_publish(stage: pathlib.Path, state: pathlib.Path, today: datetime.date):
    """Write-ahead journal publish: copy to temp, rename to .pending, recover."""
    ripple = _validate(stage, state, today)
    recover(state)
    tmp = pathlib.Path(tempfile.mkdtemp(prefix=".journal_", dir=state))
    try:
        for name in ["history.jsonl", "coverage.json"] + ripple:
            shutil.copy2(stage / name, tmp / name)
        if datetime.datetime.now(datetime.timezone.utc).date() != today:
            raise ValueError("UTC date changed before commit")
        os.replace(tmp, state / ".pending")
        # No destination has been touched at this point.
        if datetime.datetime.now(datetime.timezone.utc).date() != today:
            os.replace(state / ".pending", tmp)
            raise ValueError("UTC date changed during journal rename")
        # The sample is accepted at this explicit UTC reading, independent
        # of filesystem timestamp resolution. Persist the acceptance instant
        # on a prepared marker before atomically exposing it for replay.
        marker = state / ".pending" / ".prepared"
        marker.touch(exist_ok=False)
        accepted = datetime.datetime.now(datetime.timezone.utc)
        if accepted.date() != today:
            os.replace(state / ".pending", tmp)
            raise ValueError("UTC date changed before acceptance")
        stamp = int(accepted.timestamp())
        os.utime(marker, (stamp, stamp))
        os.replace(marker, marker.with_name(".committed-" + today.isoformat()))
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    recover(state, publishing=True)


"""Ripple: remove abandoned journal directories from a locked state directory."""
import re
import shutil
import stat
from pathlib import Path

_RESERVED = re.compile(r"[.]journal_[a-z0-9_]{8}|[.]done_[0-9a-f]{32}")


def cleanup(state: Path) -> None:
    """Delete abandoned journal/done dirs directly under ``state``; caller holds the lock."""
    for entry in state.iterdir():
        if entry.name == ".pending" or not _RESERVED.fullmatch(entry.name):
            continue
        st = entry.lstat()
        if stat.S_ISDIR(st.st_mode):
            shutil.rmtree(entry)


def confirm_sample_day(today: datetime.date) -> None:
    """Validate that `today` matches the current UTC date.

    Parameters
    ----------
    today: datetime.date
        The UTC date associated with a previously published historical report.

    Raises
    ------
    SystemExit
        If the current UTC date differs from `today`. The exit message
        explains that a new run is required for the current day.

    Returns
    -------
    None
        If the dates match.
    """
    if not isinstance(today, datetime.date):
        raise TypeError("today must be a datetime.date instance")

    current_utc_date = datetime.datetime.now(datetime.timezone.utc).date()
    if current_utc_date != today:
        raise SystemExit(
            "The dated sample was saved but a new run is required for the current UTC day."
        )
    # Dates match; nothing to do. Function returns None.
