# Deployment and Operations

## Initial services
- `nginx`: internet-facing reverse proxy/TLS.
- `frontend`: Next.js app.
- `api`: FastAPI.
- `worker`: Celery delivery workers.
- `sweeper`: queues stalled events again (its own process, T035, ADR-027).
- `dispatcher`: outbox publisher (its own process, T025, ADR-024).
- `postgres`: private persistent database.
- `redis`: private broker/rate-limit store.
- `monitor`, `prometheus`, `grafana`: metrics and alerts, optional (T060, ADR-042).

## Local development stack (implemented, T004)
`docker compose up --build --wait` after `cp .env.example .env` and replacing every `change-me` value (staging/production settings reject them). Services: `postgres`, `redis`, `migrate` (one-shot `alembic upgrade head` as the schema-owner role), `api`, `worker` (Celery, T024), `dispatcher` (outbox, T025), `sweeper` (recovery, T035), `egress-proxy` (Smokescreen, T031), `frontend` (dashboard, T050), `nginx` on `NGINX_HTTP_PORT` (default 8080). `scripts/compose-smoke.sh` runs an isolated stack and verifies the security properties in ADR-013, ADR-023 and ADR-024, including that a capture through Nginx reaches the worker via the dispatcher.

- Passwords are interpolated into connection URLs and must be URL-safe (`secrets.token_urlsafe`).
- Database roles are created by `infrastructure/postgres/init/01-roles.sh` only when the data volume is first initialized. Changing role passwords in `.env` later requires `ALTER ROLE` or recreating the volume (`docker compose down -v`, which deletes data).
- Secrets are passed as environment variables in this local stack; production must use file-based secrets (T064).
- Redis (ADR-023): ACL users come from `infrastructure/redis/acl.rules`, with one password per user (`WG_REDIS_API_PASSWORD`, `WG_REDIS_WORKER_PASSWORD`, `WG_REDIS_DISPATCHER_PASSWORD`; Redis refuses to start if one is missing). The `default` user is disabled. Each service's `REDIS_URL` names its own user, and staging/production refuse a URL without a user and password. Redis runs as uid 999 with no capabilities, `maxmemory` `WG_REDIS_MAXMEMORY` (64mb) under the container limit `WG_REDIS_MEM_LIMIT` (128m), and no persistence. The health check needs no credentials: an unauthenticated `PING` must answer `NOAUTH`.
- Worker (ADR-023): `WORKER_CONCURRENCY` prefork processes (default 2), on the internal `backend` and `delivery` networks. Its health check requires the heartbeat file `/tmp/worker-heartbeat` to be fresh within 30 s (`python -m app.workers.heartbeat`). Compose does not restart an unhealthy container. Logs are JSON (`--quiet` suppresses the plain-text banner).
- Worker database role (ADR-025): `WG_WORKER_DB_USER`/`WG_WORKER_DB_PASSWORD`, only what a delivery reads and writes (event payload and state, destination, attempts; ADR-028), granted by the migration job via `MIGRATION_WORKER_ROLE`. On an existing volume create it by hand, as described for the dispatcher below, and re-run `migrate`. The worker checks its database access before consuming and exits with `worker_database_check_failed` if the password or a grant is wrong.
- Dispatcher (ADR-024): `python -m app.workers.dispatcher`, one container (several are safe: their claims take turns), `backend` network only, Redis user `wg_dispatcher`, database role `WG_DISPATCHER_DB_USER`/`WG_DISPATCHER_DB_PASSWORD` (outbox columns and event state only; granted by the migration job via `MIGRATION_DISPATCHER_ROLE`). The role is created with the data volume: on an existing volume create it by hand (`CREATE ROLE … LOGIN PASSWORD …; GRANT CONNECT ON DATABASE …; GRANT USAGE ON SCHEMA public …`) and re-run `migrate`, or recreate the volume. Its health check requires `/tmp/dispatcher-heartbeat` to be fresh within 120 s, which shows the database loop is running; a broker outage or wrong Redis password keeps it healthy and shows up as `outbox_publish_failed` logs and rising `outbox.publish_attempts`. On `SIGTERM` it releases claimed records it has not published; a crashed dispatcher's records are re-published after the 120 s lease.
- Limit per customer (ADR-029): `TENANT_DELIVERY_LIMIT` (default 1) on the dispatcher and the worker, which must agree. Keep it below the total number of worker processes (`WORKER_CONCURRENCY` times the worker containers), or one customer's slow destinations can hold up everyone. Upgrading to migration `0012` stops outbox writes, and so captures, while its two indexes are built.
- Limit per destination host (ADR-033): `DESTINATION_HOST_LIMIT` (default 2) on the worker, over all customers. Keep it above `TENANT_DELIVERY_LIMIT`, or one customer can keep a shared host busy for everyone. It has an effect only below the total number of worker processes.
- Rate limits (ADR-033): per address and capture URL in `infrastructure/nginx`, per customer in `app/common/rate_limits.py`. `rate_limit_unavailable` at ERROR in the API's log means that Redis cannot count and **no limit per customer is applied**. After changing `acl.rules`, restart Redis. Behind a load balancer, set `real_ip` first, or all visitors share one limit (T064).
- Sweeper (ADR-027): `python -m app.workers.sweeper`, one container (several are safe, but only one works at a time), `backend` network only, no `REDIS_URL`. Database role `WG_SWEEPER_DB_USER`/`WG_SWEEPER_DB_PASSWORD`, granted by the migration job via `MIGRATION_SWEEPER_ROLE`. **On an existing volume, create the role by hand before upgrading,** as described for the dispatcher above: `migrate` fails without it, and the services that depend on it do not start. The health check requires `/tmp/sweeper-heartbeat` to be fresh within 60 s. `sweep_failed` at ERROR (with an SQLSTATE) means a missing grant or an old schema and does not heal by itself; at WARNING it is an outage and is retried.

