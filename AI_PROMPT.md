# Antigravity Build Instructions: Colorado Springs VXC EV/PHEV Inventory Scraper & Web Viewer

This guide provides step-by-step instructions for using **Antigravity** to scaffold, configure, and build a Python scraper and lightweight web viewer that pulls the latest **Plug-In Hybrid (PHEV)** and **Full Electric (BEV/EV)** listings from all **29 Vehicle Exchange Colorado (VXC)** participating dealerships in **Colorado Springs**, stores them in a JSON database, and serves a clean HTML/CSS dashboard.

---

## 1. Environment & Tooling Requirements

Have Antigravity set up the project with the following environment, fetching strategy, and web server design:

- **Python Virtual Environment (`pyenv`):**
  - Use Python's built-in `venv` module to create and activate a virtual environment named `pyenv` (`python -m venv pyenv` and `source pyenv/bin/activate`).
- **Dependencies (`requirements.txt`):**
  - Keep `requirements.txt` focused on scraping (`requests`, `beautifulsoup4`, `lxml`, `selenium`). Do **not** add Flask, FastAPI, Django, or frontend build tools.
- **Hybrid Fetching Strategy (`requests` + Headless `selenium`):**
  - **Primary (`requests`):** Use `requests` + `BeautifulSoup` first for speed on static HTML and Schema.org JSON-LD pages.
  - **Fallback (`selenium` headless):** Automatically fall back to headless Chrome (`selenium`)—or allow per-dealer opt-in via `force_selenium=True`—for sites that block `requests` (HTTP 403/429), render inventory dynamically via JavaScript/SPAs, or return zero parsed vehicle cards from static HTML.
- **Built-in Web Server (Minimal Imports, HTML/CSS-First, Minimal JS):**
  - Use Python's standard library only (`http.server`, `html.escape`, `urllib.parse`, `argparse`) to serve the listings from `vxc_colorado_springs_inventory.json`.
  - Render the entire UI server-side in **HTML and CSS** (semantic tables/cards, CSS grid/flexbox, `<details>`/`<summary>` for collapsible dealer sections, and standard `<form method="GET">` controls for filtering by dealership, fuel type, or keyword).
  - Keep JavaScript **absolutely minimal** (ideally zero JS, or at most a tiny inline snippet only if needed for a non-blocking refresh button).

---

## 2. Planned Project Layout

```text
vxc-car-search/
├── pyenv/                               # Python virtual environment (`python -m venv pyenv`)
├── requirements.txt                     # Python dependencies (requests, bs4, selenium, etc.)
├── main.py                              # DB tools, EV/PHEV filters, requests/Selenium fetchers, CLI, & built-in HTTP server
├── coloradosprings.py                   # 29 per-dealership functions + ALL_DEALERS registry
├── vxc_colorado_springs_inventory.json  # Generated JSON database (created/updated on run)
└── README.md                            # Usage, CLI flags, and troubleshooting notes
```

### `requirements.txt` Contents

```text
requests>=2.32.0
beautifulsoup4>=4.12.3
lxml>=5.2.0
selenium>=4.25.0
```

> **Note:** Selenium 4.6+ includes **Selenium Manager**, which automatically downloads and manages the matching `chromedriver` binary for headless Chrome without needing `webdriver-manager` or manual driver setup. The built-in web viewer requires **zero** extra packages beyond the Python standard library.

---

## 3. Planned Modules & Functions

### `main.py` — Core Tools, Parsers, JSON Updater & Web Server

#### Database & Filtering
| Function | Purpose |
| :--- | :--- |
| `load_db(db_path)` | Loads `vxc_colorado_springs_inventory.json` if it exists, or initializes the metadata and `dealers` dictionary. |
| `save_db(data, db_path)` | Updates `metadata.last_updated` (UTC ISO-8601) and writes the formatted JSON database to disk. |
| `upsert_dealer_listings(db, dealer_name, dealer_url, listings, error=None)` | Inserts or updates a dealership's entry with its website, timestamp, listing count, error state, and EV/PHEV listings. |
| `is_ev_or_phev(text)` | Regex-based filter that matches Plug-In Hybrid (`PHEV`, `Plug-In Hybrid`, `Prime`, `Recharge`) and Full Electric (`EV`, `BEV`, `Electric`, `Model 3/Y/S/X`, `Mach-E`, `IONIQ`, `ID.4`, `EV6`, `EV9`, `Bolt`, `Equinox EV`, `Blazer EV`, `Lyriq`, `Solterra`, `bZ4X`, etc.) while excluding plain non-plug-in hybrids. |

