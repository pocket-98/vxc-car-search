# vxc-car-search

**Vehicle Exchange Colorado (VXC)** EV & PHEV inventory scraper and local web viewer.

`vxc-car-search` syncs the official Colorado Energy Office list of VXC participating dealerships, scrapes their websites for eligible **Full Electric (EV)** and **Plug-In Hybrid (PHEV)** inventory, caches results to local JSON files, and serves a fast, zero-JavaScript HTML/CSS dashboard in your browser.

## Screenshot

![VXC Car Search Web Viewer](screen.png)

*Pure HTML/CSS dashboard showing live background scrape progress, vehicle counts, multi-criteria filters (including the VXC $80,000 price cap), and EV/PHEV listing cards.*

---

## How It Works

Running `python main.py` executes a three-part pipeline:

1. **Dealership Sync ([`dealerships.py`](dealerships.py))**
   - Downloads the official VXC Participating Dealerships Google Sheet as CSV and parses each dealership's name, county, city, state, ZIP code, address, phone number, and website.
   - Records `last_checked`, `last_updated`, `update_interval_hours`, and `next_update_after` timestamps in `dealerships.json` and skips fetching if the sheet was checked within the last **8 hours** (configurable via `--max-age-hours` or bypassed with `--force`).
   - Computes a canonical SHA-256 hash of the sheet so `dealerships.json` is only rewritten when the spreadsheet actually changes.
   - Merges updates non-destructively: previously learned scraping metadata (discovered phone numbers, CMS platform, `requests` vs. `selenium` fetch method, and working inventory URLs) is preserved, and dealerships removed from the sheet are marked `active: false` rather than deleted.

2. **Instant Web Viewer ([`main.py`](main.py))**
   - Starts a multi-threaded HTTP server (`http.server.ThreadingHTTPServer`) immediately at `http://127.0.0.1:5000` using only the Python standard library (no Flask/FastAPI, no JavaScript).
   - Serves cached data from `vehicles.json` and `dealerships.json` right away while scraping runs in the background.

3. **Hybrid Background Scraper ([`scraper.py`](scraper.py) & [`dealer_overrides.py`](dealer_overrides.py))**
   - Scrapes active dealerships in a background daemon thread (defaulting to **Colorado Springs**) and atomically saves `vehicles.json` after each dealership finishes so progress appears live as you reload the page.
   - **Hybrid fetching (`requests` + headless Chrome fallback):** Tries fast HTTP requests first with browser headers. If a site returns a bot challenge / HTTP 401/403/406/429/503, an empty response, or a JavaScript-rendered SPA yielding zero parsed listings, it automatically falls back to headless Chrome via Selenium 4 (reusing a single lazily initialized WebDriver instance per run).
   - **Platform detection & self-learning cache:** Identifies common dealership platforms (`dealer.com`, `dealerinspire`, `dealeron`, `sincro`, `overfuel`, `dealersocket`, `dealercenter`, `tesla`, `echopark`), applies curated overrides from `dealer_overrides.py`, or discovers inventory links directly from the dealership's homepage. Learned platforms, phone numbers, working inventory URLs, and preferred fetch methods are saved back to `dealerships.json` to speed up future scrapes.
   - **Multi-stage parsing:** Extracts listings from each page in priority order:
     1. **JSON-LD** (`application/ld+json` vehicle schema)
     2. **Embedded JSON** payloads in page scripts
     3. **HTML DOM vehicle cards** parsed with BeautifulSoup (`lxml`)
   - **Strict EV/PHEV classification & deduplication:** Classifies vehicles as `EV` or `PHEV` using fuel fields and model/trim patterns while excluding standard non-plug-in hybrids (`HEV`, mild hybrid, gas/electric hybrid) and false-positive feature text (e.g., *"electric seats"*, *"electric blue"*). Listings are deduplicated by VIN (merging missing fields like price, mileage, or photos) and flagged with `vxc_price_eligible` for prices at or below the **$80,000 VXC cap**.
   - **8-hour timestamp caching & resilient updates:** Stores `last_checked`, `last_updated`, `update_interval_hours`, `next_update_after`, and per-dealer `scraped_at` timestamps in `vehicles.json`. Dealerships already scraped within the last **8 hours** are skipped automatically (allowing instant restarts while still scraping unscraped cities or remaining dealers from interrupted runs). If a dealership encounters a transient fetch error and returns 0 listings, its previously scraped listings are preserved in `vehicles.json` while recording the error status.

---

## Web Interface & Local API

Open `http://127.0.0.1:5000` in your browser to:
- **Filter & search** by City, Dealership, Fuel Type (`EV` / `PHEV`), Condition (`New` / `Used`), Max Price, Max Mileage, **VXC <= $80,000 cap**, and keyword search (make, model, trim, VIN, stock number, color, drivetrain, or dealer).
- **Sort & switch layouts** between **Vehicle Cards** and **Grouped by Dealer**, sorted by price, mileage, year, or dealership name.
- **Inspect dealership status** via the collapsible **Cached VXC Dealership Directory** table (showing address, phone, fetch method/platform, vehicle count, and scrape status).
- **Trigger actions** directly from the header with **Sync VXC Spreadsheet** (`POST /sync-dealers`) and **Refresh Inventory** (`POST /refresh`).

