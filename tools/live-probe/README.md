# LIVE environment probe (setup-probe.php)

[Guide](../../doc/lt/README.md) · [Environments and deploy](../../doc/lt/09-aplinkos.md) · [Settings](../../doc/lt/03-nustatymai.md) (Lithuanian)

`setup-probe.php` is one PHP file you upload to a LIVE server for a short time. It works out which values to write into setup's `env/common.env`, `env/prod.env`, `config/php`, `config/mysql` and the project `Dockerfile` so that the setup environment matches LIVE. The report can be handed to an LLM: it holds the risks and an instruction for preparing the project's environment repository.

It runs on PHP 5.6–8.5: PrestaShop 1.6–9 and generic PHP applications (Laravel, Symfony, composer, WordPress) on shared hosting, DirectAdmin, cPanel or a VPS with Apache, LiteSpeed or nginx + PHP-FPM.

## 0. Removal is part of the job

The job is not done until the probe is deleted from the server and its address is checked to return 404. Every forgotten diagnostics file (`phpinfo.php`, `i.php`…) was "temporary" once.

Three independent layers protect the probe, but none of them replaces removal:

1. **Token** – compared with `hash_equals`; there is no default. With an empty token or one shorter than 24 characters the probe does not work.
2. **IP list** – `REMOTE_ADDR` only. `X-Forwarded-For` is not used: the client controls it.
3. **Expiry** – 7 days at most. After it even a correct token gets no data (only `?action=delete`).

Every output reminds you to remove it.

## 1. Preparation

Copy both files into a directory of their own, e.g. `_setup-probe/`:

```text
_setup-probe/
├── setup-probe.php
└── .htaccess
```

Do not upload `README.md`. Do not rename the file: `.htaccess` allows `setup-probe.php` only.

Fill in three constants at the top of `setup-probe.php`. While any of them is empty, the probe answers HTTP with `403 probe not configured`:

```php
define('PROBE_TOKEN', 'your-generated-token');
define('PROBE_ALLOWED_IPS', '203.0.113.10');
define('PROBE_EXPIRES', '2026-10-12 18:00');
```

```bash
python3 -c "import secrets; print(secrets.token_urlsafe(32))"   # token
curl -s https://ifconfig.me                                      # your public IP
date -u -d '+1 day' '+%Y-%m-%d %H:%M'                            # expiry in UTC
```

- `PROBE_ALLOWED_IPS` – several addresses separated by commas. Check your IP every time.
- `PROBE_EXPIRES` – UTC time `YYYY-MM-DD HH:MM`, at most 7 days ahead. A few hours are enough.
- Keep the token separately (in a password manager), not next to the file and not in Git.

Optional constants:

| Constant | When it is needed |
| --- | --- |
| `PROBE_ROOT` | The application is not in the directory above the probe. Default: the directory above `_setup-probe/`. |
| `PROBE_APP_CONFIG` | A generic application whose database settings the probe does not find by itself (`.env`, `wp-config.php`, `config/db.php` with `define()`). A path from the application root. |

PrestaShop database settings are read from `app/config/parameters.php` (1.7+) or `config/settings.inc.php` (1.6), Laravel/Symfony ones from `.env` (`DB_*` or `DATABASE_URL`).

## 2. Upload

Upload the `_setup-probe/` directory into the application root (for PrestaShop, where `index.php` and `config/` are). Upload `.htaccess` too: FTP clients often hide files that start with a dot. Without it Apache may list the directory.

nginx does not read `.htaccess`: there only the token, the IP list and the expiry protect the probe, so keep it on the server as briefly as you can.

## 3. Result

The request must come from an allowed IP. Send the token in a header so it stays out of the server logs:

```bash
TOKEN='your-generated-token'
URL='https://shop.example/_setup-probe/setup-probe.php'
curl -s -H "X-Probe-Token: $TOKEN" "$URL?format=md"   -o live-probe.md
curl -s -H "X-Probe-Token: $TOKEN" "$URL?format=env"  -o live-probe.env
curl -s -H "X-Probe-Token: $TOKEN" "$URL?format=json" -o live-probe.json
```

`?token=…` works in a browser too (the default format is `md`). Call it over HTTPS only: over HTTP the token travels in plain text (the report marks that as a risk).

| Format | What it holds |
| --- | --- |
| `md` | A report for a person and an LLM: summary, env block, drop-in files, Dockerfile, after-import SQL drafts, crontab, a table registry draft, details, risks and the section "Instructions for an LLM". |
| `env` | A block ready for review: `env/common.env`, `env/prod.env.example`, the key names of `env/local.env`, the list of secret values (names only), `config/php/20-live.ini`, `config/mysql/20-live.cnf` (or `config/mariadb/`), `app/Dockerfile`. Every line has a comment: the LIVE value and its source, `GUESS` – an estimate, `HINT` – a decision for you. |
| `json` | Everything for a machine: `_meta` (probe version, `collected_at`, `expires_at`, guarantees, notes), PHP, extensions, web server, database, PrestaShop, server, cron, `setup` (the plan) and `risks`. |