#### Hybrid Fetching & Parsing
| Function | Purpose |
| :--- | :--- |
| `fetch_page_requests(url, params=None, timeout=20)` | Performs a standard HTTP GET with browser-like headers using `requests`. |
| `create_headless_driver()` | Initializes a headless Chrome `webdriver.Chrome` instance (`--headless=new`, `--no-sandbox`, `--disable-gpu`, realistic user-agent, window size `1920x1080`). |
| `fetch_page_selenium(url, params=None, wait_seconds=20)` | Opens the target URL (with query params encoded) in headless Chrome, waits for vehicle cards/body content to render, and returns `driver.page_source`. |
| `fetch_page(url, params=None, force_selenium=False)` | Tries `fetch_page_requests` first (unless `force_selenium=True`). If `requests` raises an HTTP/connection error or returns content that yields no listings, retries with `fetch_page_selenium`. |
| `parse_json_ld_vehicles(soup, base_url)` | Extracts structured `Vehicle` / `Car` objects from `<script type="application/ld+json">` tags and filters them with `is_ev_or_phev()`. |
| `parse_vehicle_cards(soup, base_url)` | Fallback DOM parser that scans common dealership card selectors (`[data-vin]`, `.vehicle-card`, `.inventory-listing`, `.srp-vehicle-card`, `.vehicle-item`, etc.) and extracts title, fuel type, price, VIN, and listing URL. |
| `parse_inventory_page(html, base_url)` | Runs `parse_json_ld_vehicles()` first and falls back to `parse_vehicle_cards()`. |
| `scrape_dealer(dealer_name, inventory_url, params=None, force_selenium=False)` | Orchestrates fetching (`requests` -> headless `selenium` fallback if needed) and parsing for a single dealership, returning a standardized result dict. |
| `run_all(db_path=DB_PATH)` | Iterates over `ALL_DEALERS` from `coloradosprings.py`, calls each dealership function, upserts results into the JSON database, and saves to disk. |

#### Minimal-Import Web Server & HTML/CSS Renderer
| Function / Class | Purpose |
| :--- | :--- |
| `filter_listings(db, dealer_query="", fuel_query="", search_query="")` | Filters dealerships and vehicle listings in Python using URL query parameters (`?dealer=...&fuel=...&q=...`). |
| `render_inventory_html(db, dealer_query="", fuel_query="", search_query="")` | Generates a complete, self-contained HTML5 + CSS page showing summary stats (total dealers, total EVs/PHEVs, last updated timestamp), a `<form method="GET">` filter bar, and `<details open>` dealer sections with styled vehicle cards/tables—escaped via `html.escape()` and using **no heavy JS** (pure HTML/CSS). |
| `InventoryRequestHandler(BaseHTTPRequestHandler)` | Standard-library HTTP handler: `GET /` serves the rendered HTML/CSS page (reading the latest JSON from disk on each request); `GET /api/listings` optionally returns the raw JSON; `POST /refresh` triggers `run_all()` and redirects (`303 See Other`) back to `/` with updated data. |
| `start_server(host="127.0.0.1", port=5000)` | Starts `ThreadingHTTPServer` (or `HTTPServer`) and prints the local URL (e.g., `localhost:5000`). |
| `main()` | Parses CLI flags (`--update-only`, `--serve-only`, `--port`, default: update JSON then start web server). |

---

### `coloradosprings.py` — Per-Dealership Functions (29 VXC Dealers)

Each function below calls `scrape_dealer(...)` with the dealership's inventory URL, EV/PHEV filter query parameters, and `force_selenium=True` where JavaScript rendering is required (e.g., Tesla, EchoPark, or SPA inventory platforms):

