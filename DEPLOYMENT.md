# Backend: push, deploy and sync products

Placeholders to replace: `YOUR_VPS` (server IP), `api.example.com` (API domain),
`/srv/shop-backend` (install folder), `shop` (Linux user), `kiarie_db` (database).

Server steps assume Ubuntu with systemd and nginx. If your server already runs this project
differently, keep your existing service names and paths.

---

## 1. Push to GitHub safely

### What must never be committed

| File | Holds | Ignored by `.gitignore` |
|---|---|---|
| `.env`, `.env.prod` | all passwords and API keys | yes |
| `*-firebase-adminsdk-*.json`, `firebase-credentials.json` | Firebase private key | yes |
| `db.sqlite3`, `*.dump`, `*.sql` | customer data | yes |
| `logs/`, `var/` | payment logs, import/export files | yes |

`.env.example` **is** committed. It lists variable names only, so never put a real value in it.

### Check before every push

```bash
cd ~/Desktop/Kiarie/Kiarie/backend
git add -A

# 1. No secret files staged (should print nothing)
git diff --cached --name-only --diff-filter=ACMR |
  grep -E '(^|/)\.env($|\.)|adminsdk|firebase-credentials|\.sqlite3$|\.dump$|\.sql$|\.log$' |
  grep -v '\.env\.example'

# 2. No keys pasted into code (should print nothing)
git grep --cached -nIE 'AKIA[0-9A-Z]{16}|AIza[0-9A-Za-z_-]{30}|BEGIN (RSA )?PRIVATE KEY|sk-ant-[A-Za-z0-9_-]{20}'

git status          # read the file list
```

If anything shows up: `git restore --staged <file>`, then add it to `.gitignore`.

### Commit and push

```bash
git commit -m "Admin background import/export, auth and admin fixes, deployment guide"
git push origin main
```

Many files differ only in line endings (Windows/Linux), so the commit looks bigger than the real
change. `git diff --cached --ignore-space-at-eol --stat` shows the files with real edits.

### Firebase: what is secret

- **Service account JSON** (`...firebase-adminsdk...json`): secret. Gives full access to your project.
- **Web config** (`FIREBASE_API_KEY`, `APP_ID`, ...): sent to every browser by design. Keeping it in
  `.env` is tidy, but protect it with authorised domains and API key restrictions in the consoles.

### If a secret ever gets pushed

Removing the file in a new commit is **not enough**, because it stays in history. Revoke and replace the
key first (Firebase console → Project settings → Service accounts; AWS IAM; Daraja portal; Gmail app
passwords), then clean history if you want to.

Old commits contain `logs/mpesa.log`. A scan found no phone numbers or tokens in it.

---

## 2. Deploy to the VPS

### 2.1 First-time setup (skip if the server already runs the project)

```bash
ssh root@YOUR_VPS
apt update && apt install -y python3-venv python3-dev build-essential libpq-dev \
    postgresql redis-server nginx git certbot python3-certbot-nginx
adduser --disabled-password shop
mkdir -p /srv/shop-backend && chown shop: /srv/shop-backend

sudo -u postgres createuser --pwprompt shop
sudo -u postgres createdb -O shop kiarie_db

sudo -iu shop
git clone https://github.com/tricrck/shop-backend.git /srv/shop-backend
cd /srv/shop-backend
python3 -m venv venv
mkdir -p logs var            # logs/ is required, Django will not start without it
```

For a private repository, add a read-only deploy key in GitHub → Settings → Deploy keys.

### 2.2 Secrets (copied by hand, never through git)

From your **laptop**:

```bash
scp soundwaveaudio-741e9-firebase-adminsdk-fbsvc-26717ecd69.json shop@YOUR_VPS:/srv/shop-backend/
```

`scp` needs your SSH key in `/home/shop/.ssh/authorized_keys`. Keep that filename: `settings.py`
looks for it in the project folder.

On the **server**:

```bash
cd /srv/shop-backend
cp -n .env.example .env      # -n: never overwrites an existing .env
nano .env
chmod 600 .env *firebase-adminsdk*.json
```

`.env.example` lists the variables. Uncomment the ones you use. Production values that differ from
your laptop:

```ini
DEBUG=False
SECRET_KEY=<new one: python3 -c "import secrets;print(secrets.token_urlsafe(50))">
ALLOWED_HOSTS=api.example.com
CSRF_TRUSTED_ORIGINS=https://api.example.com
CORS_ALLOWED_ORIGINS=https://your-frontend.example.com
SITE_URL=https://your-frontend.example.com
DB_NAME=kiarie_db
DB_USER=shop
DB_PASSWORD=...
DB_HOST=127.0.0.1
REDIS_URL=redis://127.0.0.1:6379/6
CELERY_BROKER_URL=redis://127.0.0.1:6379/4
CELERY_RESULT_BACKEND=redis://127.0.0.1:6379/5
FIREBASE_CREDENTIALS_PATH=/srv/shop-backend/soundwaveaudio-741e9-firebase-adminsdk-fbsvc-26717ecd69.json
MPESA_ENVIRONMENT=production      # only with live Daraja keys
MPESA_CALLBACK_URL=https://api.example.com/api/payments/callback/
MPESA_TIMEOUT_URL=https://api.example.com/api/payments/timeout/
MPESA_WEBHOOK_SECRET=<long random string>
```

