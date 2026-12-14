# Livat Hammersmith Website Scraping and AI-Powered Search

A local, free, database-free project that scrapes the Livat Hammersmith website,
cleans the content into CSV files, and serves a Streamlit search app with normal,
fuzzy (RapidFuzz / TF-IDF) and meaning-based ("Smart") search.
The data refreshes itself **every 5 hours** through Windows Task Scheduler.
**Redis** is the project's only cache (no other active caching system).

## 1. Architecture

```
Livat website  (address set in config.py / LIVAT_SITE_URL)
   |  Requests + BeautifulSoup   (scrape.py)               <- primary scraper, discovers pages itself
   |  Playwright (optional)      (scrape_with_browser.py)  <- reads JavaScript listings + restaurant text
   v
prepare_search_data.py   combine pages, drop duplicates
merge_browser_data.py    use Playwright text only if valid AND better
clean_browser_data.py    remove expired promotions, flag weak pages
   v
complete crawl? -> validate -> back up -> atomic swap -> clear old Redis keys   (refresh_pipeline.py)
   v
livli_search_data_clean.csv  ---->  Redis cache  ---->  app.py (Streamlit)
                                    CSV rows, search records, click counts, AI embeddings
```

| File | Purpose |
|---|---|
| `app.py` | Streamlit app with the existing Shops search and a separate detailed Business Search |
| `scrape.py`, `scrape_with_browser.py`, `prepare_search_data.py` | Scrapers. `scrape.py` records which pages were found, downloaded and failed |
| `clean_browser_data.py` | Existing cleaner, callable as `run(input, output)` |
| `refresh_pipeline.py` | One command that runs the whole refresh safely |
| `merge_browser_data.py` | Rules for when Playwright text beats Requests text |
| **`redis_cache.py`** | The Redis cache layer (never crashes the app if Redis is down) |
| `cache_manager.py` | Atomic file writes, lock file, embeddings in Redis, AI-model holder, TF-IDF cache |
| `config.py` | All paths, TTLs, thresholds, site URL and switches in one place |
| `run_refresh.bat` | What Task Scheduler runs |
| `tests/` | Offline tests (`unittest`): fake website on localhost + fake Redis |
| `search_logs/` | `events.jsonl`, `refresh.log`, `refresh_status.json`, `scheduler_run.log` |
| `backups/` | The last 5 known-good datasets (created automatically) |
| `.ai_cache/` | Legacy embeddings, imported into Redis once; nothing new is written there |
| `legacy_archive/` | Legacy files moved here in 2026 (see section 13) |

## 2. Installation (Windows)

Use Python 3.10 or newer.

```bat
cd path\to\ai_ml_search
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
```

Then install and start Redis (section 6). Optional Playwright step (JavaScript pages):

```bat
python -m playwright install chromium
```

Without Playwright the refresh still works with Requests data only. Turn it off with
`set LIVAT_BROWSER_SCRAPING=0`.

## 3. Running

### 3.1 Run the scraper directly (advanced use)

```bat
python scrape.py
```

This writes the raw CSVs (`livli_pages.csv`, `livli_restaurant_pages.csv`,
`livli_shop_pages.csv`) in the project folder. It does not run the safety checks
of the pipeline, and it overwrites the live raw CSVs if it finds nothing. The
scheduled refresh always uses the pipeline (`refresh_pipeline.py`) instead.

### 3.2 Run the refresh pipeline (normal path)

```bat
python refresh_pipeline.py                REM normal refresh
python refresh_pipeline.py --dry-run      REM crawl + validate, publish nothing
python refresh_pipeline.py --no-browser   REM skip Playwright this time
python refresh_pipeline.py --force        REM publish even if the page count shrank a lot
python refresh_pipeline.py --allow-partial REM publish even though some downloads failed (deletes nothing)
```

Exit codes: `0` success or no change, `1` failed (old data kept), `2` another refresh was
running, `3` crawl incomplete (old data kept).

### 3.3 Start the Streamlit app

```bat
streamlit run app.py
```

