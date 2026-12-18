"""Hybrid EV/PHEV inventory scraper and ``vehicles.json`` database manager.

Fetches dealership pages using ``requests`` first and automatically falls back
to headless Chrome (``selenium``) when blocked (HTTP 403/429), dynamically
rendered via JS, or returning zero vehicle listings. Discovered dealership
details (phone number, CMS platform, required fetch method, working inventory
URLs) are cached back into ``dealerships.json``.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple
from urllib.parse import urlencode, urljoin, urlparse

import requests
from bs4 import BeautifulSoup

from dealer_overrides import build_platform_inventory_candidates
from dealerships import (
    DEALERSHIPS_PATH,
    atomic_write_json,
    filter_dealerships,
    load_dealerships,
    update_dealer_metadata,
    utc_now_iso,
)

VEHICLES_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "vehicles.json")
VXC_PRICE_CAP = 80000

_VEHICLES_LOCK = threading.RLock()

BROWSER_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
    "Accept-Encoding": "gzip, deflate",
    "Connection": "keep-alive",
    "Upgrade-Insecure-Requests": "1",
}

# ---------------------------------------------------------------------------
# EV / PHEV Classification
# ---------------------------------------------------------------------------

_PHEV_RE = re.compile(
    r"\b("
    r"phev|plug[\s-]?in(?:\s+hybrid)?|plug[\s-]?in\s+electric|"
    r"rav4\s+prime|prius\s+prime|"
    r"4xe|tfsi\s*e|e[\s-]?hybrid|"
    r"pacifica\s+(?:plug[\s-]?in\s+)?hybrid|chevrolet\s+volt|chevy\s+volt|"
    r"clarity\s+plug[\s-]?in|outlander\s+phev|hornet\s+r/t|tonale|"
    r"cx[\s-]?90\s+phev|cx[\s-]?70\s+phev|"
    r"nx\s*450h\+|rx\s*450h\+|tx\s*550h\+|"
    r"(?:xc60|xc90|s60|s90|v60)\s+(?:recharge|t8)|t8\s+recharge|"
    r"xdrive\s*(?:45e|50e|30e)|(?:330e|530e|550e|745e|750e)\b|"
    r"(?:sorento|sportage|niro|santa\s+fe|tucson|escape|corsair|aviator)\s+plug[\s-]?in"
    r")\b",
    re.IGNORECASE,
)

_NON_PLUGIN_HYBRID_RE = re.compile(
    r"\b("
    r"mild[\s-]?hybrid|mhev|hev|48v|"
    r"gas/electric(?:\s+hybrid)?|hybrid\s+electric|"
    r"regular\s+hybrid|self[\s-]?charging\s+hybrid"
    r")\b",
    re.IGNORECASE,
)

_BEV_MODELS_RE = re.compile(
    r"\b("
    r"model\s*[3ysx]|cybertruck|"
    r"mach[\s-]?e|f[\s-]?150\s+lightning|e[\s-]?transit|"
    r"ioniq\s*[5679]|kona\s+electric|"
    r"kia\s+ev[369]|\bev6\b|\bev9\b|niro\s+ev|soul\s+ev|"
    r"id\.?\s*4|id\.?\s*buzz|id\.?\s*7|e[\s-]?golf|"
    r"bolt\s+euv|bolt\s+ev|equinox\s+ev|blazer\s+ev|silverado\s+ev|"
    r"sierra\s+ev|hummer\s+ev|spark\s+ev|"
    r"lyriq|optiq|vistiq|escalade\s+iq|"
    r"solterra|bz4x|ariya|nissan\s+leaf|\bleaf\b|"
    r"prologue|acura\s+zdx|\bzdx\b|"
    r"polestar\s*[234]|ex30|ex40|ec40|ex90|xc40\s+recharge|c40\s+recharge|"
    r"eqb|eqe|eqs|e[\s-]?tron|taycan|macan\s+electric|"
    r"bmw\s+i[3457x]|\bi4\b|\bi5\b|\bi7\b|\bix\b|"
    r"gv60|electrified\s+g80|electrified\s+gv70|"
    r"rivian\s+r1[ts]|\br1t\b|\br1s\b|lucid\s+air|"
    r"wagoneer\s+s|charger\s+daytona|fiat\s+500e|rz\s*(?:300e|450e)|mx[\s-]?30|"
    r"focus\s+electric|b[\s-]?class\s+electric"
    r")\b",
    re.IGNORECASE,
)

_BEV_FUEL_RE = re.compile(
    r"\b(full[\s-]?electric|all[\s-]?electric|battery[\s-]?electric|\bbev\b|\bev\b|electric\s+motor|electric\s+drive|zero[\s-]?emission|100%\s*electric)\b",
    re.IGNORECASE,
)

_PLAIN_ELECTRIC_WORD_RE = re.compile(r"\belectric\b", re.IGNORECASE)
_PLAIN_HYBRID_WORD_RE = re.compile(r"\bhybrid\b", re.IGNORECASE)

_KNOWN_MAKES = (
    "Acura", "Alfa Romeo", "Audi", "BMW", "Buick", "Cadillac", "Chevrolet",
    "Chrysler", "Dodge", "FIAT", "Fiat", "Fisker", "Ford", "Genesis", "GMC",
    "Honda", "Hyundai", "INFINITI", "Infiniti", "Jaguar", "Jeep", "Kia",
    "Land Rover", "Lexus", "Lincoln", "Lucid", "Mazda", "Mercedes-Benz",
    "MINI", "Mini", "Mitsubishi", "Nissan", "Polestar", "Porsche", "Ram",
    "Rivian", "Subaru", "Tesla", "Toyota", "VinFast", "Volkswagen", "Volvo",
)
_KNOWN_MAKES_RE = re.compile(
    r"\b(" + "|".join(re.escape(m) for m in sorted(_KNOWN_MAKES, key=len, reverse=True)) + r")\b",
    re.IGNORECASE,
)
_CANONICAL_MAKE = {m.lower(): m for m in _KNOWN_MAKES}
_CANONICAL_MAKE.update({"chevy": "Chevrolet", "vw": "Volkswagen", "mercedes": "Mercedes-Benz", "benz": "Mercedes-Benz"})

_YEAR_RE = re.compile(r"\b(20\d{2}|199\d)\b")
_VIN_RE = re.compile(r"\b([A-HJ-NPR-Z0-9]{17})\b")
_PRICE_RE = re.compile(r"\$\s*([0-9]{1,3}(?:,[0-9]{3})+|[0-9]{4,6})(?!\s*(?:/\s*mo|per\s*mo|month|down))", re.IGNORECASE)
_MILEAGE_RE = re.compile(r"\b([0-9]{1,3}(?:,[0-9]{3})+|[0-9]{1,6})\s*(?:mi(?:les?)?|odometer)\b", re.IGNORECASE)
_PHONE_RE = re.compile(r"(?:\+?1[\s.\-]?)?\(?([2-9]\d{2})\)?[\s.\-]?([2-9]\d{2})[\s.\-]?(\d{4})")
_STOCK_RE = re.compile(r"(?:stock\s*#?|stk\s*#?)[\s:]*([A-Z0-9\-]{3,16})", re.IGNORECASE)
_DRIVETRAIN_RE = re.compile(r"\b(AWD|FWD|RWD|4WD|4x4|All[\s-]?Wheel\s+Drive|Front[\s-]?Wheel\s+Drive|Rear[\s-]?Wheel\s+Drive|Dual\s+Motor)\b", re.IGNORECASE)

_BOT_BLOCK_MARKERS = (
    "access denied",
    "just a moment...",
    "cf-browser-verification",
    "enable javascript and cookies to continue",
    "perimeterx",
    "px-captcha",
    "incapsula incident",
    "datadome",
    "bot protection",
    "verify you are human",
)


def classify_fuel_type(text: str, explicit_fuel: str = "") -> Optional[str]:
    """Return ``'PHEV'``, ``'EV'``, or ``None`` (excludes plain non-plug-in hybrids)."""
    combined = f"{explicit_fuel} {text}".strip()
    if not combined:
        return None

    # 1. Explicit PHEV signals always win.
    if _PHEV_RE.search(combined):
        return "PHEV"

    # 2. Known BEV models (e.g. Model 3, Mach-E, IONIQ 5, Blazer EV, Lyriq).
    if _BEV_MODELS_RE.search(combined):
        # Guard against e.g. "Q5 TFSI e" already caught above, or "EV6" etc.
        return "EV"

    # 3. Exclude non-plug-in hybrids explicitly (e.g., "Gas/Electric Hybrid", "Mild Hybrid").
    if _NON_PLUGIN_HYBRID_RE.search(combined):
        return None
    if _PLAIN_HYBRID_WORD_RE.search(combined):
        # Contains "hybrid" without any PHEV or BEV model match -> regular hybrid.
        return None

    # 4. Explicit BEV fuel descriptions.
    if _BEV_FUEL_RE.search(combined):
        return "EV"

    # 5. Plain "Electric" in explicit fuel field (e.g. fuelType="Electric") or title.
    if explicit_fuel and _PLAIN_ELECTRIC_WORD_RE.search(explicit_fuel):
        return "EV"
    if _PLAIN_ELECTRIC_WORD_RE.search(text):
        # Avoid matching non-vehicle phrases like "electric seats", "electric blue", "electric sunroof".
        cleaned = re.sub(
            r"\belectric\s+(?:blue|green|red|silver|orange|yellow|gray|grey|white|black|seats?|mirrors?|windows?|locks?|steering|sunroof|tailgate|liftgate|brake|brakes|power|folding)\b",
            "",
            text,
            flags=re.IGNORECASE,
        )
        if _PLAIN_ELECTRIC_WORD_RE.search(cleaned):
            return "EV"

    return None


def is_ev_or_phev(text: str, explicit_fuel: str = "") -> bool:
    """Return True if ``text`` describes a Full Electric (EV/BEV) or Plug-In Hybrid (PHEV)."""
    return classify_fuel_type(text, explicit_fuel=explicit_fuel) is not None


# ---------------------------------------------------------------------------
# Vehicles Database (vehicles.json)
# ---------------------------------------------------------------------------

def _empty_vehicles_db() -> Dict[str, Any]:
    return {
        "metadata": {
            "last_updated": None,
            "total_vehicles": 0,
            "dealers_scraped": 0,
            "dealers_with_vehicles": 0,
            "vxc_price_cap": VXC_PRICE_CAP,
        },
        "dealers": {},
        "vehicles": [],
    }


def load_vehicles_db(db_path: str = VEHICLES_PATH) -> Dict[str, Any]:
    """Load ``vehicles.json`` from disk or initialize an empty schema."""
    with _VEHICLES_LOCK:
        if not os.path.exists(db_path):
            return _empty_vehicles_db()
        try:
            with open(db_path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            if not isinstance(data, dict) or "vehicles" not in data:
                return _empty_vehicles_db()
            data.setdefault("metadata", {})
            data.setdefault("dealers", {})
            return data
        except (OSError, json.JSONDecodeError):
            return _empty_vehicles_db()


def save_vehicles_db(data: Dict[str, Any], db_path: str = VEHICLES_PATH) -> None:
    """Update metadata counts and atomically save ``vehicles.json``."""
    with _VEHICLES_LOCK:
        vehicles = data.get("vehicles", [])
        dealers = data.get("dealers", {})
        meta = data.setdefault("metadata", {})
        meta["last_updated"] = utc_now_iso()
        meta["total_vehicles"] = len(vehicles)
        meta["dealers_scraped"] = len(dealers)
        meta["dealers_with_vehicles"] = sum(
            1 for d in dealers.values() if (d.get("vehicle_count") or 0) > 0
        )
        meta["vxc_price_cap"] = VXC_PRICE_CAP
        atomic_write_json(db_path, data)


def upsert_dealer_vehicles(
    db: Dict[str, Any],
    dealer: Dict[str, Any],
    listings: List[Dict[str, Any]],
    fetch_method_used: str = "requests",
    error: Optional[str] = None,
) -> None:
    """Replace a single dealership's vehicles in ``db`` while preserving other dealers."""
    dealer_id = dealer["id"]
    now = utc_now_iso()

    # Keep vehicles from other dealerships; if this dealer errored and returned 0,
    # retain previously scraped vehicles only if we want, OR replace cleanly when no error.
    existing = db.get("vehicles", [])
    if error and not listings:
        # Preserve stale listings on transient fetch failure, just record error status.
        prev_count = sum(1 for v in existing if v.get("dealer_id") == dealer_id)
        db.setdefault("dealers", {})[dealer_id] = {
            "dealer_id": dealer_id,
            "dealer_name": dealer.get("name", ""),
            "city": dealer.get("city", ""),
            "address": dealer.get("address", ""),
            "phone": dealer.get("phone"),
            "website": dealer.get("website", ""),
            "fetch_method_used": fetch_method_used,
            "scraped_at": now,
            "vehicle_count": prev_count,
            "error": error,
        }
        return

    filtered_other = [v for v in existing if v.get("dealer_id") != dealer_id]
    filtered_other.extend(listings)
    db["vehicles"] = filtered_other
    db.setdefault("dealers", {})[dealer_id] = {
        "dealer_id": dealer_id,
        "dealer_name": dealer.get("name", ""),
        "city": dealer.get("city", ""),
        "address": dealer.get("address", ""),
        "phone": dealer.get("phone"),
        "website": dealer.get("website", ""),
        "fetch_method_used": fetch_method_used,
        "scraped_at": now,
        "vehicle_count": len(listings),
        "error": error,
    }


