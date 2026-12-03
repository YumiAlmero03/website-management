# aaPanel scheduler setup

Use the app's private Supervisor daemon, its existing MySQL database, and the
same app account and persistent storage as the API. Confirm the [database
backup and restore procedure](DEPLOYMENT.md) before upgrading an existing
installation. The Phase 6 migration upgrades `20261128_0012` to
`20261202_0013`.

The commands below use the documented deployment path
`/www/wwwroot/webtracker.com/contenthub-ai`, persistent storage
`/www/wwwroot/.contenthub-storage`, and app account `www`. Substitute your
existing app paths if they differ.

1. Back up the dedicated app database and verify the backup can be restored to
   a separate test database. Deploy the matching code using the app's existing
   checkout. From the app's backend directory, use the application account to
   apply the additive migration.

   ```bash
   cd /www/wwwroot/webtracker.com/contenthub-ai/backend
   runuser -u www -- .venv/bin/alembic current
   runuser -u www -- .venv/bin/alembic upgrade head
   runuser -u www -- .venv/bin/alembic current
   ```

2. Keep `AUTOMATION_MANAGED_SCHEDULES=true` in the app's private `.env`.
   The app setup script generates the private Supervisor program
   `contenthub-automation`, which uses the command
   `backend/.venv/bin/python -m workers.automation work` from the backend directory.
   Use the existing setup workflow with `--resume` after the migration to
   rebuild the app and refresh its private Supervisor file.

   ```bash
   cd /www/wwwroot/webtracker.com/contenthub-ai
   APP_DIR="$PWD" STORAGE_ROOT=/www/wwwroot/.contenthub-storage RUN_USER=www bash setup-aapanel.sh --resume
   ```

   Verify it using
   the exact Supervisor binary from your deployment PATH.

   ```bash
   runuser -u www -- supervisorctl -c /www/wwwroot/.contenthub-storage/runtime/supervisord.conf status contenthub-automation
   ```

3. In aaPanel, open **Cron → Add Task → Shell Script**. Name it
   **ContentHub Automation Dispatcher**, select **N Minutes**, and enter
   **1**. This interval should match `AUTOMATION_DISPATCH_INTERVAL_MINUTES`.
   Use this command.

   ```bash
   cd /www/wwwroot/webtracker.com/contenthub-ai/backend
   runuser -u www -- .venv/bin/python -m workers.automation dispatch
   ```

4. Disable legacy ContentHub cron tasks using `run-due-scans`,
   `run-due-publishes`, and `run-daily-indexing`. Managed mode skips those
   commands and the API's built-in daily indexing trigger. The manual **Run
   Indexing** action remains available.

   Keep the existing five-minute Cron task for retrying manually requested AI
   work. If it is missing, add **ContentHub Manual AI Job Recovery** on the same
   schedule. This command picks up only manual work in managed mode. The
   Automation worker handles jobs created by its own rules.

   ```bash
   cd /www/wwwroot/webtracker.com/contenthub-ai/backend
   runuser -u www -- .venv/bin/python -m app.cli run-pending-ai-jobs --limit 10
   ```

5. Optionally add a private daily aaPanel task for application history cleanup
   after choosing `AUTOMATION_HISTORY_RETENTION_DAYS`.

   ```bash
   cd /www/wwwroot/webtracker.com/contenthub-ai/backend
   runuser -u www -- .venv/bin/python -m workers.automation prune
   ```

6. Open **Automation** and confirm new rules are disabled. Use **Dry Run** on
   one active test site and inspect the completed job in **Job queue and
   history**. Check the dispatcher under **Cron & Scheduler** and the worker
   log at `logs/automation-worker.log` under persistent storage.

For an incident, use **Emergency pause** in the app and inspect running jobs.
The worker and scheduler heartbeats identify which process needs attention.
For an app rollback, restore the previously verified app services using the
existing deployment procedure. Reverting the additive migration removes
automation rules and history, so do it only after a verified backup and a
review of the stored jobs.