- Upgrading to T032 starts real delivery: every event still `pending` is sent soon after the new worker starts, however old it is. Pause endpoints first if that is not wanted. Give the worker more than 120 s to stop (`stop_grace_period: 130s`), or a deploy kills requests in progress. `delivery_not_sent` at ERROR means that the egress proxy is unavailable, or a signing secret cannot be decrypted (see Encryption keys); no customer attempt is used.

- **Upgrading to T042 (ADR-034):** set `ENCRYPTION_KEYS`, run the migration, update the worker, then the API. A worker from before T042 would send unsigned requests for endpoints that sign. After rolling back the worker, the same applies.

- **Upgrading to T041 (ADR-036):** run the migration (`0015`), then update every API process before anyone turns signature checks on. An older API accepts every capture unchecked, also after a rollback. The migration's downgrade refuses to run while secrets exist.
- `verification_unavailable` at ERROR in the API's log means that it has no key for an endpoint's secret. Captures of that endpoint get `503` and are not stored. Put the missing key back (see Encryption keys).

- **Dashboard (ADR-041):** `frontend`, on the internal `web` network with Nginx only. It needs no configuration or secrets. After upgrading, recreate Nginx too, so that it loads the new routes.

- **Metrics and alerts (ADR-042):** `docker compose --profile monitoring up --build --wait` adds `monitor`, `prometheus` and `grafana` (about 0.7 GB of memory). Grafana: http://127.0.0.1:3001 (not `localhost`, or the browser also sends it the dashboard's session cookie), user `admin`, password `WG_GRAFANA_ADMIN_PASSWORD`, on this computer only (`GRAFANA_PORT`). To stop them, name the profile again: `docker compose --profile monitoring stop monitor prometheus grafana`.
- **Upgrading to T060:** on an existing volume, create the monitor's role by hand first, even without the profile: `migrate` fails without it. As described for the dispatcher above, with `WG_MONITOR_DB_USER`/`WG_MONITOR_DB_PASSWORD`. Compose also needs `WG_GRAFANA_ADMIN_PASSWORD` in `.env`. Migration `0016` stops writes, and so captures and deliveries, while its two indexes are built.

## Production server
One Linux server runs everything but the dashboard with Docker Compose (ADR-046): `docker-compose.yml` plus `docker-compose.production.yml`. Only ports 80 and 443 are public. The certificate comes from Let's Encrypt and renews itself. The dashboard runs on Cloudflare (ADR-059): see "Dashboard on Cloudflare".