# ---------------------------------------------------------------------------
# Hybrid Fetching (requests + headless Selenium fallback)
# ---------------------------------------------------------------------------

def _build_full_url(url: str, params: Optional[Dict[str, Any]] = None) -> str:
    if not params:
        return url
    sep = "&" if "?" in url else "?"
    return f"{url}{sep}{urlencode(params, doseq=True)}"


def _looks_blocked(html: str, status_code: int = 200) -> bool:
    if status_code in (401, 403, 406, 429, 503):
        return True
    if not html or len(html.strip()) < 250:
        return True
    sample = html[:4000].lower()
    if any(marker in sample for marker in _BOT_BLOCK_MARKERS):
        return True
    return False


def fetch_page_requests(
    url: str,
    params: Optional[Dict[str, Any]] = None,
    timeout: int = 20,
    session: Optional[requests.Session] = None,
) -> Tuple[str, str, int]:
    """Fetch a page via ``requests``. Returns ``(html, final_url, status_code)``."""
    client = session or requests
    resp = client.get(
        url,
        params=params,
        headers=BROWSER_HEADERS,
        timeout=timeout,
        allow_redirects=True,
    )
    if _looks_blocked(resp.text, resp.status_code):
        raise requests.HTTPError(f"Blocked or empty response (HTTP {resp.status_code})", response=resp)
    resp.raise_for_status()
    return resp.text, resp.url, resp.status_code