### Local JSON Endpoints
| Endpoint | Description |
| --- | --- |
| `GET /` | Pure HTML/CSS inventory dashboard |
| `GET /api/vehicles` | Full contents of `vehicles.json` |
| `GET /api/dealerships` | Full contents of `dealerships.json` |
| `GET /api/status` | Live background scrape status & progress |

---

## Project Structure

| File | Purpose |
| --- | --- |
| [`main.py`](main.py) | CLI entrypoint, `ThreadingHTTPServer`, pure HTML/CSS renderer, and JSON API routes |
| [`scraper.py`](scraper.py) | Hybrid `requests`/Selenium fetcher, platform/phone extractor, JSON-LD/DOM parser, EV/PHEV classifier, and `vehicles.json` manager |
| [`dealerships.py`](dealerships.py) | VXC Google Sheet CSV sync, SHA-256 change detection, and `dealerships.json` cache manager |
| [`dealer_overrides.py`](dealer_overrides.py) | Curated per-domain overrides, Selenium-preferred domains, and platform inventory URL templates |
| `dealerships.json` | Auto-generated cache of participating Colorado VXC dealerships and learned scraping metadata |
| `vehicles.json` | Auto-generated cache of scraped EV/PHEV inventory |
| `logs/scraper.log` | Rotating debug log with per-dealership fetch/parser diagnostics and `[ZERO_VEHICLES]` summaries (gitignored) |

---

## Install

Requires **Python 3** and **Google Chrome** (used automatically by Selenium 4's Selenium Manager for JavaScript-heavy dealerships; optional if running with `--no-selenium`).

```bash
python -m venv pyenv
source pyenv/bin/activate
pip install -r requirements.txt
python main.py
```

Then open `http://127.0.0.1:5000` in your browser.

---

## Usage & CLI Options

```bash
python main.py                          # Sync dealers, start web viewer on :5000, scrape Colorado Springs in background
python main.py --serve-only             # Start web viewer immediately using cached JSON files (no sync or scrape)
python main.py --update-only            # Sync dealers and scrape Colorado Springs synchronously, then exit
python main.py --sync-dealers-only      # Update dealerships.json from the VXC Google Sheet and exit
python main.py --city Denver            # Scrape a different Colorado city
python main.py --all                    # Scrape all active Colorado VXC dealerships statewide
python main.py --dealer fordmotorcity   # Scrape specific dealership(s) by ID, name, or domain substring
python main.py --limit 5                # Cap the number of dealerships scraped in a run
python main.py --no-selenium            # Disable headless Chrome fallback (use requests only)
python main.py --max-age-hours 8        # Set minimum hours before refreshing JSON caches (default: 8; 0 disables)
python main.py --force                  # Force re-syncing dealerships.json and re-scraping vehicles.json now
python main.py --force-dealer-sync      # Force syncing dealerships.json even if fresh or hash is unchanged
python main.py --log-file logs/scraper.log  # Customize log file path (default: logs/scraper.log)
python main.py --host 0.0.0.0 --port 8080  # Customize bind host and port
```

### Debugging 0-Vehicle Dealerships
While running, detailed fetch and parser diagnostics are appended to `logs/scraper.log` (rotating at 10 MB × 5 files), including redirects, HTML sizes, `<title>` tags, JSON-LD/embedded/DOM candidate counts, sample rejected non-EV titles, and page text snippets. To quickly inspect why specific dealerships returned 0 vehicles:

```bash
grep ZERO_VEHICLES logs/scraper.log
```

---

## Sources

- **VXC Program Info:** https://energyoffice.colorado.gov/vehicle-exchange-colorado
- **CO Rules (1 CCR 201-5):** https://www.coloradosos.gov/CCR/GenerateRulePdf.do?ruleVersionId=12196&fileName=1%20CCR%20201-5
- **Participating Dealerships Sheet:** https://drive.google.com/file/d/1G-nzeJoPgiBLMnGAeZNzFGHpmBbSRfVzNkSfIdHf8dg/view
- **DMV Private Sales:** https://dmv.colorado.gov/buying-and-selling
- **Sales and Use Tax:** https://tax.colorado.gov/sales-use-tax-topics-motor-vehicle-sales
- **CO Bill of Sale (DR 2173):** https://dmv.colorado.gov/sites/default/files/2026-10/DR%202173.pdf
- **CO Title:** https://dmv.colorado.gov/title
- **Toyota How To Trade:** https://www.westernslopetoyota.com/how-to-trade-in-car-process/
- **Toyota Sell or Trade:** https://www.mountainstatestoyota.com/sell-my-car.htm
- **Phil Long EV:** https://www.phillong.com/ev-near-me.htm
- **Ford VXC:** https://www.loveford.com/vehicle-exchange-colorado-vxc-loveland-co
- **RH Autobroker:** https://www.rhautobrokers.com/