| # | Function Name | Dealership | Base Website (VXC Directory) |
| :--- | :--- | :--- | :--- |
| 1 | `fetch_alpine_buick_gmc_south()` | Alpine Buick GMC South | `https://www.alpinebuickgmcsouth.com/` |
| 2 | `fetch_audi_colorado_springs()` | Audi Colorado Springs | `https://www.audicoloradosprings.com` |
| 3 | `fetch_autonation_acura_colorado_springs()` | Autonation Acura Colorado Springs | `https://www.autonationacuracoloradosprings.com/` |
| 4 | `fetch_bob_penkhus_mazda_at_powers()` | Bob Penkhus Mazda at Powers | `https://www.bobpenkhusmazdaatpowers.com/` |
| 5 | `fetch_bob_penkhus_volkswagen_inc()` | Bob Penkhus Volkswagen Inc | `https://www.bobpenkhusvw.com/` |
| 6 | `fetch_bob_penkhus_volvo_mazda_inc()` | Bob Penkhus Volvo Mazda Inc | `https://www.bobpenkhusvolvocars.com/` |
| 7 | `fetch_daniels_long_chevrolet()` | Daniels Long Chevrolet | `https://www.danielslong.com` |
| 8 | `fetch_echo_park_colorado_springs()` | Echo Park Colorado Springs | `https://www.echopark.com/` |
| 9 | `fetch_faricy_kia()` | Faricy Kia | `https://www.faricykia.com/` |
| 10 | `fetch_genesis_of_colorado_springs()` | Genesis of Colorado Springs | `https://www.genesisofcoloradosprings.com` |
| 11 | `fetch_jd_byrider_of_colorado_springs()` | JD Byrider of Colorado Springs | `https://www.byridercoloradosprings.com` |
| 12 | `fetch_lakeside_auto_brokers()` | Lakeside Auto Brokers | `https://www.lakesideautobrokers.com/` |
| 13 | `fetch_mccloskey_isuzu()` | McCloskey Isuzu | `https://bigjoeauto.com/` |
| 14 | `fetch_mccloskey_motors_inc()` | McCloskey Motors, Inc. | `https://BigJoeTrucktown.com` |
| 15 | `fetch_mercedes_benz_of_colorado_springs()` | Mercedes-Benz of Colorado Springs | `https://www.benzcoloradosprings.com` |
| 16 | `fetch_mike_maroone_chevrolet_north()` | Mike Maroone Chevrolet North | `https://MIKEMAROONECHEVROLETNORTH.COM` |
| 17 | `fetch_mike_maroone_chevrolet_south()` | Mike Maroone Chevrolet South | `https://www.mikemaroonecolorado.com` |
| 18 | `fetch_mike_maroone_honda()` | Mike Maroone Honda | `https://www.mikemaroonehonda.com/` |
| 19 | `fetch_mike_maroone_volkswagen()` | Mike Maroone Volkswagen | `https://MIKEMAROONEVOLKSWAGEN.COM` |
| 20 | `fetch_peak_kia_colorado_springs()` | Peak Kia Colorado Springs | `https://www.peakkiacoloradosprings.com` |
| 21 | `fetch_phil_long_ford()` | Phil Long Ford | `https://www.fordmotorcity.com/` |
| 22 | `fetch_phil_long_ford_of_chapel_hills()` | Phil Long Ford of Chapel Hills | `https://www.phillongford.com` |
| 23 | `fetch_phil_long_hyundai_of_motor_city()` | Phil Long Hyundai of Motor City | `https://www.hyundaicoloradosprings.com` |
| 24 | `fetch_red_noland_cadillac()` | Red Noland Cadillac | `https://www.rednolandcadillac.com/` |
| 25 | `fetch_springs_auto_sales()` | Springs Auto Sales | `https://www.springsautosales.com/` |
| 26 | `fetch_springs_automotive_group()` | Springs Automotive Group | `https://www.springsautomotivegroup.com` |
| 27 | `fetch_tesla_colorado_springs()` | Tesla | `https://www.tesla.com/` |
| 28 | `fetch_the_faricy_boys()` | The Faricy Boys | `https://www.faricy.com` |
| 29 | `fetch_toyota_of_colorado_springs()` | Toyota of Colorado Springs | `https://toyotaofcoloradosprings.com` |