def create_headless_driver():
    """Initialize a headless Chrome WebDriver using Selenium 4 Selenium Manager."""
    from selenium import webdriver
    from selenium.webdriver.chrome.options import Options

    options = Options()
    options.add_argument("--headless=new")
    options.add_argument("--no-sandbox")
    options.add_argument("--disable-dev-shm-usage")
    options.add_argument("--disable-gpu")
    options.add_argument("--window-size=1920,1080")
    options.add_argument("--disable-blink-features=AutomationControlled")
    options.add_argument(f"--user-agent={BROWSER_HEADERS['User-Agent']}")
    options.add_experimental_option("excludeSwitches", ["enable-automation"])
    options.add_experimental_option("useAutomationExtension", False)

    driver = webdriver.Chrome(options=options)
    driver.set_page_load_timeout(30)
    return driver


class DriverPool:
    """Lazily initializes and reuses a single headless Chrome WebDriver."""

    def __init__(self, enabled: bool = True) -> None:
        self.enabled = enabled
        self._driver = None
        self._failed = False
        self.error: Optional[str] = None

    def get(self):
        if not self.enabled or self._failed:
            raise RuntimeError(self.error or "Selenium disabled")
        if self._driver is None:
            try:
                self._driver = create_headless_driver()
            except Exception as exc:
                self._failed = True
                self.error = str(exc)
                raise
        return self._driver

    def close(self) -> None:
        if self._driver is not None:
            try:
                self._driver.quit()
            except Exception:
                pass
            self._driver = None


def fetch_page_selenium(
    url: str,
    params: Optional[Dict[str, Any]] = None,
    wait_seconds: int = 18,
    driver=None,
    driver_pool: Optional[DriverPool] = None,
) -> Tuple[str, str]:
    """Fetch a JS-rendered page via headless Chrome. Returns ``(html, final_url)``."""
    from selenium.webdriver.common.by import By
    from selenium.webdriver.support.ui import WebDriverWait

    owns_driver = driver is None and driver_pool is None
    if driver is None:
        driver = driver_pool.get() if driver_pool is not None else create_headless_driver()

    full_url = _build_full_url(url, params)
    try:
        driver.get(full_url)
        # Wait briefly for body and common inventory selectors or JSON-LD to render.
        try:
            WebDriverWait(driver, wait_seconds).until(
                lambda d: d.execute_script("return document.readyState") == "complete"
            )
            # Extra settle time for XHR/SPA inventory hydration (avoid skeleton placeholders).
            card_selector = (
                "li.vehicle-card:not(.skeleton), .vehicle-card:not(.skeleton), "
                ".inventory-listing, .srp-vehicle-card, .vehicle-item, .hit, .result-card"
            )
            try:
                WebDriverWait(driver, min(10, wait_seconds)).until(
                    lambda d: len(d.find_elements(By.CSS_SELECTOR, card_selector)) > 0
                )
            except Exception:
                pass
            time.sleep(2.5)
        except Exception:
            pass
        return driver.page_source or "", driver.current_url or full_url
    finally:
        if owns_driver and driver is not None:
            try:
                driver.quit()
            except Exception:
                pass


def fetch_page(
    url: str,
    params: Optional[Dict[str, Any]] = None,
    force_selenium: bool = False,
    allow_selenium: bool = True,
    driver=None,
    driver_pool: Optional[DriverPool] = None,
    session: Optional[requests.Session] = None,
) -> Tuple[str, str, str]:
    """Hybrid fetcher: tries ``requests`` first unless ``force_selenium=True``.

    Returns ``(html, final_url, method_used)`` where ``method_used`` is
    ``'requests'`` or ``'selenium'``.
    """
    if force_selenium and allow_selenium:
        html, final_url = fetch_page_selenium(url, params=params, driver=driver, driver_pool=driver_pool)
        return html, final_url, "selenium"

    try:
        html, final_url, _ = fetch_page_requests(url, params=params, session=session)
        return html, final_url, "requests"
    except Exception:
        if not allow_selenium:
            raise
        html, final_url = fetch_page_selenium(url, params=params, driver=driver, driver_pool=driver_pool)
        return html, final_url, "selenium"


# ---------------------------------------------------------------------------
# Dealership Metadata Extraction (Phone, Platform, Inventory Links)
# ---------------------------------------------------------------------------

def _format_phone(match: re.Match) -> Optional[str]:
    area, prefix, line = match.group(1), match.group(2), match.group(3)
    if prefix == "555" or line in ("0000", "1234") and area == "800":
        return None
    return f"({area}) {prefix}-{line}"


def extract_dealer_phone(soup: BeautifulSoup, html: str = "") -> Optional[str]:
    """Extract dealership phone number from JSON-LD, ``tel:`` links, or text."""
    # 1. JSON-LD AutoDealer / LocalBusiness / Organization
    for script in soup.find_all("script", attrs={"type": "application/ld+json"}):
        raw = script.string or script.get_text() or ""
        if not raw.strip():
            continue
        for obj in _iter_json_ld_objects(raw):
            obj_type = str(obj.get("@type", "")).lower()
            if any(t in obj_type for t in ("dealer", "localbusiness", "organization", "automotive")):
                tel = obj.get("telephone") or obj.get("phone")
                if isinstance(tel, list) and tel:
                    tel = tel[0]
                if isinstance(tel, str):
                    m = _PHONE_RE.search(tel)
                    if m:
                        formatted = _format_phone(m)
                        if formatted:
                            return formatted

    # 2. tel: links (prefer sales phone or Colorado 719/303/720/970 area codes)
    candidates: List[Tuple[int, str]] = []
    for a in soup.find_all("a", href=True):
        href = str(a["href"])
        if href.lower().startswith("tel:"):
            m = _PHONE_RE.search(href)
            if m:
                formatted = _format_phone(m)
                if formatted:
                    text = a.get_text(" ", strip=True).lower()
                    score = 0
                    if any(code in formatted for code in ("(719)", "(303)", "(720)", "(970)")):
                        score += 2
                    if "sales" in text or "main" in text:
                        score += 3
                    elif "service" in text or "parts" in text:
                        score -= 1
                    candidates.append((score, formatted))
    if candidates:
        candidates.sort(key=lambda item: item[0], reverse=True)
        return candidates[0][1]

    # 3. Header / footer regex fallback
    for section in (soup.find("header"), soup.find("footer")):
        if section is not None:
            m = _PHONE_RE.search(section.get_text(" ", strip=True))
            if m:
                formatted = _format_phone(m)
                if formatted:
                    return formatted

    if html:
        m = _PHONE_RE.search(html[:30000])
        if m:
            formatted = _format_phone(m)
            if formatted:
                return formatted
    return None