**S3:** static and media files go to `AWS_STORAGE_BUCKET_NAME`. If the server and your laptop use the
same bucket, uploads and `collectstatic` on your laptop affect the live site. Use a separate dev bucket.

### 2.3 Update an existing server (or finish a first install)

**Back up the database first:**

```bash
sudo -u postgres pg_dump -Fc kiarie_db > ~/kiarie_$(date +%F_%H%M).dump
```

Then, as `shop`:

```bash
cd /srv/shop-backend
git status                       # should be clean; investigate local edits before pulling
git pull origin main
source venv/bin/activate
pip install -r requirements.txt
python manage.py check --deploy
python manage.py migrate --plan  # read what will change
python manage.py migrate
python manage.py collectstatic --noinput
```

First install only: `python manage.py createsuperuser`.

### 2.4 Services (first time only)

`/etc/systemd/system/shop-web.service`:

```ini
[Unit]
Description=Shop API
After=network.target postgresql.service redis-server.service

[Service]
User=shop
WorkingDirectory=/srv/shop-backend
ExecStart=/srv/shop-backend/venv/bin/gunicorn backend.wsgi:application --bind 127.0.0.1:8000 --workers 3 --timeout 120
Restart=always

[Install]
WantedBy=multi-user.target
```

Create `shop-worker.service` and `shop-beat.service` the same way, changing `Description` and `ExecStart`:

```ini
# shop-worker
ExecStart=/srv/shop-backend/venv/bin/celery -A backend worker -l info -Q celery,orders,customers,payments,inventory,products,notifications,chatbot

# shop-beat  (run exactly one)
ExecStart=/srv/shop-backend/venv/bin/celery -A backend beat -l info
```

The web service and worker must run on the same machine as the same user: they share the
import/export files in `var/`.

`/etc/nginx/sites-available/shop`:

```nginx
server {
    server_name api.example.com;
    client_max_body_size 30m;               # import uploads are up to 25 MB

    location / {
        proxy_pass http://127.0.0.1:8000;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
    }
}
```

```bash
ln -s /etc/nginx/sites-available/shop /etc/nginx/sites-enabled/
systemctl daemon-reload
systemctl enable --now shop-web shop-worker shop-beat
nginx -t && systemctl reload nginx
certbot --nginx -d api.example.com
```

Also in Firebase console → Authentication → Settings → Authorised domains, add your frontend domain.

### 2.5 After every update

```bash
sudo systemctl restart shop-web shop-worker shop-beat
systemctl is-active shop-web shop-worker shop-beat
journalctl -u shop-web -u shop-worker -n 50 --no-pager
```

---

## 3. Match products with the ones already on the server

Products are matched by **SKU** (categories and brands by **slug**). A matching row updates the
record, a new one creates it. Nothing is deleted.

1. **Deploy the code and back up the server database** (section 2.3).
2. **Export products as CSV from both sides** (admin → Products → Export, all columns):
   save them as `local.csv` and `server.csv`.
3. **Compare on your laptop:**

   ```bash
   python scripts/compare_products.py local.csv server.csv
   ```

   It writes to `var/product_sync/`:
   - `new_products.csv`: products the server does not have.
   - `update_products.csv`: products it already has, limited to the columns in `UPDATE_COLUMNS`
     at the top of the script. Price and stock are left out so live values are not overwritten.

4. **Fix "same name, different SKU"** before importing, or those become duplicates. Change the SKU on
   one side, export again and re-run. Products renamed on one side are not detected, so skim the
   "only local" count too.
5. **On the server, import in this order**, keeping "Dry run first" ticked:
   1. Categories (export local → import on server; parents before children)
   2. Brands
   3. `update_products.csv`, with "Don't download images" ticked
   4. `new_products.csv`

   Check the dry run's created/updated counts against the script's numbers before confirming.
   Choose "All or nothing" if you want any error to cancel the whole file.
6. **Review `new_products.csv` before step 5.4.** It carries local price and stock; stock should match
   what you really have. Images are downloaded from the URLs in the file, so those must be reachable
   from the server.

### Undo a bad import

```bash
sudo systemctl stop shop-web shop-worker shop-beat
sudo -u postgres pg_restore --clean --if-exists -d kiarie_db ~/kiarie_YYYY-MM-DD_HHMM.dump
sudo systemctl start shop-web shop-worker shop-beat
```

This also discards orders placed after the backup, so import during a quiet period and check at once.

---

## Troubleshooting

| Symptom | Likely cause |
|---|---|
| Export/import stays "Queued" | worker not running, or not listening on the `products` queue |
| `FileNotFoundError: logs/mpesa.log` | run `mkdir -p logs` |
| `Bad Request (400)` | domain missing from `ALLOWED_HOSTS` |
| CSRF error on admin login | domain missing from `CSRF_TRUSTED_ORIGINS` (with `https://`) |
| Redirect loop | nginx not sending `X-Forwarded-Proto` |
| Admin has no styling | run `collectstatic`; check AWS keys and bucket |
| Google sign-in returns 401 | Firebase JSON missing or unreadable by `shop` |