Use the header search for the existing Shops results. The separate **Detailed Business
Search** form on the home page uses the same search ranking but displays available
business details. Category searches also include matching businesses from the existing
directory category metadata. Verified browser-page text is kept separately from search
text so metadata enrichment does not affect the existing Shops ranking. Missing fields
are hidden, and obvious placeholder pages are excluded from detailed business results.

The sidebar shows a small system status panel: page rows, Redis health/key count and the
AI model state.

### 3.4 Run the tests

```bat
pip install -r requirements-dev.txt
python -m unittest discover -s tests -t . -v
```

Optional: also run the Redis tests against a real Redis server:

```bat
set LIVAT_TEST_REDIS_URL=redis://127.0.0.1:6379/15
python -m unittest tests.test_redis_cache -v
```

| Area | Command |
|---|---|
| Crawl tracking, partial failures, deleted / changed pages | `python -m unittest tests.test_crawl_completeness -v` |
| New-page discovery, JSON and JavaScript listings, site URL setting | `python -m unittest tests.test_discovery -v` |
| Redis layer (expiry, invalidation, outage) | `python -m unittest tests.test_redis_cache -v` |
| Changed CSV -> cache -> search, Smart Search embeddings, pipeline -> app | `python -m unittest tests.test_app_redis -v` |
| App helpers (system status, recent searches) | `python -m unittest tests.test_app_ux -v` |
| scraper unit tests (retries, unchanged-output detection) | `python -m unittest tests.test_scrape -v` |
| Failed refresh / rollback | `python -m unittest tests.test_rollback -v` |
| `run_refresh.bat` (text checks only) | `python -m unittest tests.test_run_refresh_bat -v` |
| CSV validation, Playwright merge rules, pipeline, regression of the app | `python -m unittest tests.test_validation tests.test_merge_browser tests.test_pipeline tests.test_app_and_regression tests.test_cache_manager tests.test_local_site_integration` |

Manual checks: in the app try `costa` (normal), `cosat cofee` (fuzzy),
`where can I buy trainers` (meaning). For evaluation, first generate the sample
queries (`python evaluate_search.py`, writes `search_evaluation.csv`), then run
`python run_evaluation.py` (writes `evaluation_results.csv`; it evaluates the
cleaned file `livli_search_data_clean.csv`, the same file the app reads).
Turn Wi-Fi off, run `python refresh_pipeline.py`, `echo %ERRORLEVEL%` (expect `3`)
and confirm the app still works.

## 4. How the data stays safe

Nothing touches the live CSVs until every step has passed.

1. Scrapers write into a temporary folder `.refresh_staging/`.
2. **The crawl must be complete** (see section 5).
3. The new dataset is validated: required columns, at least 10 rows, not below 60% of the
   previous row count, no duplicate or empty URLs, only the configured site's domain,
   at least 50% of pages with real content.
4. The live files are copied to `backups/<timestamp>/`.
5. Files are swapped in with `os.replace` (atomic, retried if Windows reports the file busy).
   `livli_search_data_clean.csv`, the file the app reads, goes in last. If any swap fails,
   **every file is restored from the backup** (files that did not exist before are removed
   again), so the app never sees a mixture of old and new files.
6. Only after that are the outdated Redis keys deleted. If the cleanup of old backups fails,
   the refresh still counts as published.
7. If content is byte-identical to the live data, nothing is replaced.

### Complete crawl: how deletions are protected

`scrape.py` records every page it discovers and what happened to it. A crawl is **complete** only if
every listing page (home, restaurants, shops) was read and every discovered page downloaded.

| Outcome | Meaning | Effect |
|---|---|---|
| downloaded | page is fine | published |
| HTTP 404 / 410 | the server says the page does not exist ("gone") | page is left out; crawl still complete |
| timeout, dropped connection, HTTP 5xx / 429 / 403 ... | temporary or unknown problem | **crawl incomplete: nothing is published, exit code 3** |
| listing page unreadable | we cannot know which pages exist | crawl incomplete |
| restaurant or shop listing suddenly shows 0 pages although pages were published before | likely JavaScript or a partly-down site | crawl incomplete |

