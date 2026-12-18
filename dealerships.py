"""Sync and cache Vehicle Exchange Colorado (VXC) participating dealerships.

Fetches the official VXC participating dealerships Google Sheet as CSV,
parses all eligible Colorado dealerships, and caches them in ``dealerships.json``.
When the spreadsheet changes, ``dealerships.json`` is updated while preserving
cached/learned scraping metadata (phone number, fetch method, platform, and
discovered or customized inventory URLs).
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import re
import threading
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse, urlunparse

import requests

from dealer_overrides import get_domain_override

VXC_SHEET_ID = "1G-nzeJoPgiBLMnGAeZNzFGHpmBbSRfVzNkSfIdHf8dg"
VXC_SHEET_VIEW_URL = f"https://drive.google.com/file/d/{VXC_SHEET_ID}/view"
VXC_SHEET_CSV_URL = f"https://docs.google.com/spreadsheets/d/{VXC_SHEET_ID}/export?format=csv"
DEALERSHIPS_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "dealerships.json")

_FILE_LOCK = threading.RLock()

REQUEST_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "text/csv,text/plain;q=0.9,*/*;q=0.8",
}

_STATE_ZIP_RE = re.compile(r"\b([A-Z]{2})\s+(\d{5})(?:-\d{4})?\b")
_ZIP_RE = re.compile(r"\b(80\d{3}|81\d{3})\b")


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def atomic_write_json(path: str, payload: Dict[str, Any]) -> None:
    """Safely write JSON via temp file + atomic replace."""
    with _FILE_LOCK:
        parent = os.path.dirname(os.path.abspath(path))
        if parent:
            os.makedirs(parent, exist_ok=True)
        tmp_path = f"{path}.tmp.{os.getpid()}.{threading.get_ident()}"
        with open(tmp_path, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, indent=2, ensure_ascii=False)
            fh.write("\n")
        os.replace(tmp_path, path)


def normalize_website_url(raw_url: str) -> str:
    """Normalize dealership website URLs from the spreadsheet."""
    cleaned = (raw_url or "").strip()
    if not cleaned:
        return ""
    if not re.match(r"^https?://", cleaned, flags=re.IGNORECASE):
        cleaned = f"https://{cleaned}"
    parsed = urlparse(cleaned)
    scheme = (parsed.scheme or "https").lower()
    netloc = (parsed.netloc or "").lower().strip()
    path = parsed.path or "/"
    return urlunparse((scheme, netloc, path, "", parsed.query, ""))


def parse_state_zip(address: str) -> Tuple[str, str]:
    """Extract state and 5-digit ZIP code from a Colorado dealership address."""
    text = (address or "").strip()
    match = _STATE_ZIP_RE.search(text)
    if match:
        return match.group(1), match.group(2)
    zip_match = _ZIP_RE.search(text)
    if zip_match:
        return "CO", zip_match.group(1)
    return "CO", ""


def slugify(text: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")
    return slug or "dealer"


def make_dealer_id(name: str, city: str, address: str, existing_ids: set) -> str:
    """Create a deterministic, unique dealership ID."""
    base = slugify(f"{name}-{city}")
    if base not in existing_ids:
        return base
    _, zip_code = parse_state_zip(address)
    if zip_code:
        candidate = f"{base}-{zip_code}"
        if candidate not in existing_ids:
            return candidate
    short_hash = hashlib.sha1(f"{name}|{city}|{address}".encode("utf-8")).hexdigest()[:6]
    return f"{base}-{short_hash}"


def _empty_dealerships_db() -> Dict[str, Any]:
    return {
        "metadata": {
            "source_url": VXC_SHEET_VIEW_URL,
            "csv_export_url": VXC_SHEET_CSV_URL,
            "last_checked": None,
            "last_updated": None,
            "sheet_sha256": None,
            "total_dealers": 0,
            "active_dealers": 0,
        },
        "dealerships": {},
    }


def load_dealerships(db_path: str = DEALERSHIPS_PATH) -> Dict[str, Any]:
    """Load ``dealerships.json`` from disk or return an empty initialized schema."""
    with _FILE_LOCK:
        if not os.path.exists(db_path):
            return _empty_dealerships_db()
        try:
            with open(db_path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            if not isinstance(data, dict) or "dealerships" not in data:
                return _empty_dealerships_db()
            data.setdefault("metadata", {})
            return data
        except (OSError, json.JSONDecodeError):
            return _empty_dealerships_db()


def save_dealerships(data: Dict[str, Any], db_path: str = DEALERSHIPS_PATH) -> None:
    """Persist ``dealerships.json`` to disk."""
    dealers = data.get("dealerships", {})
    meta = data.setdefault("metadata", {})
    meta.setdefault("source_url", VXC_SHEET_VIEW_URL)
    meta.setdefault("csv_export_url", VXC_SHEET_CSV_URL)
    meta["total_dealers"] = len(dealers)
    meta["active_dealers"] = sum(1 for d in dealers.values() if d.get("active", True))
    atomic_write_json(db_path, data)


def fetch_vxc_sheet_csv(csv_url: str = VXC_SHEET_CSV_URL, timeout: int = 25) -> str:
    """Download the latest VXC participating dealerships CSV from Google Sheets."""
    resp = requests.get(csv_url, headers=REQUEST_HEADERS, timeout=timeout)
    resp.raise_for_status()
    resp.encoding = resp.encoding or "utf-8"
    return resp.text


def _find_column_index(headers: List[str], keywords: Tuple[str, ...], fallback: int) -> int:
    for idx, col in enumerate(headers):
        low = col.lower()
        if any(k in low for k in keywords):
            return idx
    return fallback


def parse_vxc_csv(csv_text: str) -> Tuple[List[Dict[str, Any]], str]:
    """Parse VXC CSV text into normalized dealer records and a canonical SHA-256 hash."""
    reader = csv.reader(io.StringIO(csv_text.lstrip("\ufeff")))
    rows = [r for r in reader if any(cell.strip() for cell in r)]
    if not rows:
        return [], ""

    header = [c.strip() for c in rows[0]]
    name_idx = _find_column_index(header, ("dealer", "name", "agencias"), 0)
    county_idx = _find_column_index(header, ("county", "condado"), 1)
    city_idx = _find_column_index(header, ("city", "ciudad"), 2)
    addr_idx = _find_column_index(header, ("address", "direcci"), 3)
    url_idx = _find_column_index(header, ("website", "url", "enlace"), 4)
    phone_idx = _find_column_index(header, ("phone", "tel"), -1)

    parsed: List[Dict[str, Any]] = []
    seen_ids: set = set()
    canonical_rows: List[Tuple[str, ...]] = []

    for row in rows[1:]:
        def _get(idx: int) -> str:
            if idx < 0 or idx >= len(row):
                return ""
            return " ".join(row[idx].split()).strip()

        name = _get(name_idx)
        city = _get(city_idx)
        county = _get(county_idx)
        address = _get(addr_idx)
        website = normalize_website_url(_get(url_idx))
        phone = _get(phone_idx) if phone_idx >= 0 else ""

        if not name or not website:
            continue

        state, zip_code = parse_state_zip(address)
        dealer_id = make_dealer_id(name, city, address, seen_ids)
        seen_ids.add(dealer_id)

        canonical_rows.append((dealer_id, name, county, city, address, website, phone))
        parsed.append(
            {
                "id": dealer_id,
                "name": name,
                "county": county,
                "city": city,
                "state": state,
                "zip": zip_code,
                "address": address,
                "phone": phone or None,
                "website": website,
            }
        )

    canonical_payload = json.dumps(canonical_rows, sort_keys=True, ensure_ascii=False)
    sheet_hash = hashlib.sha256(canonical_payload.encode("utf-8")).hexdigest()
    return parsed, sheet_hash


def sync_dealerships(
    db_path: str = DEALERSHIPS_PATH,
    csv_url: str = VXC_SHEET_CSV_URL,
    force: bool = False,
) -> Dict[str, Any]:
    """Sync ``dealerships.json`` with the VXC Google Sheet if changes are detected.

    Returns a summary dict: ``{"changed": bool, "added": int, "updated": int,
    "deactivated": int, "total_active": int, "error": Optional[str], "data": dict}``.
    """
    existing_db = load_dealerships(db_path)
    now = utc_now_iso()

    try:
        csv_text = fetch_vxc_sheet_csv(csv_url=csv_url)
        sheet_dealers, sheet_hash = parse_vxc_csv(csv_text)
    except Exception as exc:
        return {
            "changed": False,
            "added": 0,
            "updated": 0,
            "deactivated": 0,
            "total_active": sum(
                1 for d in existing_db.get("dealerships", {}).values() if d.get("active", True)
            ),
            "error": str(exc),
            "data": existing_db,
        }

    old_hash = existing_db.get("metadata", {}).get("sheet_sha256")
    if not force and old_hash == sheet_hash and existing_db.get("dealerships"):
        existing_db["metadata"]["last_checked"] = now
        save_dealerships(existing_db, db_path)
        return {
            "changed": False,
            "added": 0,
            "updated": 0,
            "deactivated": 0,
            "total_active": existing_db["metadata"]["active_dealers"],
            "error": None,
            "data": existing_db,
        }

    existing_dealers = existing_db.get("dealerships", {})
    merged: Dict[str, Dict[str, Any]] = {}
    added = 0
    updated = 0
    deactivated = 0

    for row in sheet_dealers:
        dealer_id = row["id"]
        prev = existing_dealers.get(dealer_id)
        override = get_domain_override(row["website"], zip_code=row.get("zip", ""))

        if prev is None:
            added += 1
            merged[dealer_id] = {
                "id": dealer_id,
                "name": row["name"],
                "county": row["county"],
                "city": row["city"],
                "state": row["state"],
                "zip": row["zip"],
                "address": row["address"],
                "phone": row["phone"],
                "website": row["website"],
                "active": True,
                "fetch_method": override.get("fetch_method", "auto"),
                "platform": override.get("platform", "unknown"),
                "inventory_urls": override.get("inventory_urls", []),
                "last_scraped": None,
                "last_status": None,
                "last_error": None,
                "last_vehicle_count": 0,
            }
        else:
            changed_fields = any(
                prev.get(k) != row.get(k)
                for k in ("name", "county", "city", "state", "zip", "address", "website")
            ) or not prev.get("active", True)
            if changed_fields:
                updated += 1
            entry = dict(prev)
            entry.update(
                {
                    "id": dealer_id,
                    "name": row["name"],
                    "county": row["county"],
                    "city": row["city"],
                    "state": row["state"],
                    "zip": row["zip"],
                    "address": row["address"],
                    "website": row["website"],
                    "active": True,
                }
            )
            if row.get("phone"):
                entry["phone"] = row["phone"]
            entry.setdefault("phone", None)
            entry.setdefault("fetch_method", override.get("fetch_method", "auto"))
            entry.setdefault("platform", override.get("platform", "unknown"))
            entry.setdefault("inventory_urls", override.get("inventory_urls", []))
            entry.setdefault("last_scraped", None)
            entry.setdefault("last_status", None)
            entry.setdefault("last_error", None)
            entry.setdefault("last_vehicle_count", 0)
            merged[dealer_id] = entry

    # Keep previously cached dealers that dropped off the sheet marked inactive.
    for dealer_id, prev in existing_dealers.items():
        if dealer_id not in merged:
            entry = dict(prev)
            if entry.get("active", True):
                deactivated += 1
            entry["active"] = False
            merged[dealer_id] = entry

    existing_db["dealerships"] = dict(sorted(merged.items(), key=lambda kv: (kv[1]["city"], kv[1]["name"])))
    meta = existing_db.setdefault("metadata", {})
    meta["source_url"] = VXC_SHEET_VIEW_URL
    meta["csv_export_url"] = csv_url
    meta["last_checked"] = now
    meta["last_updated"] = now
    meta["sheet_sha256"] = sheet_hash
    save_dealerships(existing_db, db_path)

    return {
        "changed": True,
        "added": added,
        "updated": updated,
        "deactivated": deactivated,
        "total_active": existing_db["metadata"]["active_dealers"],
        "error": None,
        "data": existing_db,
    }


def update_dealer_metadata(
    dealer_id: str,
    updates: Dict[str, Any],
    db_path: str = DEALERSHIPS_PATH,
) -> None:
    """Update cached scraping metadata (phone, fetch_method, platform, etc.) for one dealer."""
    nullable_keys = {"last_error", "last_status"}
    with _FILE_LOCK:
        db = load_dealerships(db_path)
        dealer = db.get("dealerships", {}).get(dealer_id)
        if not dealer:
            return
        for key, value in updates.items():
            if value is not None or key in nullable_keys:
                dealer[key] = value
        save_dealerships(db, db_path)


def filter_dealerships(
    db: Dict[str, Any],
    city: Optional[str] = None,
    dealer_filter: Optional[str] = None,
    active_only: bool = True,
) -> List[Dict[str, Any]]:
    """Return a sorted list of dealerships matching optional city / name filters."""
    results: List[Dict[str, Any]] = []
    city_low = (city or "").strip().lower()
    dealer_low = (dealer_filter or "").strip().lower()

    for dealer in db.get("dealerships", {}).values():
        if active_only and not dealer.get("active", True):
            continue
        if city_low and city_low != "all":
            if (dealer.get("city") or "").strip().lower() != city_low:
                continue
        if dealer_low:
            haystack = f"{dealer.get('id', '')} {dealer.get('name', '')} {dealer.get('website', '')}".lower()
            if dealer_low not in haystack:
                continue
        results.append(dealer)

    results.sort(key=lambda d: ((d.get("city") or "").lower(), (d.get("name") or "").lower()))
    return results


def list_cities(db: Dict[str, Any], active_only: bool = True) -> List[Tuple[str, int]]:
    """Return ``(city, count)`` pairs sorted alphabetically."""
    counts: Dict[str, int] = {}
    for dealer in db.get("dealerships", {}).values():
        if active_only and not dealer.get("active", True):
            continue
        city = (dealer.get("city") or "").strip()
        if city:
            counts[city] = counts.get(city, 0) + 1
    return sorted(counts.items(), key=lambda kv: kv[0].lower())