## 4. Over SSH (no token)

With SSH you do not need to upload the probe into the web directory. From the command line the token, IP and expiry are not checked:

```bash
php setup-probe.php --format=md --root=/home/user/domains/shop.example/public_html > live-probe.md
php setup-probe.php --format=env --root=… --config=.env
```

The CLI shows command-line PHP: `memory_limit`, `max_execution_time`, the web server and HTTPS may differ from the site. The probe marks that and takes those limits from the root `.htaccess` (`php_value`) and `.user.ini` when they exist. One run over HTTP is the most accurate.

## 5. Removal

```bash
curl -s -H "X-Probe-Token: $TOKEN" "$URL?action=delete"
curl -s -o /dev/null -w '%{http_code}\n' "$URL"   # must be 404
```

`?action=delete` works after the expiry too (the token and IP are still checked). When the directory holds only the probe's files, the whole directory is deleted; when it holds other files or is the application root, only `setup-probe.php`. If the server does not allow deleting, delete the directory over FTP/SSH. Delete your local copies that hold the token too.

## What the probe collects

- **PHP:** version, SAPI, every `ini` value setup manages (limits, `max_input_vars`, OPcache, `realpath_cache_*`, sessions, `serialize_precision`…), loaded extensions compared with setup's CORE image for that PHP branch, `disable_functions`, `open_basedir`.
- **Web server:** `SERVER_SOFTWARE`, the PHP handler, Apache modules (with `mod_php`), LiteSpeed, HTTPS, proxy/CDN hints, document root, `.htaccess` (size, `php_value`, directives setup's Apache has no module for), `.user.ini`, the hosting panel.
- **Database:** MySQL or MariaDB and the exact version, `sql_mode`, character sets, time zone, `innodb_buffer_pool_size`, `max_allowed_packet`, `lower_case_table_names` and more, table count and size, the 20 largest tables (approximate rows from `information_schema`), engines, prefix, view/trigger/routine/event `DEFINER`, other visible schemas.
- **PrestaShop:** version, multistore shops and domains, SSL, debug, cache, whether the keys **exist** (not their values), modules (version, active), override files, themes, mail (without the password), cron modules, CDN (media servers).
- **Server:** OS, time zone, locale, disk space, the size of `img/`, `var/cache`, `upload/` and other directories (the scan is time-limited), RAM and CPU from `/proc`, Redis/Memcached extensions and whether `127.0.0.1` answers (a TCP connection only), `crontab -l` (when `exec` is allowed).
- **Generic applications:** Laravel, Symfony, WordPress, Akeneo, `composer.json` (`php`, `ext-*`, `config.platform`), `.env` names (`APP_ENVIRONMENT` candidates).

## What the probe does not do

- It does not boot PrestaShop or another application's core: it reads the configuration itself and connects to the database with PDO or mysqli.
- It runs no writing query: every query goes through one function that lets a single `SELECT` or `SHOW` through. No `COUNT(*)` on data tables.
- It takes no personal data: no customers, orders, address rows or e-mail addresses (in the crontab they are replaced with `[email]`).
- It prints no secret values: database password and user, PS keys, SMTP password, tokens. A last filter removes them from any output.

## Using the result

1. Read section 4 (risks) of `live-probe.md` and the `env` block.
2. Hand `live-probe.md` to an LLM together with the project's environment repository (`app/`). The section "Instructions for an LLM" describes setup's rules and commands.
3. Copy the secret values (PS keys, database password) yourself from the LIVE configuration file: locally into `env/local.env`, for servers into the Bitbucket Deployment variables ([deploy](../../doc/lt/09-aplinkos.md#deployment-variables)).
4. Check: `make check`, `make setup`, `make db-import file=…` ([database chapter](../../doc/lt/07-duomenu-baze.md#d-live-dumpo-užkėlimas)).

`GUESS` lines (container limits, `APP_UID`) are estimates: choose them for the target server. On shared LIVE hosting `innodb_buffer_pool_size` serves the whole server, so `DATABASE_BUFFER_POOL` is suggested from the database size.

## Tests

```bash
python3 -m unittest discover -s tests -p test_live_probe.py
SETUP_PROBE_PHP56=1 python3 -m unittest discover -s tests -p test_live_probe.py   # also php -l with php:5.6-cli
```

The tests run the probe with the machine's PHP on PS 8, PS 1.6 and Laravel fixtures (no database reachable), check the HTTP gates through `php -S`, that no secret value leaks, and that the setup tables written into the probe match `compatibility.json`, `php.ini`, the Dockerfiles and the PS table registry. When you change those setup files, update the probe's `sp_setup_data()` function too.
