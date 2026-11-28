# Madridista AI — Production Operations Runbook

This runbook describes standard procedures, failure modes, and recovery commands for the Madridista AI system.

---

## 1. Daily Health & Monitoring

### Check System Status
From your authorized Telegram account (`OWNER_CHAT_ID`), run:
```text
/status
```
Returns:
- Uptime and current mode (`DRY_RUN` vs live)
- State of Kill Switch and Pause flag
- Database connectivity and pending draft count
- External API quota consumption (Gemini calls today, football-data requests)

### View Pending Queue
```text
/queue
```
Shows all drafts in `PENDING_APPROVAL` or `SCHEDULED` state.

---

## 2. Emergency Operations

### Kill Switch (`/kill`)
If Facebook rate limits the page, unusual behavior occurs, or incorrect posts are drafted:
1. Send `/kill` in Telegram.
2. The kill switch is immediately written to the database (`settings.killed = True`).
3. APScheduler suspends all publish tasks and comment-polling tasks immediately.
4. **State persists across daemon restarts.**
5. To revive operations safely, send `/resume`.

### Pause Mode (`/pause`)
If you want to temporarily suspend posting without activating emergency alarms:
1. Send `/pause` in Telegram.
2. Draft generation continues in the background, but publishing to Facebook is held until `/resume`.

---

## 3. Database Maintenance & Backups

### Automated Backup Script
Run the automated backup script to create a timestamped snapshot of the SQLite database:
```bash
python scripts/backup_db.py
```
This performs a safe SQLite VACUUM INTO backup without stopping the running container or acquiring blocking write locks.

---

## 4. Common Failure Modes & Resolution

### Error: Facebook Graph API `190` (Invalid / Expired OAuth Access Token)
- **Symptom**: Telegram reports `[ERROR] Facebook publish failed: Error 190 OAuthException`.
- **Cause**: User changed password, revoked app permissions, or the 60-day parent token lapsed.
- **Remedy**:
  1. Follow `docs/meta_token_guide.md` to regenerate your Page Access Token.
  2. Update `FB_PAGE_ACCESS_TOKEN` in your `.env`.
  3. Restart the container: `docker compose restart madridista-ai`.

### Error: football-data.org `429` (Too Many Requests)
- **Symptom**: Logs indicate HTTP 429 or Token Bucket depletion.
- **Cause**: Free tier allows maximum 10 requests/minute.
- **Remedy**:
  - The client has a strict 6 req/min rate limiter and TTL caching.
  - If a 429 occurs, the system pauses football-data syncing for 60 seconds and falls back to SQLite match cache. No intervention required.

### Error: Gemini API Quota Exhaustion
- **Symptom**: Daily Gemini limit hit or HTTP 429 ResourceExhausted.
- **Remedy**:
  - The system caps calls at `GEMINI_MAX_CALLS_PER_DAY` (default 50).
  - New drafts pause until midnight UTC or until the owner raises `GEMINI_MAX_CALLS_PER_DAY` in `.env`.

---

## 5. Automated Background Jobs (APScheduler)

Madridista AI runs 6 automated background jobs governed by `MadridistaScheduler`:

| Job ID | Interval / Schedule | Purpose |
|---|---|---|
| `sync_matches` | Every 6 hours | Syncs upcoming fixtures & results from football-data.org into SQLite. |
| `match_triggers` | Every 10 minutes | Checks match schedule: fires `PRE_MATCH` draft ~3h before kickoff, `FULL_TIME` draft ~5m after match ends. |
| `publish_scheduled` | Every 1 minute | Scans for drafts in `SCHEDULED` state whose target time has arrived and publishes them to Facebook. |
| `poll_comments` | Every 5 minutes | Polls Facebook comments on posts from the last 7 days, classifies via Gemini, and drafts replies for owner approval. |
| `weekly_table` | Mondays at 09:00 AM (Europe/Madrid) | Generates and sends a weekly `TABLE_SNAPSHOT` draft to the Telegram owner. |
| `nightly_backup` | Daily at 03:00 AM (Europe/Madrid) | Executes online SQLite `VACUUM INTO` backup to `data/backups/`. |

### Publishing Guardrails Enforced:
1. **Kill Switch & Pause**: All publish actions are instantly blocked if `/kill` or `/pause` is active.
2. **Daily Post Cap**: Max 4 posts per 24-hour sliding window.
3. **Minimum Post Spacing**: At least 90 minutes must elapse between consecutive Facebook posts.
4. **Quiet Hours**: 23:00 to 07:00 Europe/Madrid (notifications and proactive non-match drafts suppressed).