**If this server fails, WebhookGuard is down until it is back, and webhooks sent meanwhile are lost unless the sender repeats them.** Before real customers use it: alerts that reach somebody, and the open points below.

### Setting up
1. A server with 4 processors, 8 GB of memory and a current Linux, at a provider with a firewall and snapshots, in a region near the customers. Automatic security updates and clock synchronisation on; SSH with keys only.
2. Provider's firewall, incoming: TCP 80 and 443 from everywhere, SSH from your own address only, nothing else. Use the provider's firewall: Docker's published ports bypass `ufw`.
3. DNS: an `A` record for the server's name, for example `api.example.com`. No `AAAA` record: the server answers over IPv4 only.
4. Docker with Compose 2.24.4 or newer, `git`, `python3`, `openssl`, and `gh` 2.68 or newer, signed in (`gh auth login`). Give it an account or token that can only read.
5. Clone the repository. `cp .env.example .env && chmod 600 .env`, then:
   - replace every `change-me` with a value of its own (`openssl rand -hex 24`), and create `ENCRYPTION_KEYS` as described below;
   - set `APP_ENV=production` (or `staging`), `WG_DOMAIN`, `WG_DASHBOARD_DOMAIN`, `WG_ACME_EMAIL` and `COMPOSE_FILE` (see the end of the file);
   - for metrics and emails about alerts, set `COMPOSE_PROFILES=monitoring` and `WG_ALERT_PING_URL` (see Alerts).
6. Keep a copy of `.env` in a password manager. **Without `WG_BACKUP_PASSWORD` no backup can be read, and without `ENCRYPTION_KEYS` a backup cannot give the signing secrets back.** Update the copy after every change.
7. Backups: create a bucket in S3-compatible storage **at another provider**, with a key that is valid for this bucket only. Turn on versioning or object lock, so that somebody who takes over the server cannot destroy the backups too. Cloudflare R2 has no versioning, and its bucket locks stop `restic` from removing old backups: there, copy the bucket elsewhere now and then. Fill in the `WG_BACKUP_…` lines at the end of `.env`.
8. `sudo scripts/firewall.sh install` limits what the containers can reach, now and after every restart. Needs `iptables`. Run it again if the script changes: it installs a copy of itself.
9. Deploy as below. The first run also gets the certificate.

### Deploying a version
1. `git fetch && git checkout <commit on main>`
2. Copy the backend image with its digest from the summary of that commit's CI run into `.env` (`WG_BACKEND_IMAGE`).
3. `scripts/deploy.sh`

The script stops before changing anything if a setting is missing, the firewall for outgoing connections is off, the checkout has local changes, or the image was not built by CI on `main` from exactly this commit. Then it runs the migrations while the previous version keeps working. If they fail, the previous version stays. Next it replaces the worker and the other processes in the background, which can take over two minutes, then the API and Nginx. Captures are interrupted only while the API and Nginx are replaced, usually for seconds, and while a migration locks a table. Run the script after every change to `.env` too.

**Going back:** check out the earlier commit, put its digest into `.env`, and run `scripts/deploy.sh --rollback`. The database stays as it is; the previous version works on it (see "Changing the database schema"). That is only checked for one version back.

### Dashboard on Cloudflare
The dashboard is a Worker (`frontend/wrangler.jsonc`). Its name, `WG_DASHBOARD_DOMAIN`, belongs to a small front on Cloudflare Pages (`frontend/front/`), so the domain's DNS can stay at any provider.
- Once, on your own computer, in `frontend/`: `npx wrangler login`, then `npx wrangler pages project create webhookguard-front --production-branch main`.
- Once, in Cloudflare's dashboard: Workers & Pages, `webhookguard-front`, Custom domains: add `WG_DASHBOARD_DOMAIN`. Then, at the DNS provider, a `CNAME` record from it to the project's `pages.dev` address. In this order: otherwise visitors get error 522.
- Deploy the commit that runs on the server, after the server: `scripts/deploy-dashboard.sh <WG_DASHBOARD_DOMAIN> <WG_DOMAIN>`. It refuses a commit for which CI on `main` has not passed.
- If the domain's DNS ever moves to Cloudflare, the API's record must be "DNS only" (grey cloud). Behind Cloudflare's proxy, all visitors would share its addresses and so one limit.
- Going back: `npx wrangler rollback` in `frontend/`. Protect the Cloudflare account with a second factor: it controls the dashboard and the backups.
- Workers' free plan allows 10 ms of processor time for each page. If pages fail with error 1102, the paid plan is needed.