So a temporary network problem can never delete a page, and a half-finished dataset is never published.
Pages are removed only after a complete crawl, and the log and `refresh_status.json` list how many
pages were added, removed and changed. The next run (5 hours later) simply tries again.

If one page fails for days and blocks all updates, run `python refresh_pipeline.py --allow-partial`:
it publishes new and changed pages, keeps every existing page (even ones that look deleted),
and records the result as `partial`. Leave it off for normal scheduled runs.

**Playwright restaurant rules.** Requests is always the baseline. Browser text replaces Requests text
only if it is valid (HTTP 2xx, not an error page, at least 50 characters) **and** better (see
`merge_browser_data.py`). If Playwright fails or is missing, Requests data is used.

## 5. Finding new restaurants and shops automatically

- Restaurant and shop pages are **discovered**, not listed by hand. `scrape.py` reads the
  `/eat-and-drink` and `/shops` listing pages and collects links from normal `<a>` tags **and** from
  addresses hidden inside embedded JSON (the data blob some JavaScript sites put in the page).
- If Playwright is installed, the two listing pages are **also** opened in a headless browser
  (scrolling and clicking "Load more" a few times) and the links found there are added. This covers listings
  built by JavaScript. Without Playwright the static HTML is used as before.
- The Playwright restaurant step now scrapes every **discovered** restaurant. The four names in
  `scrape_with_browser.py` are only a default for running that script by itself.
- Where the listings live is in `config.py` (`RESTAURANTS_SECTION`, `SHOPS_SECTION`).
- The browser steps have a time limit (`LIVAT_BROWSER_BUDGET`, default 600 s); when it is used up the
  rest is skipped and Requests data is used.

## 6. Redis caching

### What it caches (all keys start with `livat:`)

| Key | Content | Expires |
|---|---|---|
| `data:sig:<modified-time>:<size>` | cleaned CSV rows | 30 min (`LIVAT_CSV_TTL`) |
| `data:last_good` | last CSV that loaded fine (fallback if the CSV cannot be read) | 7 days |
| `records:<hash>` | search records for the browser search box | 30 min |
| `clicks` | click counts for "popular" suggestions | 60 s |
| `emb:<model>:<hash>` | AI embeddings, plus `emb:index:<model>` to remove old sets | 30 days |

The loaded AI model itself cannot be stored in Redis, so it stays in memory (`cache_manager.process_state()`).
The TF-IDF index is also kept in memory while the page text is unchanged (so repeated Smart searches do not
recompute it). No other cache is used.

### Why changed content can never be served from old cache

- The CSV key contains the file's modified time and size. When the pipeline swaps in a new CSV, the app asks
  for a **new key** and reads the new file immediately. No restart is needed.
- After each successful refresh the pipeline also **deletes** the outdated data, records and click keys, and
  logs the per-pattern removal counts (`Redis: removed N outdated cache key(s): {...}`). They are also stored
  in `refresh_status.json` as `redis_keys_removed` and `redis_invalidation`. (It is a separate program from
  the app, which is exactly why a shared Redis helps.)
- Search records are keyed by a hash of their content, embeddings by a hash of the page text.
- If the CSV cannot be read, the app uses `data:last_good`.
- An already-open browser tab shows new data on its next interaction or reload.

### Embeddings (Smart Search)

- Same page text -> same hash -> the stored vectors are loaded from Redis, with no AI work, even after a restart.
- Changed text -> new hash -> the app marks semantic search "not ready" and rebuilds in the background,
  **reusing the already-loaded model**. Old vectors are never used with new pages. Meanwhile results use
  TF-IDF + fuzzy matching and upgrade automatically.
- Your existing `.ai_cache/*.npy` file is read once and copied into Redis (and left untouched).
- Damaged or wrong-sized values are rebuilt. Only the 3 newest sets per model are kept.

### If Redis is not running