def detect_platform(html: str, url: str = "") -> str:
    """Identify the dealership website CMS platform from HTML signatures."""
    low = (html or "")[:60000].lower()
    host = (urlparse(url).hostname or "").lower()

    if "tesla.com" in host:
        return "tesla"
    if "echopark.com" in host:
        return "echopark"
    if "ddc-site" in low or "dealer.com" in low or "window.ddc" in low or "ddc-content" in low:
        return "dealer.com"
    if "dealerinspire" in low or "di-stacks" in low or "_dfr[" in low:
        return "dealerinspire"
    if "dealeron" in low or "searchall.aspx" in low or "searchused.aspx" in low:
        return "dealeron"
    if "sincro" in low or "vehiclesearchresults" in low or "cdkglobal" in low:
        return "sincro"
    if "overfuel" in low:
        return "overfuel"
    if "dealersocket" in low or "dealerfire" in low:
        return "dealersocket"
    if "dealercenter" in low:
        return "dealercenter"
    return "unknown"


def discover_inventory_links(soup: BeautifulSoup, base_url: str) -> List[Dict[str, Any]]:
    """Scan homepage navigation for inventory search links."""
    base_host = (urlparse(base_url).hostname or "").lower()
    seen: set = set()
    scored: List[Tuple[int, Dict[str, Any]]] = []

    for a in soup.find_all("a", href=True):
        href = str(a["href"]).strip()
        if not href or href.startswith(("#", "javascript:", "tel:", "mailto:")):
            continue
        full = urljoin(base_url, href)
        parsed = urlparse(full)
        if (parsed.hostname or "").lower() != base_host:
            continue
        path_low = (parsed.path or "").lower()
        text_low = a.get_text(" ", strip=True).lower()

        if any(skip in path_low for skip in ("service", "parts", "finance", "specials", "contact", "about", "blog", "career", "trade", "sell")):
            continue

        score = 0
        condition = "all"
        if any(k in path_low for k in ("electric", "ev-inventory", "hybrid", "phev")):
            score += 6
        if any(k in path_low for k in ("all-inventory", "searchall", "inventory")):
            score += 4
        if any(k in path_low for k in ("used-inventory", "used-vehicles", "pre-owned", "searchused")):
            score += 3
            condition = "used"
        if any(k in path_low for k in ("new-inventory", "new-vehicles", "searchnew")):
            score += 3
            condition = "new"
        if any(k in text_low for k in ("electric", "ev ", "phev", "plug-in")):
            score += 4
        elif any(k in text_low for k in ("view all inventory", "all inventory", "all vehicles", "shop all")):
            score += 3

        if score >= 3 and full not in seen:
            seen.add(full)
            scored.append((score, {"url": full, "params": {}, "condition": condition}))

    scored.sort(key=lambda item: item[0], reverse=True)
    return [entry for _, entry in scored[:4]]


# ---------------------------------------------------------------------------
# Vehicle Parsing Helpers (JSON-LD, Embedded JSON, DOM Cards)
# ---------------------------------------------------------------------------

def _iter_json_ld_objects(raw_json: str) -> Iterable[Dict[str, Any]]:
    """Yield every dict inside a JSON-LD script block (handles @graph, lists, ItemList)."""
    cleaned = raw_json.strip()
    if not cleaned:
        return
    try:
        parsed = json.loads(cleaned)
    except json.JSONDecodeError:
        return

    stack = [parsed]
    while stack:
        node = stack.pop()
        if isinstance(node, list):
            stack.extend(node)
        elif isinstance(node, dict):
            yield node
            if "@graph" in node and isinstance(node["@graph"], list):
                stack.extend(node["@graph"])
            if "itemListElement" in node and isinstance(node["itemListElement"], list):
                for el in node["itemListElement"]:
                    if isinstance(el, dict):
                        if "item" in el and isinstance(el["item"], dict):
                            stack.append(el["item"])
                        else:
                            stack.append(el)


def _parse_int(val: Any, min_val: int = 0, max_val: int = 10_000_000) -> Optional[int]:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        num = int(round(val))
        return num if min_val <= num <= max_val else None
    text = str(val).strip()
    if not text:
        return None
    digits = re.sub(r"[^\d.]", "", text)
    if not digits:
        return None
    try:
        num = int(round(float(digits)))
    except ValueError:
        return None
    return num if min_val <= num <= max_val else None


def _normalize_condition(raw: str = "", url: str = "", mileage: Optional[int] = None, default_cond: str = "all") -> str:
    combined = f"{raw} {url}".lower()
    if any(k in combined for k in ("certified", "cpo")):
        return "Used"
    if any(k in combined for k in ("usedcondition", "pre-owned", "preowned", "used-inventory", "used-vehicles", "searchused", "/used/", " used ")):
        return "Used"
    if any(k in combined for k in ("newcondition", "new-inventory", "new-vehicles", "searchnew", "/new/", " new ")):
        if mileage is not None and mileage > 1000:
            return "Used"
        return "New"
    if default_cond in ("new", "used"):
        return default_cond.capitalize()
    if mileage is not None:
        return "Used" if mileage > 500 else "New"
    return "Used"


def _parse_title_parts(title: str) -> Tuple[Optional[int], str, str, str]:
    """Extract ``(year, make, model, trim)`` heuristically from a listing title."""
    cleaned = re.sub(r"^(?:new|used|pre-owned|certified(?:\s+pre-owned)?)\s+", "", (title or "").strip(), flags=re.IGNORECASE)
    year: Optional[int] = None
    m_year = _YEAR_RE.search(cleaned)
    if m_year:
        year = int(m_year.group(1))
        rest = cleaned[m_year.end():].strip()
    else:
        rest = cleaned

    make = ""
    model = ""
    trim = ""
    m_make = _KNOWN_MAKES_RE.search(rest)
    if m_make:
        raw_make = m_make.group(1)
        make = _CANONICAL_MAKE.get(raw_make.lower(), raw_make)
        after_make = rest[m_make.end():].strip(" -|/")
        tokens = after_make.split()
        if tokens:
            # Handle multi-word EV model names cleanly (e.g. "Model 3", "Mach-E", "IONIQ 5", "Blazer EV").
            if len(tokens) >= 2 and (
                tokens[0].lower() in ("model", "ioniq", "grand", "mustang", "f-150", "f150", "santa", "silverado", "blazer", "equinox", "hummer", "escalade", "electrified", "bolt", "id.", "cx-90", "cx-70", "rav4", "prius", "outlander", "q4", "q6", "q8", "xc40", "c40", "xc60", "xc90", "polestar")
                or tokens[1].lower() in ("ev", "euv", "phev", "prime", "recharge", "4xe", "electric", "lightning", "e-tron", "hybrid", "daytona", "iq")
            ):
                model = " ".join(tokens[:2])
                trim = " ".join(tokens[2:])
            else:
                model = tokens[0]
                trim = " ".join(tokens[1:])
    return year, make, model, trim


