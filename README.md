# <img src="assets/brand/ripple.svg" width="36" alt=""> AkuchiS Ripple

![AkuchiS Ripple](assets/brand/ripple-banner.svg)

Brand mention and emerging trend monitor. Collects from public feeds, deduplicates by platform and ID, scores mentions against a rolling window, and emits structured JSON reports. Inspired by the historical AkuchiS SCOUT scheduled query workflow. Clean-room implementation. Python 3.11+ standard library only.

## What counts

Ripple counts each platform and post ID once. A post can mention several brands. A hashtag needs at least two distinct matching posts and a rise over the preceding equal window. Daily collection suppresses trend labels until it has comparable runs for both windows. Counts describe one page per source and can miss activity between checks.

| Source | Scope | Environment |
| --- | --- | --- |
| GitHub | Public issue and pull request search | No token |
| Bluesky | Public search where permitted | No token |
| Reddit | Approved OAuth search | `REDDIT_TOKEN` |
| Instagram | Media tagging the connected professional account. Brand matching runs on returned captions. | `IG_TOKEN`, `IG_USER_ID`, `IG_GRAPH_VERSION` |

Use authorised accounts only. No browser automation or access workarounds. Keep credentials outside the repository. An unavailable source stops the run before history is replaced. A successful empty page counts as a completed sample with zero results. Missing runs and truncated pages suppress trends. Unsupported Reddit or Bluesky evidence links are skipped and mark a page as partial. A comparison also requires prior matching posts. Live coverage depends on account permissions. GitHub search has been tested live. Reddit and Bluesky have offline checks only. Instagram returned an empty tagged sample in live testing.

## Offline JSONL Example

Each line is a self-contained record. No network access needed for testing.

```jsonl
{"platform":"bluesky","id":"at://did:example:1/post/abc","text":"Loving the new AkuchiS Ripple dashboard #ripple #launch","date":"2025-06-10","url":"https://bsky.app/profile/example/post/abc"}
{"platform":"github","id":"4200001","text":"AkuchiS Ripple v1.2 release notes #ripple","date":"2025-06-11","url":"https://github.com/example/repo/issues/1"}
{"platform":"reddit","id":"x7k9m2","text":"Anyone else tracking AkuchiS Ripple? #ripple #trending","date":"2025-06-11","url":"https://www.reddit.com/r/example/comments/x7k9m2"}
```

Save these sample lines as posts.jsonl and run the following from the checkout. Offline results depend entirely on your input coverage.

```bash
python3 ripple.py \
  --input posts.jsonl \
  --brand "AkuchiS" \
  --as-of 2025-06-11 \
  --days 7 \
  --require-platform bluesky \
  --require-platform github \
  --output reports
```

## Recurring reports

Use Python 3.11 or newer on macOS or Linux. Run once daily after UTC midnight to generate yesterday’s report and a rolling seven-day report. Example for a scheduler running in UTC with the project installed at /opt/akuchis and a private writable state directory.

```cron
17 6 * * * /usr/bin/python3 /opt/akuchis/monitor.py --brand "AkuchiS" --source github --state /var/lib/ripple/akuchis
```

Add one `--source` per approved service. Use a separate state directory for each brand and source combination. Check exit status and report date before relying on results. Installing the project does not register a schedule.

## State and Retention

- **21 days** of local post history retained per brand.
- **Separate state directory** per brand (e.g., `/opt/akuchis/state/akuchis/`).
- **Reports retained** in `<state>/reports/` indefinitely.
- History is stored in `<state>/history.jsonl`. A pending journal is replayed on the next run after a process interruption. This does not guarantee recovery from power loss or disk corruption. Use a dedicated state directory. Ripple reserves .pending, .journal_ plus eight temporary characters and .done_ plus 32 lowercase hex digits. It removes abandoned work in those reserved directories under the lock. Reports are dated historical samples. Check sample_day_utc and the exit status. The sample day is fixed at the UTC acceptance reading after staging. A change of day before acceptance stops the run. The marker records that reading even when the operating system delays the final rename. Once file replacement starts, recovery completes that dated batch even after midnight. A day change during delivery produces a nonzero exit and calls for a fresh run. Read reports only after a successful run.
- Lock file prevents concurrent runs on the same state directory.

## Privacy

- No credentials are stored in source, state, or reports.
- Tokens (where required by a platform) are read from environment variables at runtime and never logged.
- History can contain personal information from posts. Restrict access and comply with each source’s retention terms.
- Reports contain evidence URLs, hashtag counts and coverage information.
- No promise of service access or availability is made.

## Testing

```bash
python3 -m unittest
```

All tests run offline against fixture JSONL files. No network calls during test execution.