All 29 functions are collected in an `ALL_DEALERS` list at the bottom of `coloradosprings.py` so `main.py` can run them sequentially or with a single entry point.

---

## 4. Step-by-Step Instructions for Using Antigravity

### Step 1: Open the Project Folder & Initialize the `pyenv` Virtual Environment
1. Open the workspace folder in Antigravity (`vxc-car-search/`).
2. Ask Antigravity (or run in its terminal) to create and activate the `pyenv` virtual environment:
   ```bash
   python -m venv pyenv
   source pyenv/bin/activate
   python --version
   ```

### Step 2: Create `requirements.txt` and Install Packages
Have Antigravity create `requirements.txt` with `requests`, `beautifulsoup4`, `lxml`, and `selenium`, then install them inside the `pyenv` virtual environment:
```bash
pip install --upgrade pip
pip install -r requirements.txt
```

### Step 3: Prompt Antigravity to Generate `main.py` and `coloradosprings.py`
Paste the prompt in **Section 5** below into Antigravity's agent chat. Let Antigravity write both files and verify imports (`python -c "import main, coloradosprings"`).

### Step 4: Test, Tune, and Launch the Web Viewer
1. Have Antigravity run a dry test on 2–3 dealerships first (e.g., one static Dealer.com site and one JS-heavy site like Tesla or EchoPark).
2. For any dealership that returns `0` listings or an HTTP `403`/timeout with `requests`:
   - Instruct Antigravity to inspect the live inventory search URL and network/DOM structure using headless Selenium.
   - Set `force_selenium=True` on that dealership's function in `coloradosprings.py` and update its CSS selector or query parameters (e.g., `fuelType`, `fueltype`, `fuel`, or `zip=80905`).
3. Run the updater + web server:
   - `python main.py` (updates `vxc_colorado_springs_inventory.json`, then starts the web server on `localhost:5000`)
   - `python main.py --serve-only` (immediately opens the web viewer using the existing JSON without re-scraping)
   - `python main.py --update-only` (refreshes the JSON database and exits)

---

## 5. Ready-to-Paste Prompt for Antigravity

Copy and paste the following prompt directly into Antigravity:

