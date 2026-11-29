# Rakhza on the VPS

Domain: **rakhza.digital**  
Staging: **staging.rakhza.digital**  
VPS: **2.25.6.85**  
SSH: **root@2.25.6.85 port 2222** (home WiFi blocks outbound 22)

## DNS (at your domain registrar)

| Type | Name | Value |
|---|---|---|
| A | `@` | `2.25.6.85` |
| A | `www` | `2.25.6.85` |
| A | `staging` | `2.25.6.85` |

Wait until `ping rakhza.digital` hits that IP before bringing Caddy up, or certificates will fail.

## First boot (Ubuntu)

```sh
sudo apt-get update
sudo apt-get install -y ca-certificates curl git
curl -fsSL https://get.docker.com | sudo sh
sudo usermod -aG docker "$USER"
# log out and back in
git clone <this-repo> rakhza && cd rakhza/app
python3 scripts/vault.py unlock
docker compose --env-file .env.prod up -d --build
```

Health:

- https://staging.rakhza.digital/login
- https://rakhza.digital/login

CI/CD: test on staging, then press **Deploy production**. See `docs/CICD.md`.

## Data from Neon

```sh
pg_dump "$NEON_URL" --no-owner --format=custom -f neon.dump
docker compose --env-file .env.prod exec -T db pg_restore -U rakhza -d rakhza --no-owner < neon.dump
```

Restore into staging first (`-d rakhza_staging`) and click through signup, stock, and a test pay. Then restore production.

Keep Render up for 48 hours. Then turn it off.

## JazzCash

A JazzCash **Business** account is a wallet that receives TIDs. That is what the Upgrade page uses today.

Automatic Pay Now needs JazzCash **Payment Gateway** credentials (Merchant ID like `MC…`, password, integrity salt). Those are a different product. Sandbox for that gateway is often down. If you have live merchant keys, we test a Rs 1 payment on live with logging. If you only have the business wallet, shops keep sending Rs 299 and pasting the TID; you approve in Rakhza office.

## Play Store

See `docs/PLAY-STORE.md`. Android shops can already install from Chrome. A Play listing is a wrapper around https://rakhza.digital, not a second app.

## Backups

The `backup` container dumps both databases once on start, then every night at 03:00 PKT:
`/opt/rakhza/backups/rakhza-YYYY-MM-DD.dump` and `rakhza_staging-YYYY-MM-DD.dump`.
14 days are kept; older files are deleted. A failed dump never replaces a good file.

```sh
ls -lh /opt/rakhza/backups                                   # what exists
docker compose --env-file .env.prod logs --tail 20 backup    # last runs
docker compose --env-file .env.prod run --rm backup once     # back up right now
```

Restore (example: staging from a given day; stop the web service first):

```sh
cd /opt/rakhza
docker compose --env-file .env.prod stop web_staging sweep_staging
docker compose --env-file .env.prod exec -T db pg_restore -U rakhza -d rakhza_staging --clean --if-exists --no-owner < backups/rakhza_staging-2026-11-29.dump
docker compose --env-file .env.prod up -d web_staging sweep_staging
```

These files live on the same server. Copy them off it now and then (from your PC):

```powershell
scp -P 2222 "root@2.25.6.85:/opt/rakhza/backups/rakhza-*.dump" D:\rakhza-backups\
```

## Server hardening (done 29 Nov 2026)

SSH keys only (`/etc/ssh/sshd_config.d/00-rakhza-hardening.conf`), root by key only, port 2222 via
`/etc/systemd/system/ssh.socket.d/ports.conf`, ufw allows 22/2222/80/443, fail2ban on sshd, unattended-upgrades on.