The app and the pipeline **keep working**: the app reads the CSV directly, Smart Search recomputes embeddings
when the app starts, and one warning is logged. A dead Redis is not retried more often than every 30 s
(`LIVAT_REDIS_RETRY`), so it never slows the app. To switch Redis off on purpose: `set LIVAT_REDIS=0`.

### Installing Redis on Windows (free options)

Redis has no official Windows build. **The option that needs no install is WSL 2**:
`wsl --install`, then in Ubuntu `sudo apt install redis-server` and `sudo service redis-server start`.
The official Redis for Linux; Windows reaches it on `127.0.0.1:6379`. Other options:
Redis for Windows by tporadowski (open source MSI installer on GitHub, Redis 5.x, runs as a Windows service),
or Memurai Developer edition (Redis-compatible). Docker also works but is not required.
(Note: these options could not be tested in the environment this README was written in;
the offline test suite covers the Redis logic with fakeredis.)

Keep Redis listening on `127.0.0.1` only (the default), and install the Python client
(already in `requirements.txt`: `redis`). The default address is `redis://127.0.0.1:6379/0`;
change it with `LIVAT_REDIS_URL` (a password can be part of the URL, it is hidden in logs).
The cached data is small (well under 1 MB), so no Redis memory settings are needed.

Check your setup:

```bat
python redis_cache.py --check    REM can we connect? write/read test, number of keys
python redis_cache.py --clear    REM delete every livat:* key (safe: it is only a cache)
```

The Task Scheduler job and the Streamlit app must use the **same** Redis address, so set
`LIVAT_REDIS_URL` as a user environment variable (`setx`) if you change it. Redis should start
with Windows (a service, or WSL started at login).

## 7. Automatic refresh every 5 hours (Windows Task Scheduler)

### `run_refresh.bat` does this

1. changes into its own folder (so "Start in" does not matter);
2. uses `.venv\Scripts\python.exe` if it exists, otherwise `python` from PATH;
3. runs `refresh_pipeline.py` and passes along any options you give it;
4. appends everything it prints to `search_logs\scheduler_run.log` with START and END lines;
5. ends with the same exit code as the pipeline, which Task Scheduler shows as **Last Run Result**.

### Graphical steps (recommended)

1. Open **Task Scheduler** -> **Create Task...** (not "Basic Task").
2. **General**: name `Livat Search Refresh`. Choose *Run whether user is logged on or not* (enter your Windows password).
   Run it as the same Windows user that created the `.venv` and installed Playwright.
3. **Triggers** -> New: **One time**, start today at e.g. `00:00`. Tick **Repeat task every** and **type** `5 hours`
   (the drop-down offers only shorter times; typing works), for a duration of **Indefinitely**. Tick *Enabled*.
   (A *Daily* trigger can restart the pattern at midnight, giving one shorter gap; *One time* gives exactly 5 hours.)
4. **Actions** -> New: *Start a program*
   - Program/script: `C:\full\path\to\ai_ml_search\run_refresh.bat`
   - **Start in:** `C:\full\path\to\ai_ml_search`
5. **Conditions**: untick *Start only if the computer is on AC power* (laptops); tick *Start only if the following network
   connection is available: Any connection*; optionally tick *Wake the computer to run this task*.
6. **Settings**: tick *Run task as soon as possible after a scheduled start is missed*; tick *If the task fails, restart every
   10 minutes* (up to 3 times); tick *Stop the task if it runs longer than* **1 hour** (the pipeline itself keeps the browser
   steps to 10 minutes); *If the task is already running:* **Do not start a new instance**.
7. OK. Right-click the task -> **Run**, then check the logs (section 8).

Command-line alternative (open the task afterwards and confirm the trigger says it repeats every 5 hours,
and set the options of step 6):

```bat
schtasks /Create /TN "Livat Search Refresh" /TR "\"C:\full\path\to\ai_ml_search\run_refresh.bat\"" /SC HOURLY /MO 5 /ST 00:00 /F
```

### Overlap protection