```text
Build a Python project in this workspace to scrape the latest Plug-In Hybrid (PHEV) and Full Electric (BEV/EV) vehicle listings from all 29 Vehicle Exchange Colorado (VXC) participating dealerships in Colorado Springs, save them to a JSON database, and serve a lightweight web viewer.

1. Environment Setup:
- Create and activate a Python virtual environment named `pyenv` (`python -m venv pyenv` and `source pyenv/bin/activate`).
- Create `requirements.txt` containing `requests`, `beautifulsoup4`, `lxml`, and `selenium`. Do NOT add Flask, FastAPI, or any web framework—keep web server imports strictly to Python's standard library.
- Install the dependencies inside the `pyenv` virtual environment (`pip install -r requirements.txt`).

2. Project Layout:
- `pyenv/` (virtual environment)
- `requirements.txt`
- `main.py`
- `coloradosprings.py`
- `README.md`

3. Requirements for `main.py`:
- JSON database utilities: `load_db(db_path)`, `save_db(data, db_path)`, and `upsert_dealer_listings(...)` writing to `vxc_colorado_springs_inventory.json`.
- EV/PHEV filtering: `is_ev_or_phev(text)` that matches Plug-In Hybrids and Full Electric vehicles while excluding standard non-plug-in hybrids.
- Hybrid fetcher:
  - `fetch_page_requests(url, params=None, timeout=20)` using `requests` with realistic browser headers.
  - `create_headless_driver()` and `fetch_page_selenium(url, params=None, wait_seconds=20)` using Selenium 4 headless Chrome (`--headless=new`).
  - `fetch_page(url, params=None, force_selenium=False)` that uses `requests` by default and automatically falls back to headless `selenium` if `requests` fails, is blocked (403/429), or yields 0 parsed vehicles—or uses headless `selenium` directly when `force_selenium=True`.
- Parsers: `parse_json_ld_vehicles(soup, base_url)`, `parse_vehicle_cards(soup, base_url)`, and `parse_inventory_page(html, base_url)`.
- Runner: `scrape_dealer(...)` and `run_all(db_path)` that iterates over `ALL_DEALERS` from `coloradosprings.py`, updates the JSON DB, and prints a summary.
- Built-in Web Server (minimal imports, HTML & CSS first, absolutely minimal JavaScript):
  - Use only Python standard library modules (`http.server`, `html.escape`, `urllib.parse`, `argparse`).
  - Implement `filter_listings(...)` and `render_inventory_html(...)` to render a clean, responsive HTML5 + CSS page directly from `vxc_colorado_springs_inventory.json`.
  - Include a `<form method="GET">` filter bar (filter by dealership, EV vs. PHEV fuel type, and keyword search), summary counts, `<details>`/`<summary>` collapsible dealership sections, and a `<form method="POST" action="/refresh">` button to re-run `run_all()` and redirect back to `/`.
  - Keep JavaScript at zero or an absolute minimum (no JS frameworks, no client-side SPA rendering; rely on HTML and CSS).
  - Support CLI flags in `main()`: default runs `run_all()` then `start_server()`, `--serve-only` starts only the web server, `--update-only` only updates the JSON, and `--port` configures the port (default 5000).

4. Requirements for `coloradosprings.py`:
- Define one dedicated `fetch_<dealer_name>()` function for each of the 29 Colorado Springs VXC dealerships, passing its inventory URL, EV/PHEV filter query params, and `force_selenium=True` where JavaScript rendering is needed:
  1. Alpine Buick GMC South (https://www.alpinebuickgmcsouth.com/)
  2. Audi Colorado Springs (https://www.audicoloradosprings.com)
  3. Autonation Acura Colorado Springs (https://www.autonationacuracoloradosprings.com/)
  4. Bob Penkhus Mazda at Powers (https://www.bobpenkhusmazdaatpowers.com/)
  5. Bob Penkhus Volkswagen Inc (https://www.bobpenkhusvw.com/)
  6. Bob Penkhus Volvo Mazda Inc (https://www.bobpenkhusvolvocars.com/)
  7. Daniels Long Chevrolet (https://www.danielslong.com)
  8. Echo Park Colorado Springs (https://www.echopark.com/)
  9. Faricy Kia (https://www.faricykia.com/)
  10. Genesis of Colorado Springs (https://www.genesisofcoloradosprings.com)
  11. JD Byrider of Colorado Springs (https://www.byridercoloradosprings.com)
  12. Lakeside Auto Brokers (https://www.lakesideautobrokers.com/)
  13. McCloskey Isuzu (https://bigjoeauto.com/)
  14. McCloskey Motors, Inc. (https://BigJoeTrucktown.com)
  15. Mercedes-Benz of Colorado Springs (https://www.benzcoloradosprings.com)
  16. Mike Maroone Chevrolet North (https://MIKEMAROONECHEVROLETNORTH.COM)
  17. Mike Maroone Chevrolet South (https://www.mikemaroonecolorado.com)
  18. Mike Maroone Honda (https://www.mikemaroonehonda.com/)
  19. Mike Maroone Volkswagen (https://MIKEMAROONEVOLKSWAGEN.COM)
  20. Peak Kia Colorado Springs (https://www.peakkiacoloradosprings.com)
  21. Phil Long Ford (https://www.fordmotorcity.com/)
  22. Phil Long Ford of Chapel Hills (https://www.phillongford.com)
  23. Phil Long Hyundai of Motor City (https://www.hyundaicoloradosprings.com)
  24. Red Noland Cadillac (https://www.rednolandcadillac.com/)
  25. Springs Auto Sales (https://www.springsautosales.com/)
  26. Springs Automotive Group (https://www.springsautomotivegroup.com)
  27. Tesla (https://www.tesla.com/)
  28. The Faricy Boys (https://www.faricy.com)
  29. Toyota of Colorado Springs (https://toyotaofcoloradosprings.com)
- Export `ALL_DEALERS` containing all 29 functions.

5. Verification:
- Verify the environment, run a syntax/import check, test scraping a sample dealership with both `requests` and headless `selenium` fallback, and verify `python main.py --serve-only` serves the HTML/CSS listings page cleanly on port 5000.
```