### The running installation
Live since 2026-12-28: dashboard https://webhookguard.azeemahmad.me, API and capture addresses https://api.webhookguard.azeemahmad.me.
- Server: one EC2 instance with 2 processors and 8 GB in Sydney (`ap-southeast-2`), the only region this AWS account may use. Backups: Cloudflare R2. DNS: Namecheap.
- **It runs on AWS credits. Upgrade the AWS account to the paid plan before they run out (estimated for early February 2027), or AWS closes it and the API is down.**
- There is no SSH. Open a shell in the AWS console: EC2, the instance, Connect, Session Manager. Then `sudo -iu ubuntu` and `cd webhookguard`.

### Afterwards
- With `COMPOSE_FILE` in `.env`, `docker compose ps` and `docker compose logs` work as usual. Start containers with the script only.
- Another domain: change DNS and `WG_DOMAIN`, stop Nginx (`docker compose stop nginx`), and deploy. The site is down until the script has a new certificate.
- Grafana listens on the server itself. With SSH, from your computer: `ssh -L 3001:127.0.0.1:3001 <server>`, then http://127.0.0.1:3001.
- Certificate: checked twice a day. `certificate renewal failed` in the log of `certbot` needs attention within days; an alert comes 14 days before the end, and Let's Encrypt sends no reminders. Nginx uses a new one within an hour.
- Browsers remember for a year that this name is HTTPS only. Going back to plain HTTP is not possible.

### Still open
See T064 in `project-management/tasks.md`.

## Encryption keys
`ENCRYPTION_KEYS` encrypts the endpoints' signing secrets (ADR-034) and the providers' secrets (ADR-036). It is a list of `id:key` pairs separated by commas. The first key encrypts, all of them decrypt. An ID is up to 32 of `a-z`, `0-9`, `_` and `-`; make a key with `openssl rand -base64 32`. The API and the worker must have the same value.

**Keep a copy apart from the database backups.** Without the keys, every signing secret is lost and every customer has to set up a new one. Whoever has both can read the secrets.

**An ID belongs to one key for good.** Never rename it or use it again for another key: stored secrets name their key by its ID. A date works well.

To change the key, apply each edit with `docker compose up -d --wait api worker`, or on a server with `scripts/deploy.sh` (`docker compose restart` keeps the old values):
1. Add the new key at the end: `2026-12:…,2027-06:…`. Both processes can now read it.
2. Put it first: `2027-06:…,2026-12:…`. New secrets use it.
3. Encrypt the stored secrets again: `docker compose exec api python -m app.modules.signing.reencrypt`. It can run while the system is in use. It must exit with 0, and log `"failed": 0` and the new key's ID as `encryption_key_id`.
4. Remove the old key. Old database backups still need it: keep a copy as long as you keep them.

If a key has leaked together with the database, changing it is not enough: customers must also replace their secrets with `expire_old_now`.

`delivery_not_sent` with `signing_unavailable` at ERROR means that the worker has no key for a secret. Events wait and use no attempt. Put the missing key back.

## Network boundaries
Only Nginx should be exposed publicly. PostgreSQL and Redis must remain on private Docker networks. Worker egress should be restricted and pass through the SSRF-safe outbound networking layer. The worker's only route out is the `egress-proxy` service (`EGRESS_PROXY_URL`, required for the worker in staging/production; policy in `infrastructure/egress/smokescreen.yaml`, ADR-026). On a server, `scripts/firewall.sh` limits the proxy to TCP 443/8443 on public addresses and to DNS on 1.1.1.1 and 9.9.9.9, which `docker-compose.production.yml` sets (ADR-047). It also keeps the proxy and Grafana away from the server itself. Its logs contain destination host names, never paths or bodies.