Two layers: the scheduler setting *Do not start a new instance*, and a lock file (`.refresh.lock`). A lock older than 2 hours is
treated as left over from a crash and replaced.

### Sleep and shutdown limits (important)

- Task Scheduler only runs tasks while the computer is **on**. A sleeping, hibernating or shut-down PC runs nothing.
- *Wake the computer* can wake a sleeping PC (wake timers must be enabled in Power Options), never a PC that is shut down.
- With *Run as soon as possible after a missed start*, the missed refresh runs shortly after the PC comes back.
- While the PC is off, the app keeps serving the last valid data.
- The app must be running to be visited; the refresh itself does not need it.

## 8. Logs, first Windows test and troubleshooting

| What | Where |
|---|---|
| Wrapper log: START / END / exit code, all console output | `search_logs\scheduler_run.log` (rotates at about 1 MB to `.old`) |
| Detailed pipeline log (rotating) | `search_logs\refresh.log` |
| Last result, row counts, added / removed / changed, failed URLs, Redis state | `search_logs\refresh_status.json` |
| Task Scheduler "Last Run Result" | `0x0` ok / `0x1` failed / `0x2` already running / `0x3` crawl incomplete |
| Previous good datasets | `backups\<timestamp>\` |
| Leftovers from the last failed run | `.refresh_staging\` (removed on success and on `--dry-run`) |

```bat
type search_logs\refresh_status.json
powershell -Command "Get-Content search_logs\refresh.log -Tail 40"
powershell -Command "Get-Content search_logs\scheduler_run.log -Tail 20"
```

**First real run on Windows (checklist):**
1. `run_refresh.bat --dry-run` in a Command Prompt. Open `scheduler_run.log`: a START line, the pipeline output, an END line with `exit_code=0`.
2. `echo %ERRORLEVEL%` immediately afterwards should print `0`.
3. Rename `.venv` temporarily: the START line should show `python=python` (fallback). Rename it back.
4. In Task Scheduler right-click the task -> **Run**; confirm *Last Run Result* `0x0` and a new START/END pair in the log.
5. `python redis_cache.py --check`, then run a real refresh and look for the line `Redis: removed N outdated cache key(s)`.

| Symptom | Likely cause and fix |
|---|---|
| `Crawl INCOMPLETE ... page download(s) failed` | Temporary network or server problem. Nothing was changed. It retries on the next run. If one page fails for days, see `--allow-partial` (section 4). |
| `Crawl INCOMPLETE ... no shop pages were found` | The shop list may be built by JavaScript: install Playwright (section 2). Or the site is partly down. |
| `Refresh FAILED ... shrank from X to Y rows` | Site structure changed. Check the log; once confirmed, run with `--force`. |
| `Another refresh is already running` | Normal during a run. If stuck, delete `.refresh.lock`. |
| `Redis cache unavailable ... Continuing without cache` | Redis is not running. The app still works; start Redis and run `python redis_cache.py --check`. |
| `Browser rendering unavailable` / `Playwright step failed` | `python -m playwright install chromium`, or ignore: Requests data is used. |
| Task shows `0x1` or `0x3` | Open `refresh.log`, read the last `ERROR` line. |
| `9009` in `scheduler_run.log` | Python was not found. Create `.venv` in the project folder or put Python on PATH. |
| Task never runs | Check *Start in*, the user the task runs as, and that the PC was on. |
| Old data in the app | Check `refresh_status.json`. If `last_result` is `failed` or `incomplete`, the app is intentionally serving the last good data. |

## 9. Testing

All tests use synthetic data, a fake web server on localhost and an in-memory fake Redis. No internet and no Redis server are needed.

```bat
pip install -r requirements-dev.txt
python -m unittest discover -s tests -t . -v
```

Validation on 2026-11-20 (Python 3.14.4, pandas 2.3.3, numpy 2.3.5, scikit-learn 1.8.0,
Streamlit 1.56.0, redis 8.1.0, fakeredis 2.40.0): **218 tests ran, `OK` (4 skipped** —
the `LiveRedisTests` against a real Redis server, which need `LIVAT_TEST_REDIS_URL`**).

Other manual checks performed: `python redis_cache.py --check` (see the result in section 6),
the Streamlit app file executes successfully (`APP_SMOKE_OK`), and `pip-audit -r requirements.txt`
reports **no known vulnerabilities**. The static scan `python -m bandit -r . -q` shows 11 issues,
all pre-existing (verified by scanning the archived baseline: the same 11 issues).

## 10. Settings (`config.py`, or environment variables)

| Setting | Env variable | Default |
|---|---|---|
| Website address | `LIVAT_SITE_URL` | `https://preprod.livli.com/hammersmith/en` |
| HTTP request timeout (s) | `LIVAT_HTTP_TIMEOUT` | 20 |
| Redis on/off | `LIVAT_REDIS` | on |
| Redis address | `LIVAT_REDIS_URL` | `redis://127.0.0.1:6379/0` |
| Redis connect timeout (s) / wait before retrying a dead Redis (s) | `LIVAT_REDIS_TIMEOUT` / `LIVAT_REDIS_RETRY` | 1 / 30 |
| CSV and search-record cache lifetime (s) | `LIVAT_CSV_TTL` | 1800 |
| Playwright step on/off | `LIVAT_BROWSER_SCRAPING` | on |
| Browser time limit (s) | `LIVAT_BROWSER_BUDGET` | 600 |
| Browser text must be this much longer | `LIVAT_BROWSER_GAIN_RATIO` | 1.10 |
| Minimum rows / minimum share of previous rows | `LIVAT_MIN_ROWS` / `LIVAT_MIN_ROW_RATIO` | 10 / 0.6 |
| Share of pages that need real content | `LIVAT_MIN_CONTENT_RATIO` | 0.5 |
| Stale lock age (s) | `LIVAT_LOCK_STALE_SECONDS` | 7200 |
| Suggestions feature on/off | `LIVAT_SUGGESTIONS` | on |
| Suggestions trigger thresholds | `LIVAT_SUGGESTION_LIMIT` / `LIVAT_MIN_RESULTS` / `LIVAT_MIN_TOP_SCORE` | 5 / 1 / 20 |
| Nearby suggestions radius (km) | `LIVAT_NEARBY_RADIUS_KM` | 10.0 |
| Visitor coordinates (for the "nearby" tier; set only from an approved location source) | `LIVAT_USER_LAT` / `LIVAT_USER_LON` | — |

