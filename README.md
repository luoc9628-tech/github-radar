# GitHub-Radar

[![Tests](https://github.com/luoc9628-tech/github-radar/actions/workflows/tests.yml/badge.svg)](https://github.com/luoc9628-tech/github-radar/actions/workflows/tests.yml) ![Python 3.9+](https://img.shields.io/badge/python-3.9%2B-blue) [![MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE) · [简体中文](README.zh-CN.md)

Follow public GitHub projects over time. Radar discovers newly created repositories, revisits known projects by GitHub ID and stores dated observations in SQLite. Daily and weekly Markdown reports in **Simplified Chinese** link each recommendation to its evidence and show which measurements are missing.

[Daily report excerpt](examples/daily.md) · [Weekly research excerpt](examples/weekly.md) · [Default configuration](config/radar.json)

## A real collection

On 11 November 2026, a local run recorded 59 repositories. Ten appeared in the daily report and five in the weekly report. This terminal capture shows verification on a copy of that dataset. The report excerpts retain selected measurements and omit upstream README text.

![Verification of 59 snapshots, two reports and 15 entries](docs/verify.png)

## Quick start

Use Python 3.9+ on macOS or Linux with system time-zone data. The runtime uses the Python standard library.

```sh
git clone https://github.com/luoc9628-tech/github-radar.git
cd github-radar
python3 -m venv .venv
. .venv/bin/activate
python -m pip install .
github-radar status
github-radar run --candidate-limit 6 --detail-limit 2 --activity-pages 1 --max-requests 25
github-radar report --kind weekly
github-radar verify
```

You can also run `python3 -m radar` directly from the checkout. Open the Markdown files under `reports/daily/` and `reports/weekly/`. Installed commands use the current directory by default. Pass `--root` before the subcommand for a permanent workspace.

## Configure a run

Edit `config/radar.json` under the workspace root. For a separate workspace, copy the [default file](config/radar.json) there first. For example, set `watchlist` to `["python/cpython"]`, `detail_limit` to `2` and `activity_pages` to `1`. Run `github-radar collect --no-discovery` to refresh the watchlist and previously discovered projects.

| Command | Result |
| --- | --- |
| `collect` | Sample six search lanes and refresh known repositories. |
| `run` | Collect and write a daily report from available evidence. |
| `report --kind weekly` | Generate a weekly research report offline. |
| `status` / `verify` | Inspect stored counts or check report hashes, metrics and SQLite integrity. |
| `scheduled` | Back up the database, collect with a credential and verify the reports. |

Supply a public-repositories-only read credential through `GITHUB_TOKEN` or `GH_TOKEN` for authenticated collection. See [.env.example](.env.example) and [credential handling](SECURITY.md). After initial collection, schedule the installed executable with an absolute workspace path. Sundays in Asia/Shanghai add a weekly report. [Scheduler guide](docs/scheduling.md)

## Architecture

```mermaid
flowchart LR
    API[GitHub REST API] --> C[Discovery and collection]
    C --> D[(SQLite history)]
    D --> A[Evidence and scoring]
    A --> R[Markdown reports]
    R --> V[Verification]
    D --> V
```

The HTTP client handles conditional requests and rate limits. The collector stores star observations, README and license evidence, commits, issues, pull requests and releases. The analyzer scores eligible candidates and the renderer records a manifest for each report. Weekly reports include suggested validation work. [Scoring rules (中文)](docs/scoring.md) · [Data model (中文)](docs/data-model.md)

## FAQ

**Why is growth missing?** Net change requires a snapshot on the exact UTC date seven or thirty days earlier. A first run has neither baseline. Negative changes are preserved.

**Why is a report short?** A request budget, incomplete pages, freshness and repeat-recommendation thresholds affect eligibility. Truncated counts are lower bounds. Exit code 2 means partial collection. Resume after quota resets.

**Where does my data go?** The workspace holds `data/`, `logs/` and `reports/`. Set `RADAR_DB` or pass `--db` to override the SQLite path. Review excerpts before sharing upstream text or metadata.

**Does analysis need an AI key?** Scoring uses local rules. Generated reports and most CLI messages are in Simplified Chinese.

[Contributing](CONTRIBUTING.md) · [Security](SECURITY.md) · [Changelog](CHANGELOG.md) · [License](LICENSE)
