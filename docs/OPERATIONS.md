# Operations

Commands use `docker compose`. With Podman, write `podman compose`.

Use Docker, or Podman as root, on the server. Rootless Podman hides the visitors' addresses, so all of them
would share one sign-in limit.

## First deployment

You need a VPS with Ubuntu or Debian (2 CPUs and 4 GB memory are enough to start), a domain that points to
it, an SMTP account that can send from your domain, and an Anthropic API key.

```sh
curl -fsSL https://get.docker.com | sh     # installs Docker
ufw allow OpenSSH && ufw allow 80 && ufw allow 443 && ufw enable
git clone <your repository> && cd <repository>
deploy/setup.sh                            # asks for the settings, creates passwords
deploy/deploy.sh --monitoring              # builds, migrates and starts everything
```

Caddy gets the HTTPS certificate by itself. Then sign up on your own site as the first test.

On a server with 4 GB memory, set lower database memory for the deploy command, for example
`DB_SHARED_BUFFERS=256MB DB_CACHE_SIZE=1GB API_PROCESSES=2 deploy/deploy.sh`.

## Images built by GitHub

After every change on `main`, GitHub checks the code, builds the image and publishes it. A small server can use that
image, so that it does not have to build one itself:

```sh
echo <token with read:packages> | docker login ghcr.io -u <GitHub user> --password-stdin   # once
IMAGE=ghcr.io/<owner>/<repository>:sha-<first 7 characters of the commit> deploy/deploy.sh --monitoring
```

## Updating and undoing

`git pull && deploy/deploy.sh` makes a backup, builds, migrates and restarts. To undo a version, check out
the earlier commit and run `deploy/deploy.sh` again. Migrations should only add things, so that the
earlier version still works; remove old columns one release later.

## Backups

A dump is made every day in `deploy/backups` and kept for 14 days. **It is on the same server, so copy it
elsewhere too**, for example with a daily `rclone copy deploy/backups remote:backups`. Dumps hold customer
data: encrypt the remote copy. Keep a copy of `deploy/secrets` in your password manager.

`deploy/restore.sh deploy/backups/<file>` replaces all data. Practise it before you need it.

## Looking after it

| Task | Command |
|---|---|
| Totals and AI cost | `docker compose exec worker platform-admin status` |
| Change a plan | `docker compose exec worker platform-admin set-plan <organization id> team` |
| Block a user | `docker compose exec worker platform-admin disable-user <email>` |
| Errors | `docker compose logs api worker \| grep '"level": "error"'` |
| Follow one request | `docker compose logs api \| grep <x-request-id>` |
| Dashboard and alerts | see Monitoring below |

## Monitoring

`deploy/deploy.sh --monitoring` also starts Prometheus, Grafana and Alertmanager. They listen only on the server
itself, so open them through an SSH tunnel:

```sh
ssh -L 3000:127.0.0.1:3000 -L 9090:127.0.0.1:9090 <server>
```

- **Dashboard:** http://127.0.0.1:3000, user `admin`, password in `deploy/secrets/grafana_password`. It shows errors,
  response times, slow routes, jobs, AI calls and cost, the database, the server and the last backup.
- **Warnings by email:** Alertmanager writes to the address in `deploy/secrets/alert_email`, again every 12 hours
  while a problem lasts, and once when it is over. The rules are in `deploy/monitoring/alerts.yml`.
- **A dead server cannot report itself.** Add a check from outside, such as a free uptime service that opens
  `https://<your domain>/login` every few minutes.

Test the emails once after the first deployment, and look for a message named `Test`:

```sh
docker compose exec alertmanager amtool alert add Test --alertmanager.url=http://127.0.0.1:9093
```

## When something is wrong

- **`JobsWaiting`**: the worker is behind. Check its log, then raise `WORKER_SLOTS` or run a second worker.
- **`JobsFailed`**: `SELECT kind, last_error, attempts FROM jobs WHERE failed_at IS NOT NULL`. After a fix,
  run `UPDATE jobs SET failed_at = NULL, attempts = 0, run_at = now() WHERE failed_at IS NOT NULL`.
- **AI is paused**: the monthly limit is reached. Raise it in `deploy/secrets/ai_monthly_limit_usd`.
- **A secret leaked**: replace its file and run `deploy/deploy.sh`. A database password must also be changed
  in Postgres with `ALTER ROLE`.