## 11. Switching to the approved production domain

The project **targets the pre-production site** and will keep doing so until you change it deliberately. Nothing in the code
switches by itself, and no script contains the domain except the one default line in `config.py`.

When the production address is approved (use the exact address of the same site section, for example `https://<production-host>/hammersmith/en`):

1. Set the variable for your Windows user, then open a **new** Command Prompt:
   ```bat
   setx LIVAT_SITE_URL "https://<production-host>/hammersmith/en"
   ```
   The scraper, the validation (allowed domain) and the app's links all follow this one setting. A malformed value stops the
   program with a clear message instead of scraping the wrong site.
2. Check: `python -c "import config; print(config.SITE_URL, config.ALLOWED_URL_DOMAIN)"`
3. Restart the Streamlit app, and re-save the scheduled task (or restart Windows) so both see the variable.
4. Run `python refresh_pipeline.py --dry-run`, then a real refresh. The first refresh replaces every URL (all old addresses count as
   removed), so the page-count checks still apply; use `--force` only if the log shows the new site really has far fewer pages.
   The site address in use is recorded as `site_url` in `refresh_status.json` and printed at the start of every run.
5. To go back, delete the variable: `reg delete HKCU\Environment /v LIVAT_SITE_URL /f`.

The pages of the two sites may use different paths. If the production listing pages are not `/eat-and-drink` and `/shops`,
change `RESTAURANTS_SECTION` / `SHOPS_SECTION` in `config.py`.

## 12. Known limitations

