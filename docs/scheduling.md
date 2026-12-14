# Scheduled collection

Run an initial collection in a permanent workspace. Configure your scheduler with the absolute path to the installed executable, followed by `--root /path/to/workspace scheduled`. For example, cron's `0 9 * * *` triggers daily at 09:00 in the scheduler's time zone. Weekly reports are due on Sundays in Asia/Shanghai. Snapshot dates are UTC.

The scheduled command locks and verifies the existing database, checks its same-day completion marker, obtains a read credential, takes an online SQLite backup, collects, generates and verifies reports. Retain or rotate files in `data/backups/` according to disk space.

Exit 0 means completed, already completed or explicitly simulated. Exit 1 indicates a local or verification error, 2 indicates incomplete collection, and 3 indicates missing authentication. Inspect `logs/scheduled-latest.json` locally. Run `scheduled --simulate` in a copy to exercise backup and report generation offline. The simulation writes files there.

The legacy launchd example invokes `scripts/run.sh` for an ordinary daily report. Schedule the `scheduled` command above for the weekly-aware authenticated workflow.