def _normalize_image_url(src: Any, base_url: str) -> Optional[str]:
    if isinstance(src, list) and src:
        src = src[0]
    if isinstance(src, dict):
        src = src.get("url") or src.get("contentUrl")
    if not isinstance(src, str):
        return None
    cleaned = src.strip()
    if not cleaned or cleaned.startswith("data:") or "spacer" in cleaned.lower() or "placeholder" in cleaned.lower():
        return None
    if cleaned.startswith("//"):
        cleaned = f"https:{cleaned}"
    return urljoin(base_url, cleaned)


def _build_vehicle_record(
    raw: Dict[str, Any],
    dealer: Dict[str, Any],
    base_url: str,
    default_condition: str = "all",
) -> Optional[Dict[str, Any]]:
    """Validate, filter for EV/PHEV, and normalize a parsed vehicle dictionary."""
    title = " ".join(str(raw.get("title") or "").split()).strip()
    year = _parse_int(raw.get("year"), min_val=1990, max_val=2030)
    make = " ".join(str(raw.get("make") or "").split()).strip()
    model = " ".join(str(raw.get("model") or "").split()).strip()
    trim = " ".join(str(raw.get("trim") or "").split()).strip()
    explicit_fuel = " ".join(str(raw.get("fuel_raw") or "").split()).strip()
    extra_text = " ".join(str(raw.get("extra_text") or "").split()).strip()

    if not title and (year or make or model):
        title = " ".join(str(p) for p in (year, make, model, trim) if p).strip()

    if not title:
        return None

    # Fill missing year/make/model/trim from title.
    t_year, t_make, t_model, t_trim = _parse_title_parts(title)
    year = year or t_year
    make = make or t_make
    model = model or t_model
    trim = trim or t_trim

    if make:
        make = _CANONICAL_MAKE.get(make.lower(), make)

    classify_input = f"{title} {make} {model} {trim} {extra_text}".strip()
    fuel_type = classify_fuel_type(classify_input, explicit_fuel=explicit_fuel)
    if not fuel_type:
        return None

    price = _parse_int(raw.get("price"), min_val=1500, max_val=500_000)
    mileage = _parse_int(raw.get("mileage"), min_val=0, max_val=500_000)
    url = urljoin(base_url, str(raw.get("url") or base_url).strip())
    vin = (str(raw.get("vin") or "").strip().upper()) or None
    if vin and not _VIN_RE.fullmatch(vin):
        m_vin = _VIN_RE.search(vin)
        vin = m_vin.group(1) if m_vin else None

    condition = _normalize_condition(
        raw=f"{raw.get('condition') or ''} {title}",
        url=url,
        mileage=mileage,
        default_cond=default_condition,
    )
    image_url = _normalize_image_url(raw.get("image_url"), base_url)
    stock_number = (str(raw.get("stock_number") or "").strip()) or None
    exterior_color = (str(raw.get("exterior_color") or "").strip()) or None
    drivetrain = (str(raw.get("drivetrain") or "").strip()) or None

    key_seed = vin or f"{dealer['id']}|{url}|{title}|{price}"
    vehicle_id = vin or hashlib.sha1(key_seed.encode("utf-8")).hexdigest()[:16]

    return {
        "id": vehicle_id,
        "dealer_id": dealer["id"],
        "dealer_name": dealer.get("name", ""),
        "dealer_city": dealer.get("city", ""),
        "dealer_county": dealer.get("county", ""),
        "dealer_address": dealer.get("address", ""),
        "dealer_phone": dealer.get("phone"),
        "dealer_website": dealer.get("website", ""),
        "url": url,
        "title": title,
        "year": year,
        "make": make,
        "model": model,
        "trim": trim,
        "condition": condition,
        "fuel_type": fuel_type,
        "price": price,
        "mileage": mileage,
        "vin": vin,
        "stock_number": stock_number,
        "exterior_color": exterior_color,
        "drivetrain": drivetrain,
        "image_url": image_url,
        "vxc_price_eligible": (price <= VXC_PRICE_CAP) if price is not None else None,
        "scraped_at": utc_now_iso(),
    }


def parse_json_ld_vehicles(
    soup: BeautifulSoup,
    base_url: str,
    dealer: Dict[str, Any],
    default_condition: str = "all",
) -> List[Dict[str, Any]]:
    """Extract EV/PHEV vehicles from Schema.org ``application/ld+json`` blocks."""
    results: List[Dict[str, Any]] = []
    vehicle_types = {"vehicle", "car", "automobile", "motorizedbicycle", "product"}

    for script in soup.find_all("script", attrs={"type": "application/ld+json"}):
        raw_text = script.string or script.get_text() or ""
        for obj in _iter_json_ld_objects(raw_text):
            raw_type = obj.get("@type")
            types = raw_type if isinstance(raw_type, list) else [raw_type]
            low_types = {str(t).lower() for t in types if t}
            if not (low_types & vehicle_types):
                continue

            # Skip generic non-vehicle Product objects unless they have vehicle fields.
            if low_types == {"product"} and not any(
                k in obj for k in ("vehicleIdentificationNumber", "modelDate", "fuelType", "mileageFromOdometer")
            ):
                continue

            offers = obj.get("offers")
            if isinstance(offers, list) and offers:
                offers = offers[0]
            offers = offers if isinstance(offers, dict) else {}

            brand = obj.get("brand") or obj.get("manufacturer")
            if isinstance(brand, dict):
                brand = brand.get("name", "")

            mileage_obj = obj.get("mileageFromOdometer")
            if isinstance(mileage_obj, dict):
                mileage_val = mileage_obj.get("value")
            else:
                mileage_val = mileage_obj

            fuel_val = obj.get("fuelType") or ""
            if isinstance(fuel_val, dict):
                fuel_val = fuel_val.get("name", "")
            if isinstance(fuel_val, list):
                fuel_val = " ".join(str(x) for x in fuel_val)

            engine = obj.get("vehicleEngine")
            engine_text = ""
            if isinstance(engine, dict):
                engine_text = f"{engine.get('name', '')} {engine.get('fuelType', '')}"
            elif isinstance(engine, str):
                engine_text = engine

            record = _build_vehicle_record(
                {
                    "title": obj.get("name") or obj.get("headline") or "",
                    "year": obj.get("vehicleModelDate") or obj.get("modelDate") or obj.get("productionDate"),
                    "make": brand or "",
                    "model": obj.get("model") or "",
                    "trim": obj.get("vehicleConfiguration") or "",
                    "price": offers.get("price") or offers.get("lowPrice") or obj.get("price"),
                    "mileage": mileage_val,
                    "vin": obj.get("vehicleIdentificationNumber") or obj.get("sku"),
                    "stock_number": obj.get("sku") if obj.get("vehicleIdentificationNumber") else None,
                    "fuel_raw": f"{fuel_val} {engine_text}".strip(),
                    "extra_text": f"{obj.get('description', '')} {obj.get('bodyType', '')}",
                    "condition": offers.get("itemCondition") or obj.get("itemCondition") or "",
                    "exterior_color": obj.get("color") or "",
                    "drivetrain": obj.get("driveWheelConfiguration") or "",
                    "url": offers.get("url") or obj.get("url") or base_url,
                    "image_url": obj.get("image"),
                },
                dealer=dealer,
                base_url=base_url,
                default_condition=default_condition,
            )
            if record:
                results.append(record)

    return results