## Configuration
Provide `.env.example` with names, never real secrets:
`APP_ENV`, `DATABASE_URL`, `REDIS_URL`, `SECRET_KEY` (API only), `EGRESS_PROXY_URL` (worker only), `ENCRYPTION_KEYS` (API and worker), token expiry settings, Celery broker/result settings, `MAX_REQUEST_SIZE`, `MAX_REQUEST_HEADER_COUNT`, `MAX_REQUEST_HEADER_BYTES`, `DEFAULT_RETRY_LIMIT`, `DEFAULT_DELIVERY_TIMEOUT`, `LOG_LEVEL`, `DB_POOL_SIZE`, `DB_MAX_OVERFLOW`, `DB_POOL_TIMEOUT`, `DB_CONNECT_TIMEOUT`, `DB_STATEMENT_TIMEOUT_MS`, `DB_IDLE_IN_TRANSACTION_TIMEOUT_MS`, `METRICS_PORT` (none by default), `EVENT_RETENTION_DAYS` (sweeper only, 30 by default).

Migrations (`alembic upgrade head`) need only `MIGRATION_DATABASE_URL` (falls back to `DATABASE_URL`) and optional `MIGRATION_LOCK_TIMEOUT`, `MIGRATION_APP_ROLE` (restricts the app role) `MIGRATION_DISPATCHER_ROLE` (grants the dispatcher its columns, ADR-024 and ADR-029) and `MIGRATION_WORKER_ROLE` (grants the worker its claim columns, ADR-025) `MIGRATION_SWEEPER_ROLE` (grants the sweeper its columns, ADR-027) and `MIGRATION_MONITOR_ROLE` (grants the monitor its columns, ADR-042). With `APP_ENV` set to `staging` or `production`, all five roles are required and the job stops without them (ADR-045): always pass it `APP_ENV`. Recommended: a schema-owner role for migrations and a DML-only role for the application. Concurrent migration runs serialize on an advisory lock.

`PUBLIC_BASE_URL` (origin of the API and the capture addresses), `DASHBOARD_ORIGIN` (only if the dashboard has another one, ADR-059; both `https://` in staging/production) and `SESSION_IDLE_TIMEOUT_SECONDS` / `SESSION_ABSOLUTE_TIMEOUT_SECONDS` configure dashboard sessions (ADR-015). Do not put HTTP Basic or SSO auth in front of the API unless the edge strips `Authorization` (ADR-016).

On one server, secrets are in `.env`, which only its owner can read (ADR-048). Rotate credentials and encryption keys deliberately.

## CI/CD
GitHub Actions: install dependencies → Ruff → Mypy → unit tests → integration tests → Docker build → staging deploy → smoke tests → production deploy with approval. Use backward-compatible migrations for overlapping app versions.

Implemented (T005, ADR-014): lint/types, the same plus tests and a build for the dashboard (T050), unit + integration tests with an 80% coverage gate, dependency audit and workflow lint, image build with Compose smoke test. Since T063 (ADR-044): vulnerability scan, publishing with attestations, and the previous version's tests on a changed schema. Not yet implemented: staging/production deploy with GitHub Environments (T064), branch protection (T067).

### Published images
Every commit on `main` that passes CI is published as `ghcr.io/<owner>/<repository>/backend` and `…/frontend`, tagged with its full commit hash. The summary of the CI run lists the digests.

- **Deploy by digest** (`…/backend@sha256:…`), never by tag: running CI again for the same commit builds again and moves the tag.
- Check an image before deploying it:
  `gh attestation verify oci://ghcr.io/<owner>/<repository>/backend@sha256:… --repo <owner>/<repository> --signer-workflow <owner>/<repository>/.github/workflows/ci.yml --source-ref refs/heads/main`
- The database roles, Nginx, Redis and egress settings are not in the images. Use the files of the same commit.

### Vulnerability scan
`scripts/scan-images.sh` fails on a high or critical vulnerability for which a fix exists. New ones become known at any time, so a run can fail without a change of ours. Security updates of the distribution are installed with every build, so running CI again often fixes it; otherwise update the package. On your own computer, build with `--no-cache` to get them. If neither is possible, add an exception to `.grype.yaml`, with the reason and a date to look at it again. The workflow "Scan published images" scans the newest published images every day, and GitHub sends an email if it fails, to whoever last changed the schedule. If you run an older version, start it by hand with that commit. It does not scan the images we do not build (PostgreSQL, Redis, Nginx and others). GitHub turns the schedule off after 60 days without activity in the repository.