- Windows Task Scheduler, `run_refresh.bat`, real Chromium/Playwright and the live site were not executed in this
  environment; see the first-run checklist (section 8).
- A server that wrongly answers 404 for an existing page is treated as "gone" and the page is dropped. Only 404/410 are trusted this way.
- Playwright is optional. Without it, a listing built only by JavaScript cannot be read, and the pipeline refuses to publish
  a dataset that suddenly lost its restaurant or shop pages.
- `--allow-partial` keeps pages that may really have been deleted; a later complete crawl removes them.
- Open browser tabs update on their next interaction, not instantly.
- The PC must be on for scheduled refreshes (section 7).

## 13. Legacy files (archived)

On 2026-11-20, the following files were moved to `legacy_archive/` (nothing deleted yet — ask me to remove them):

| File | Why it was unnecessary |
|---|---|
| `extract_restaurants.py` | One-off utility (parses the "Eat & Drink" page into restaurant names); nothing imports it; its output `livli_restaurants.csv` is kept as project data. |
| `check_data.py` | Standalone one-off data-quality checker; superseded by `refresh_pipeline.validate_dataset()` and the app's status. |
| `clean_search_data.py` | Legacy cleaner; the pipeline uses `clean_browser_data.py`; nothing imports it. |
| `livli_search_data_final.csv` | Legacy artifact of the legacy cleaner; the app reads `livli_search_data_clean.csv`; nothing reads it. |
| `.tests_baseline.log` | Scratch log of the baseline test run. |

Deletion of the archived files still requires your separate approval.

## 14. Recent changes (improvements)

Improvements made on 2026-11-20 (see the final report for details):

- **Scraper reliability** (`scrape.py`): retries mounted for standalone runs via the new
  `install_retries()`; CSV files are not rewritten when the content is unchanged; timeouts now
  come from `LIVAT_HTTP_TIMEOUT`; failures are logged with the `scrape` logger.
- **Playwright** (`scrape_with_browser.py`): cleaned up redundant exception handling and a
  duplicated exclusion entry.
- **Refresh pipeline** (`refresh_pipeline.py`): reuses `scrape.install_retries()`; dry runs now
  clean up `.refresh_staging/`; promotion is logged per file; Redis invalidation now reports
  per-pattern counts (`redis_invalidation` in `refresh_status.json`).
- **Redis layer** (`redis_cache.py`): new `invalidate_data_detail()` / `delete_matching_detail()`
  for monitoring.
- **Streamlit app** (`app.py`): TF-IDF index cached per process while the page text is unchanged;
  new sidebar system-status panel; recent-searches select box; result count caption; dead
  homepage code removed.
- **Evaluation tool** (`run_evaluation.py`): evaluates the same file the app reads
  (`livli_search_data_clean.csv`).
- **Tests**: new `tests/test_scrape.py`, `tests/test_app_ux.py`; new tests for invalidation
  detail, TF-IDF caching and the dry-run staging cleanup; fixed a Windows teardown error in
  `tests/support.py`.

## Shop logos and the page look

**Shop pictures.** Search cards for shops and restaurants no longer use shared stock photos.
`shop_logos.py` reads each shop's own Livat page, takes the picture that belongs to that page
(JSON-LD logo, open-graph image or a logo `<img>`), checks that it really loads, and saves the
result in `shop_logos.json`. A picture used by two or more different shops is treated as
site-wide and ignored; a numbered page such as `lidl-1` borrows the picture of `lidl` when it has
none of its own. A shop with no picture gets a unique initials tile (its own colour), never a
duplicate photo.

```
python shop_logos.py --dry-run   # show which shops found a logo, write nothing
python shop_logos.py             # rebuild shop_logos.json
```

The app also rebuilds the file in the background when it is missing or older than a week.
Set `LIVAT_LOGOS=0` to switch that off. Only pages on `LIVAT_SITE_URL` are downloaded.

**Page look.** The page background colour is the `PAGE_BG` constant near the top of `app.py`.
The header band greets the visitor with `Happy <weekday>` (changes by itself at midnight).