def parse_embedded_json_vehicles(
    html: str,
    base_url: str,
    dealer: Dict[str, Any],
    default_condition: str = "all",
) -> List[Dict[str, Any]]:
    """Extract vehicles from common embedded JS state blobs (e.g., Dealer.com / Next.js)."""
    results: List[Dict[str, Any]] = []
    if not html:
        return results

    # Look for JSON objects that contain a "vin" key alongside price/make/model.
    vin_obj_pattern = re.compile(
        r'\{[^{}]{10,1200}"vin"\s*:\s*"([A-HJ-NPR-Z0-9]{17})"[^{}]{10,1200}\}',
        re.IGNORECASE,
    )
    for match in vin_obj_pattern.finditer(html):
        snippet = match.group(0)
        try:
            obj = json.loads(snippet)
        except json.JSONDecodeError:
            continue
        if not isinstance(obj, dict):
            continue

        title = obj.get("title") or obj.get("name") or ""
        if not title:
            title = " ".join(
                str(x) for x in (obj.get("year"), obj.get("make"), obj.get("model"), obj.get("trim")) if x
            )
        record = _build_vehicle_record(
            {
                "title": title,
                "year": obj.get("year") or obj.get("modelYear"),
                "make": obj.get("make") or "",
                "model": obj.get("model") or "",
                "trim": obj.get("trim") or "",
                "price": obj.get("price") or obj.get("internetPrice") or obj.get("salePrice") or obj.get("msrp"),
                "mileage": obj.get("mileage") or obj.get("odometer"),
                "vin": obj.get("vin"),
                "stock_number": obj.get("stockNumber") or obj.get("stock"),
                "fuel_raw": obj.get("fuelType") or obj.get("fuel") or "",
                "extra_text": f"{obj.get('engine', '')} {obj.get('bodyStyle', '')}",
                "condition": obj.get("type") or obj.get("condition") or obj.get("inventoryType") or "",
                "exterior_color": obj.get("exteriorColor") or obj.get("extColor") or "",
                "drivetrain": obj.get("driveLine") or obj.get("drivetrain") or "",
                "url": obj.get("link") or obj.get("url") or obj.get("vdpUrl") or base_url,
                "image_url": obj.get("image") or obj.get("imageUrl") or obj.get("thumbnail"),
            },
            dealer=dealer,
            base_url=base_url,
            default_condition=default_condition,
        )
        if record:
            results.append(record)

    return results


_CARD_SELECTORS = (
    "li.vehicle-card",
    ".vehicle-card",
    ".inventory-listing",
    ".srp-vehicle-card",
    ".vehicle-item",
    ".vehicle-card-details-container",
    ".hit",
    ".result-card",
    ".car-card",
    ".listing-item",
    "article.vehicle",
    "li.vehicle",
)


def _is_skeleton(el) -> bool:
    classes = el.get("class") or []
    return any("skeleton" in str(c).lower() for c in classes)


def _find_card_containers(soup: BeautifulSoup) -> List[Any]:
    """Locate real vehicle card containers, falling back to ancestors of ``[data-vin]``."""
    for selector in _CARD_SELECTORS:
        found = [el for el in soup.select(selector) if not _is_skeleton(el)]
        # Ensure at least one card has real text content (not empty loading shells).
        non_empty = [el for el in found if len(el.get_text(" ", strip=True)) >= 20]
        if non_empty:
            return non_empty

    # Fallback: locate enclosing card containers for [data-vin] elements (works on React/SPA sites).
    containers: List[Any] = []
    seen_ids: set = set()
    for el in soup.select("[data-vin]"):
        vin = str(el.get("data-vin") or "").strip()
        if not vin:
            continue
        candidate = el
        if el.name in ("a", "button", "span", "input", "img"):
            # Walk upward to find the card wrapper containing this vehicle's title/price.
            cur = el.parent
            for _ in range(6):
                if cur is None or cur.name in ("body", "html", "[document]"):
                    break
                distinct_vins = {
                    str(x.get("data-vin")).strip()
                    for x in cur.select("[data-vin]")
                    if x.get("data-vin")
                }
                if len(distinct_vins) > 1:
                    break
                if len(cur.get_text(" ", strip=True)) >= 30:
                    candidate = cur
                cur = cur.parent
        if id(candidate) not in seen_ids:
            seen_ids.add(id(candidate))
            containers.append(candidate)
    return containers


def _collect_data_attrs(card) -> Dict[str, str]:
    """Merge ``data-*`` vehicle attributes from the card itself and any nested ``[data-vin]`` tag."""
    merged: Dict[str, str] = {}
    sources = [card]
    nested_vin = card.select_one("[data-vin]")
    if nested_vin is not None and nested_vin is not card:
        sources.append(nested_vin)
    for src in sources:
        for k, v in (src.attrs or {}).items():
            if k.startswith("data-") and v and k not in merged:
                merged[k] = " ".join(v) if isinstance(v, list) else str(v)
    return merged