### Changing the database schema
During a deployment the previous version runs on the new schema for a while. A column or table can therefore only be removed or renamed in two releases: first stop using it, then remove it. `scripts/check-old-app.sh` runs the previous version's integration tests on the new schema whenever the migrations change. It also fails if a database role loses a right (`scripts/check-role-rights.py`, ADR-048). It compares with the commit before, not with what is deployed: before deploying several changes at once, run it with the deployed commit.

## Alerts
The service `report` tells Healthchecks.io once a minute which alerts fire, and Healthchecks.io sends the emails (ADR-060). It also sends one if it hears nothing for 6 minutes: then the server, or its way to the internet, is down. Details are in Grafana (dashboard "WebhookGuard operations", or Alerting).
- Set up: at healthchecks.io, a check with a period of 1 minute and a grace time of 5 minutes. Put its ping URL into `.env` as `WG_ALERT_PING_URL`, set `COMPOSE_PROFILES=monitoring`, and deploy.
- Try it: `docker compose exec report python3 -I /report.py test` causes an email with `TestAlert`. Within a minute, another says that all is well.
- What would be reported now: the same with `problems`.
- **Between two emails there is silence.** After the first problem, no email comes for a second one, not even if the server then goes down. So look into every alert soon, also a mere `DeadEvents`: the names of all current problems are in the check's events at healthchecks.io.

Their limits are starting values.

| Alert | What to look at first |
|---|---|
| `DeliveriesStopped` | Are the worker, dispatcher and egress proxy running? `delivery_not_sent` in the worker's log means that the proxy or an encryption key is missing |
| `Backlog` | More workers (`WORKER_CONCURRENCY`; first do T048 if customers share destinations), or many slow destinations at once: see "Delivery duration" |
| `StuckDeliveries` | The sweeper: `sweep_failed` in its log |
| `OwnFailures` | `delivery_not_sent` in the worker's log; workers that are killed or run out of memory |
| `NothingCanBeSent` | As for `OwnFailures`: the egress proxy or an encryption key |
| `DeadEvents` | Which endpoints fail. One customer's destination can be enough. Dead events can be replayed |
| `OldDataNotDeleted` | The sweeper: `purge_failed` in its log. At ERROR, its role lacks a right. Deliveries go on, but the disk fills |
| `NoWorkerConnected` | The worker's log: Redis unreachable, wrong password, or `worker_database_check_failed` |
| `AlertsUnavailable` | Prometheus: running, out of memory? Until then, no other alert is seen |
| `AddressUnreachable` | From outside: DNS, the provider's firewall, Nginx's log, the certificate |
| `CertificateExpiring` | `certificate renewal failed` in certbot's log; port 80 must be open |
| `BackupTooOld` | `backup_failed` or `backup_drill_failed` in the backup's log; access to the storage |
| `DiskAlmostFull` | Under 10% free: `df -h`, `docker system df`. PostgreSQL stops when it is full |
| `QueueUnreachable` | Redis: running, out of memory, password. Captures go on and wait in the outbox |
| `ProcessNotReporting` | `docker compose ps`: which process is down? Grafana names it, the email does not |
| `ProcessStuck` | The log of that process (Grafana names it): usually PostgreSQL is unreachable or a grant is missing |
| `DeliveryStateUnknown` | The monitor's log: `monitor_read_failed`. With SQLSTATE `57014`, its queries take over 5 s. The alerts on deliveries cannot fire meanwhile |
| `CapturesFailing` | **Webhooks are being refused.** The API's log, PostgreSQL, disk space |
| `CapturesSlow`, `DatabasePoolFull` | Slow statements or locks in PostgreSQL; `DB_POOL_SIZE` |

## Operations
- Structured JSON logs with correlation IDs; redact secrets and payloads.
- Prometheus metrics (T060, ADR-042): received events, attempts, successes/failures, delivery duration, pending/dead events, pending outbox (count and age of the oldest), outbox publish failures, active workers, expired leases.
- Avoid high-cardinality labels (event/customer/user IDs).
- Grafana dashboards for API health, ingestion, delivery, worker/queue, retry/dead-letter, and DB health.
- Alerts for dead-letter growth, backlog, repeated failures, expired leases, Redis outage, DB pool exhaustion, and ingestion latency.