def parse_vehicle_cards(
    soup: BeautifulSoup,
    base_url: str,
    dealer: Dict[str, Any],
    default_condition: str = "all",
) -> List[Dict[str, Any]]:
    """Fallback DOM parser scanning common dealership vehicle card elements."""
    results: List[Dict[str, Any]] = []
    cards = _find_card_containers(soup)

    for card in cards:
        text = " ".join(card.get_text(" ", strip=True).split())
        if len(text) < 15:
            continue

        # Prefer structured HTML data-* attributes when available (Dealer.com / DealerOn / CapitalOne tags).
        attrs = _collect_data_attrs(card)
        vin = attrs.get("data-vin") or ""
        year = attrs.get("data-year") or ""
        make = attrs.get("data-make") or ""
        model = attrs.get("data-model") or ""
        trim = attrs.get("data-trim") or ""
        price = (
            attrs.get("data-price")
            or attrs.get("data-sales-price")
            or attrs.get("data-internetprice")
            or attrs.get("data-msrp")
            or ""
        )
        mileage = attrs.get("data-mileage") or ""
        fuel_raw = attrs.get("data-fueltype") or attrs.get("data-fuel") or ""
        condition = attrs.get("data-type") or attrs.get("data-condition") or ""
        stock_number = attrs.get("data-stock") or attrs.get("data-stocknumber") or ""
        exterior_color = attrs.get("data-extcolor") or attrs.get("data-color") or ""

        # Title & URL from heading or primary anchor inside card.
        title_el = card.select_one(
            "h2, h3, h4, .vehicle-card-title, .vehicle-title, .srp-vehicle-title, .title, "
            "a[href*='/used/'], a[href*='/new/'], a[href*='/certified/'], a[href*='/vehicle'], a[href*='/inventory/']"
        )
        title = title_el.get_text(" ", strip=True) if title_el else ""

        link_el = None
        if title_el is not None:
            link_el = title_el if title_el.name == "a" and title_el.get("href") else title_el.find("a", href=True)
        if link_el is None:
            for cand in card.find_all("a", href=True):
                href = str(cand.get("href") or "")
                if href and not href.startswith(("#", "javascript:", "tel:", "mailto:")) and "value-my-trade" not in href.lower():
                    link_el = cand
                    break
        url = str(link_el["href"]) if link_el and link_el.get("href") else base_url

        if not title or len(title) < 6:
            title = " ".join(str(x) for x in (year, make, model, trim) if x).strip()
        if not title:
            m_clean_title = re.search(
                r"\b(?:New|Used|Certified)?\s*(20\d{2}|199\d)\s+[A-Za-z][A-Za-z0-9\-\.\+\s/]{4,75}",
                text,
            )
            title = m_clean_title.group(0).strip() if m_clean_title else text[:100]

        if not price:
            for price_el in card.select(".price-value, .final-price, .internet-price, .vehicle-price, [class*='price']"):
                m_price = _PRICE_RE.search(price_el.get_text(" ", strip=True))
                if m_price:
                    price = m_price.group(1)
                    break
        if not price:
            m_price = _PRICE_RE.search(text)
            if m_price:
                price = m_price.group(1)

        if not mileage:
            m_miles = _MILEAGE_RE.search(text)
            if m_miles:
                mileage = m_miles.group(1)

        if not vin:
            m_vin = _VIN_RE.search(text)
            if m_vin:
                vin = m_vin.group(1)

        if not stock_number:
            m_stk = _STOCK_RE.search(text)
            if m_stk:
                stock_number = m_stk.group(1)

        drivetrain = ""
        m_dt = _DRIVETRAIN_RE.search(text)
        if m_dt:
            drivetrain = m_dt.group(1)

        img_el = card.find("img")
        image_url = None
        if img_el is not None:
            image_url = (
                img_el.get("data-src")
                or img_el.get("data-lazy-src")
                or img_el.get("data-original")
                or img_el.get("src")
            )

        record = _build_vehicle_record(
            {
                "title": title,
                "year": year,
                "make": make,
                "model": model,
                "trim": trim,
                "price": price,
                "mileage": mileage,
                "vin": vin,
                "stock_number": stock_number,
                "fuel_raw": fuel_raw,
                "extra_text": text[:400],
                "condition": condition,
                "exterior_color": exterior_color,
                "drivetrain": drivetrain,
                "url": url,
                "image_url": image_url,
            },
            dealer=dealer,
            base_url=base_url,
            default_condition=default_condition,
        )
        if record:
            results.append(record)

    return results


def parse_inventory_page(
    html: str,
    base_url: str,
    dealer: Dict[str, Any],
    default_condition: str = "all",
) -> List[Dict[str, Any]]:
    """Parse EV/PHEV vehicles using JSON-LD first, then embedded JSON and DOM cards."""
    if not html:
        return []
    soup = BeautifulSoup(html, "lxml")

    vehicles = parse_json_ld_vehicles(soup, base_url, dealer, default_condition=default_condition)
    if not vehicles:
        vehicles = parse_embedded_json_vehicles(html, base_url, dealer, default_condition=default_condition)
    if not vehicles:
        vehicles = parse_vehicle_cards(soup, base_url, dealer, default_condition=default_condition)
    return vehicles