### Limits of a customer
Every customer can send 10,000 webhooks and 50 MB a day (ADR-056). To give one customer other limits, run on the server, with their address and numbers:
```bash
docker compose exec postgres sh -c 'psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "
  UPDATE users SET daily_event_limit = 50000, daily_byte_limit = 250000000, updated_at = now()
  WHERE email = '"'customer@example.com'"'"'
```
It must print `UPDATE 1`, and applies to the next webhook. Write the email address in lower case, as it is stored. `NULL` goes back to the default. Before you raise limits, look at the free space: webhooks are kept for 30 days.

Counting starts at zero with the version that brings it (migration `0021`). An older version, also after a rollback, neither counts nor refuses.

## Backup, restore, retention
On a server, the `backup` service (ADR-049) stores an encrypted copy of the database every hour (`WG_BACKUP_INTERVAL_SECONDS`), and keeps all of the last day, 14 daily and 4 weekly ones. **A loss costs about an hour of webhooks and changes.**

- An hour after a start, and then every week, it restores the newest backup into a scratch database of its own, and logs `backup_drill_done` with the schema version and the number of users and events. It skips this, and reports a failure, if less than three times the size of the database is free. It also reads a part of the stored files back.
- `backup_failed` or `backup_drill_failed` in its log needs attention at once. After two missed backups the service shows as `unhealthy` in `docker compose ps`. Then comes the alert `BackupTooOld`.
- By hand, for example before a risky change: `docker compose exec backup sh /backup.sh once`. List them: `docker compose exec backup restic snapshots`.
- **On a database from before T065,** create the role by hand first, as in `infrastructure/postgres/init/02-backup-role.sh`.
- A migration that has to wait for a running backup gives up after 5 seconds; the old version keeps running. Deploy again when the backup is done.
- Changing `WG_BACKUP_PASSWORD` in `.env` alone locks the service out: use `restic key` first.

### Restoring after a loss
1. Set up a new server as above, but with the saved `.env`, and **stop before the last step: do not deploy yet.** Otherwise a backup of the new, empty database becomes the newest one.
2. Check out the commit that ran before, and put its images into `.env`.
3. `scripts/restore.sh` lists the backups; `scripts/restore.sh latest`, or an ID instead of `latest`, restores one. It refuses a database that is not empty, and restores everything or nothing.
4. Change DNS to the new server, then `scripts/deploy.sh`.

Events that were delivered after the backup was made are delivered again, with the same event ID.

If only the data is damaged: take a snapshot of the server at the provider, find the ID of a backup from before the damage (`scripts/restore.sh`), then `docker compose down`, `docker volume rm webhookguard_postgres-data`, `scripts/restore.sh <ID>` and `scripts/deploy.sh`. **The second command deletes the database for good.**

### Retention
Webhooks are deleted 30 days after they were received, with their attempts (`EVENT_RETENTION_DAYS`, ADR-050). The sweeper logs `events_deleted`. **Shortening the period deletes older webhooks within minutes to hours, and for good.** Migration `0017` stops captures while its index is built. So does `0020` (T056), which also stops deliveries and the dashboard's event pages: 11 seconds for a million webhooks on a development machine. Audit records are deleted after one year, API keys a year after they were revoked, and sessions a day after they expired. These periods are fixed in the database (ADR-051); the sweeper logs `old_records_deleted`. Deleted data stays in backups for about five weeks, and longer if versioning or object lock keeps old files at the provider.

## Clock synchronisation
Hosts running the API or the worker must keep their clocks synchronised (NTP). The worker's clock gives signed deliveries their timestamp (ADR-034): if it is wrong by more than the receivers' tolerance, they refuse those deliveries, which use up their attempts and end as `dead`. Stripe signature verification rejects timestamps more than 300 s from the API's clock, in either direction (ADR-021): endpoints that check Stripe signatures then refuse genuine events. Also, sessions, API key expiry and retry scheduling all depend on accurate time. Alert on clock skew.