def _dedupe_vehicles(vehicles: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    seen: Dict[str, Dict[str, Any]] = {}
    for v in vehicles:
        key = v.get("vin") or v.get("id")
        if key not in seen:
            seen[key] = v
        else:
            # Merge missing fields (e.g., if second source had price or image_url).
            existing = seen[key]
            for field in ("price", "mileage", "image_url", "trim", "stock_number", "exterior_color", "drivetrain"):
                if not existing.get(field) and v.get(field):
                    existing[field] = v[field]
            if existing.get("price") is not None:
                existing["vxc_price_eligible"] = existing["price"] <= VXC_PRICE_CAP
    return list(seen.values())


# ---------------------------------------------------------------------------
# Dealer Orchestration & Background Progress Tracking
# ---------------------------------------------------------------------------

def scrape_dealer(
    dealer: Dict[str, Any],
    allow_selenium: bool = True,
    driver=None,
    driver_pool: Optional[DriverPool] = None,
    session: Optional[requests.Session] = None,
    dealerships_path: str = DEALERSHIPS_PATH,
) -> Dict[str, Any]:
    """Scrape one dealership from ``dealerships.json`` and cache learned metadata."""
    website = dealer.get("website", "")
    dealer_id = dealer["id"]
    preferred_method = (dealer.get("fetch_method") or "auto").lower()
    force_selenium = preferred_method == "selenium"

    detected_platform = dealer.get("platform") or "unknown"
    discovered_phone = dealer.get("phone")
    working_targets: List[Dict[str, Any]] = list(dealer.get("inventory_urls") or [])
    method_used = "selenium" if force_selenium else "requests"
    last_error: Optional[str] = None
    all_vehicles: List[Dict[str, Any]] = []

    # Step 1: If we need phone, platform, or inventory URLs, fetch the homepage once.
    need_homepage = (not discovered_phone) or (detected_platform == "unknown") or (not working_targets)
    homepage_discovered_links: List[Dict[str, Any]] = []
    if need_homepage and website:
        try:
            home_html, home_url, home_method = fetch_page(
                website,
                force_selenium=force_selenium,
                allow_selenium=allow_selenium,
                driver=driver,
                driver_pool=driver_pool,
                session=session,
            )
            method_used = home_method
            home_soup = BeautifulSoup(home_html, "lxml")
            if not discovered_phone:
                discovered_phone = extract_dealer_phone(home_soup, home_html)
            if detected_platform == "unknown":
                detected_platform = detect_platform(home_html, home_url)
            if not working_targets:
                homepage_discovered_links = discover_inventory_links(home_soup, home_url)
        except Exception as exc:
            last_error = f"Homepage fetch failed: {exc}"

    # Refresh dealer copy with discovered phone so vehicle records include it.
    dealer_enriched = dict(dealer)
    if discovered_phone:
        dealer_enriched["phone"] = discovered_phone

    # Step 2: Build candidate inventory targets to scrape.
    if working_targets:
        targets = working_targets
    else:
        targets = build_platform_inventory_candidates(website, detected_platform)
        for link in homepage_discovered_links:
            if all(t["url"] != link["url"] for t in targets):
                targets.append(link)

    successful_targets: List[Dict[str, Any]] = []
    any_page_fetched = False

    # Cap probes if we're guessing generic URLs to keep scrape runtime reasonable.
    max_attempts = len(targets) if working_targets else min(len(targets), 4)
    for target in targets[:max_attempts]:
        t_url = target["url"]
        t_params = target.get("params") or None
        t_cond = target.get("condition", "all")

        try:
            html, final_url, used = fetch_page(
                t_url,
                params=t_params,
                force_selenium=force_selenium,
                allow_selenium=allow_selenium,
                driver=driver,
                driver_pool=driver_pool,
                session=session,
            )
            any_page_fetched = True
            method_used = used

            if not discovered_phone:
                soup_tmp = BeautifulSoup(html, "lxml")
                discovered_phone = extract_dealer_phone(soup_tmp, html)
                if discovered_phone:
                    dealer_enriched["phone"] = discovered_phone

            if detected_platform == "unknown":
                detected_platform = detect_platform(html, final_url)

            parsed = parse_inventory_page(html, final_url, dealer_enriched, default_condition=t_cond)

            # Automatic Selenium fallback if requests succeeded with HTML but yielded 0 vehicles
            # (typical for JS-hydrated SPAs like DealerInspire/Algolia or React inventory apps).
            if not parsed and used == "requests" and allow_selenium:
                try:
                    sel_html, sel_url = fetch_page_selenium(
                        t_url, params=t_params, driver=driver, driver_pool=driver_pool
                    )
                    sel_parsed = parse_inventory_page(sel_html, sel_url, dealer_enriched, default_condition=t_cond)
                    if sel_parsed:
                        parsed = sel_parsed
                        method_used = "selenium"
                        force_selenium = True
                    if not discovered_phone:
                        sel_soup = BeautifulSoup(sel_html, "lxml")
                        discovered_phone = extract_dealer_phone(sel_soup, sel_html)
                        if discovered_phone:
                            dealer_enriched["phone"] = discovered_phone
                except Exception as sel_exc:
                    last_error = f"Selenium fallback failed: {sel_exc}"

            if parsed:
                all_vehicles.extend(parsed)
                successful_targets.append(target)
        except Exception as exc:
            last_error = str(exc)
            continue

    deduped = _dedupe_vehicles(all_vehicles)

    # Clear transient error if we successfully fetched pages and parsed cleanly.
    final_error = None if (any_page_fetched or deduped) else last_error

    # Persist learned dealership metadata back into dealerships.json.
    learned_updates: Dict[str, Any] = {
        "last_scraped": utc_now_iso(),
        "last_status": "error" if final_error else "ok",
        "last_error": final_error,
        "last_vehicle_count": len(deduped),
    }
    if discovered_phone:
        learned_updates["phone"] = discovered_phone
    if detected_platform != "unknown":
        learned_updates["platform"] = detected_platform
    if method_used == "selenium" and (deduped or force_selenium):
        learned_updates["fetch_method"] = "selenium"
    elif method_used == "requests" and deduped and preferred_method == "auto":
        learned_updates["fetch_method"] = "requests"
    if successful_targets and not working_targets:
        learned_updates["inventory_urls"] = successful_targets

    update_dealer_metadata(dealer_id, learned_updates, db_path=dealerships_path)

    return {
        "dealer": dealer_enriched,
        "vehicles": deduped,
        "fetch_method_used": method_used,
        "error": final_error,
    }


class ScrapeStatus:
    """Thread-safe progress tracker for background scraping."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._state: Dict[str, Any] = {
            "running": False,
            "city": None,
            "completed": 0,
            "total": 0,
            "current_dealer": None,
            "vehicles_found": 0,
            "errors": 0,
            "started_at": None,
            "finished_at": None,
            "message": "Idle",
        }

    def snapshot(self) -> Dict[str, Any]:
        with self._lock:
            return dict(self._state)

    def start(self, total: int, city: Optional[str]) -> bool:
        with self._lock:
            if self._state["running"]:
                return False
            self._state.update(
                {
                    "running": True,
                    "city": city or "All Cities",
                    "completed": 0,
                    "total": total,
                    "current_dealer": None,
                    "vehicles_found": 0,
                    "errors": 0,
                    "started_at": utc_now_iso(),
                    "finished_at": None,
                    "message": f"Scraping {total} dealerships...",
                }
            )
            return True

    def update(self, **kwargs: Any) -> None:
        with self._lock:
            self._state.update(kwargs)

    def finish(self, message: str = "Complete") -> None:
        with self._lock:
            self._state.update(
                {
                    "running": False,
                    "current_dealer": None,
                    "finished_at": utc_now_iso(),
                    "message": message,
                }
            )


SCRAPE_STATUS = ScrapeStatus()


def run_scrape(
    city: Optional[str] = "Colorado Springs",
    dealer_filter: Optional[str] = None,
    limit: Optional[int] = None,
    allow_selenium: bool = True,
    dealerships_path: str = DEALERSHIPS_PATH,
    vehicles_path: str = VEHICLES_PATH,
    progress_callback: Optional[Callable[[str], None]] = None,
) -> Dict[str, Any]:
    """Scrape matching dealerships from ``dealerships.json`` and save ``vehicles.json``."""
    dealers_db = load_dealerships(dealerships_path)
    targets = filter_dealerships(dealers_db, city=city, dealer_filter=dealer_filter, active_only=True)
    if limit is not None and limit > 0:
        targets = targets[:limit]

    if not SCRAPE_STATUS.start(total=len(targets), city=city):
        return {"skipped": True, "reason": "Scrape already in progress"}

    vehicles_db = load_vehicles_db(vehicles_path)
    session = requests.Session()
    driver_pool = DriverPool(enabled=allow_selenium)
    total_found = 0
    error_count = 0

    def _log(msg: str) -> None:
        if progress_callback:
            progress_callback(msg)
        else:
            print(msg, flush=True)

    try:
        _log(f"Starting EV/PHEV scrape for {len(targets)} dealership(s) (city={city or 'All'})...")
        for idx, dealer in enumerate(targets, start=1):
            SCRAPE_STATUS.update(
                current_dealer=dealer["name"],
                completed=idx - 1,
                message=f"[{idx}/{len(targets)}] Scraping {dealer['name']}...",
            )

            result = scrape_dealer(
                dealer=dealer,
                allow_selenium=allow_selenium,
                driver_pool=driver_pool,
                session=session,
                dealerships_path=dealerships_path,
            )

            count = len(result["vehicles"])
            total_found += count
            if result["error"]:
                error_count += 1
                _log(f"  [{idx}/{len(targets)}] {dealer['name']}: ERROR ({result['error'][:90]})")
            else:
                phone_note = f" | {result['dealer'].get('phone')}" if result["dealer"].get("phone") else ""
                _log(
                    f"  [{idx}/{len(targets)}] {dealer['name']}: {count} EV/PHEV "
                    f"[{result['fetch_method_used']}]{phone_note}"
                )

            upsert_dealer_vehicles(
                vehicles_db,
                dealer=result["dealer"],
                listings=result["vehicles"],
                fetch_method_used=result["fetch_method_used"],
                error=result["error"],
            )
            save_vehicles_db(vehicles_db, vehicles_path)

            SCRAPE_STATUS.update(
                completed=idx,
                vehicles_found=total_found,
                errors=error_count,
            )

        summary = (
            f"Finished scraping {len(targets)} dealership(s): "
            f"{total_found} EV/PHEV found, {error_count} error(s)."
        )
        _log(summary)
        SCRAPE_STATUS.finish(summary)
        return {
            "skipped": False,
            "dealers_scraped": len(targets),
            "vehicles_found": total_found,
            "errors": error_count,
        }
    finally:
        session.close()
        driver_pool.close()
