"""Vehicle Exchange Colorado (VXC) EV/PHEV Car Search — CLI & Web Viewer.

Uses Python's standard library only for the HTTP server and HTML/CSS UI
(no Flask/FastAPI, zero JavaScript required). On startup, syncs eligible
dealerships from the official VXC Google Sheet into ``dealerships.json``,
serves ``vehicles.json`` immediately on ``http://127.0.0.1:5000``, and runs
inventory scraping in a background thread.
"""

from __future__ import annotations

import argparse
import html
import json
import logging
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, urlencode, urlparse

from dealerships import (
    DEALERSHIPS_PATH,
    DEFAULT_LOG_PATH,
    DEFAULT_UPDATE_INTERVAL_HOURS,
    VXC_SHEET_VIEW_URL,
    configure_logging,
    filter_dealerships,
    list_cities,
    load_dealerships,
    sync_dealerships,
)
from scraper import (
    SCRAPE_STATUS,
    VEHICLES_PATH,
    VXC_PRICE_CAP,
    load_vehicles_db,
    partition_stale_dealers,
    run_scrape,
)

http_logger = logging.getLogger("vxc.http")


def _escape(val: Any) -> str:
    return html.escape("" if val is None else str(val), quote=True)


def _format_price(price: Optional[int]) -> str:
    if price is None:
        return "Contact Dealer"
    return f"${price:,}"


def _format_mileage(mileage: Optional[int]) -> str:
    if mileage is None:
        return "—"
    return f"{mileage:,} mi"


def _parse_optional_int(raw: str) -> Optional[int]:
    cleaned = (raw or "").strip().replace(",", "").replace("$", "")
    if not cleaned:
        return None
    try:
        val = int(float(cleaned))
        return val if val >= 0 else None
    except ValueError:
        return None


def filter_vehicles(
    vehicles: List[Dict[str, Any]],
    city_query: str = "",
    dealer_query: str = "",
    fuel_query: str = "",
    condition_query: str = "",
    max_price: Optional[int] = None,
    max_mileage: Optional[int] = None,
    vxc_cap_only: bool = False,
    search_query: str = "",
    sort_by: str = "price_asc",
) -> List[Dict[str, Any]]:
    """Filter and sort vehicle listings from ``vehicles.json``."""
    city_low = (city_query or "").strip().lower()
    dealer_low = (dealer_query or "").strip().lower()
    fuel_up = (fuel_query or "").strip().upper()
    cond_low = (condition_query or "").strip().lower()
    q_low = (search_query or "").strip().lower()

    effective_max_price = max_price
    if vxc_cap_only:
        effective_max_price = min(effective_max_price, VXC_PRICE_CAP) if effective_max_price is not None else VXC_PRICE_CAP

    matched: List[Dict[str, Any]] = []
    for v in vehicles:
        if city_low and city_low != "all":
            if (v.get("dealer_city") or "").strip().lower() != city_low:
                continue
        if dealer_low:
            if (v.get("dealer_id") or "").lower() != dealer_low and dealer_low not in (v.get("dealer_name") or "").lower():
                continue
        if fuel_up in ("EV", "PHEV"):
            if (v.get("fuel_type") or "").upper() != fuel_up:
                continue
        if cond_low in ("new", "used"):
            if (v.get("condition") or "").lower() != cond_low:
                continue
        if effective_max_price is not None:
            price = v.get("price")
            if price is None or price > effective_max_price:
                continue
        if max_mileage is not None:
            mileage = v.get("mileage")
            if mileage is None or mileage > max_mileage:
                continue
        if q_low:
            haystack = " ".join(
                str(v.get(k) or "")
                for k in (
                    "title", "year", "make", "model", "trim", "vin",
                    "stock_number", "exterior_color", "drivetrain",
                    "dealer_name", "dealer_city", "fuel_type",
                )
            ).lower()
            if not all(term in haystack for term in q_low.split()):
                continue
        matched.append(v)

    if sort_by == "price_desc":
        matched.sort(key=lambda v: (v.get("price") is None, -(v.get("price") or 0), v.get("title") or ""))
    elif sort_by == "mileage_asc":
        matched.sort(key=lambda v: (v.get("mileage") is None, v.get("mileage") or 0, v.get("price") or 10**9))
    elif sort_by == "year_desc":
        matched.sort(key=lambda v: (-(v.get("year") or 0), v.get("price") is None, v.get("price") or 0))
    elif sort_by == "dealer_asc":
        matched.sort(key=lambda v: ((v.get("dealer_name") or "").lower(), v.get("price") is None, v.get("price") or 0))
    else:  # price_asc
        matched.sort(key=lambda v: (v.get("price") is None, v.get("price") or 0, v.get("mileage") or 10**9))

    return matched


_CSS = """
:root {
  --bg: #0f172a;
  --surface: #1e293b;
  --surface-2: #273449;
  --border: #334155;
  --text: #f1f5f9;
  --muted: #94a3b8;
  --accent: #38bdf8;
  --ev: #10b981;
  --phev: #3b82f6;
  --warn: #f59e0b;
  --danger: #ef4444;
  --radius: 12px;
}
* { box-sizing: border-box; }
body {
  margin: 0;
  font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Inter, sans-serif;
  background: var(--bg);
  color: var(--text);
  line-height: 1.5;
}
a { color: var(--accent); text-decoration: none; }
a:hover { text-decoration: underline; }
.container { max-width: 1360px; margin: 0 auto; padding: 20px; }
header.topbar {
  display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center;
  gap: 16px; padding-bottom: 16px; border-bottom: 1px solid var(--border); margin-bottom: 20px;
}
.brand h1 { margin: 0; font-size: 1.55rem; letter-spacing: -0.02em; }
.brand p { margin: 4px 0 0; color: var(--muted); font-size: 0.9rem; }
.actions { display: flex; flex-wrap: wrap; gap: 10px; align-items: center; }
.btn {
  display: inline-block; padding: 9px 14px; border-radius: 8px; border: 1px solid var(--border);
  background: var(--surface); color: var(--text); font-size: 0.88rem; font-weight: 600; cursor: pointer;
}
.btn:hover { background: var(--surface-2); text-decoration: none; }
.btn-primary { background: #0284c7; border-color: #0284c7; color: #fff; }
.btn-primary:hover { background: #0369a1; }
.status-banner {
  background: rgba(56, 189, 248, 0.12); border: 1px solid rgba(56, 189, 248, 0.35);
  border-radius: var(--radius); padding: 12px 16px; margin-bottom: 18px;
  display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center; gap: 10px;
  font-size: 0.92rem;
}
.status-banner.idle-notice {
  background: rgba(16, 185, 129, 0.10); border-color: rgba(16, 185, 129, 0.3);
}
.stats-grid {
  display: grid; grid-template-columns: repeat(auto-fit, minmax(170px, 1fr));
  gap: 12px; margin-bottom: 20px;
}
.stat-card {
  background: var(--surface); border: 1px solid var(--border); border-radius: var(--radius);
  padding: 14px 16px;
}
.stat-label { font-size: 0.78rem; text-transform: uppercase; letter-spacing: 0.06em; color: var(--muted); }
.stat-value { font-size: 1.5rem; font-weight: 700; margin-top: 4px; }
.stat-sub { font-size: 0.8rem; color: var(--muted); margin-top: 2px; }
form.filters {
  background: var(--surface); border: 1px solid var(--border); border-radius: var(--radius);
  padding: 16px; margin-bottom: 22px;
  display: grid; grid-template-columns: repeat(auto-fit, minmax(165px, 1fr)); gap: 12px; align-items: end;
}
.field label { display: block; font-size: 0.78rem; color: var(--muted); margin-bottom: 5px; font-weight: 600; }
.field input[type="text"], .field input[type="number"], .field select {
  width: 100%; padding: 8px 10px; border-radius: 8px; border: 1px solid var(--border);
  background: var(--bg); color: var(--text); font-size: 0.9rem;
}
.field-check { display: flex; align-items: center; gap: 8px; padding-bottom: 8px; font-size: 0.88rem; }
.filter-actions { display: flex; gap: 8px; }
.cards-grid {
  display: grid; grid-template-columns: repeat(auto-fill, minmax(310px, 1fr)); gap: 18px;
}
.card {
  background: var(--surface); border: 1px solid var(--border); border-radius: var(--radius);
  overflow: hidden; display: flex; flex-direction: column;
}
.card-media {
  position: relative; width: 100%; aspect-ratio: 16 / 10; background: #0b1220;
  display: flex; align-items: center; justify-content: center; overflow: hidden;
}
.card-media img { width: 100%; height: 100%; object-fit: cover; display: block; }
.card-placeholder { color: var(--muted); font-size: 0.85rem; text-align: center; padding: 12px; }
.badges { position: absolute; top: 10px; left: 10px; display: flex; flex-wrap: wrap; gap: 6px; }
.badge {
  display: inline-block; padding: 3px 8px; border-radius: 999px; font-size: 0.72rem;
  font-weight: 700; letter-spacing: 0.03em; background: rgba(15, 23, 42, 0.85); color: #fff;
  border: 1px solid rgba(255,255,255,0.15);
}
.badge-ev { background: var(--ev); color: #052e16; border-color: transparent; }
.badge-phev { background: var(--phev); color: #eff6ff; border-color: transparent; }
.badge-new { background: #a855f7; color: #fff; border-color: transparent; }
.badge-used { background: #475569; color: #f8fafc; border-color: transparent; }
.badge-vxc { background: rgba(16, 185, 129, 0.18); color: #6ee7b7; border-color: rgba(16, 185, 129, 0.45); }
.card-body { padding: 14px 16px; display: flex; flex-direction: column; gap: 10px; flex: 1; }
.card-title { margin: 0; font-size: 1.04rem; line-height: 1.3; }
.card-title a { color: var(--text); }
.card-title a:hover { color: var(--accent); }
.price-row { display: flex; justify-content: space-between; align-items: baseline; gap: 10px; }
.price { font-size: 1.35rem; font-weight: 800; color: #38bdf8; }
.mileage { font-size: 0.92rem; color: var(--muted); font-weight: 600; }
.specs { display: flex; flex-wrap: wrap; gap: 6px; }
.chip {
  font-size: 0.76rem; color: var(--muted); background: var(--bg);
  border: 1px solid var(--border); border-radius: 6px; padding: 2px 7px;
}
.dealer-box {
  margin-top: auto; padding-top: 10px; border-top: 1px solid var(--border);
  font-size: 0.83rem; color: var(--muted); display: flex; flex-direction: column; gap: 3px;
}
.dealer-box strong { color: var(--text); font-size: 0.88rem; }
.card-footer-links { display: flex; justify-content: space-between; align-items: center; margin-top: 6px; }
details.dealer-group, details.directory {
  background: var(--surface); border: 1px solid var(--border); border-radius: var(--radius);
  padding: 12px 16px; margin-bottom: 16px;
}
details summary { cursor: pointer; font-weight: 700; font-size: 1rem; list-style: none; display: flex; justify-content: space-between; align-items: center; gap: 12px; }
details summary::-webkit-details-marker { display: none; }
.summary-meta { font-size: 0.84rem; color: var(--muted); font-weight: 400; }
.group-content { margin-top: 14px; }
table.dir-table { width: 100%; border-collapse: collapse; margin-top: 12px; font-size: 0.85rem; }
table.dir-table th, table.dir-table td {
  text-align: left; padding: 8px 10px; border-bottom: 1px solid var(--border); vertical-align: top;
}
table.dir-table th { color: var(--muted); font-size: 0.76rem; text-transform: uppercase; letter-spacing: 0.05em; }
.table-wrap { overflow-x: auto; }
.pill-ok { color: #6ee7b7; font-weight: 600; }
.pill-err { color: #fca5a5; font-weight: 600; }
.empty-state {
  background: var(--surface); border: 1px dashed var(--border); border-radius: var(--radius);
  padding: 36px 20px; text-align: center; color: var(--muted);
}
footer.site-footer {
  margin-top: 32px; padding-top: 16px; border-top: 1px solid var(--border);
  color: var(--muted); font-size: 0.82rem; display: flex; flex-wrap: wrap; justify-content: space-between; gap: 10px;
}
"""


def _render_vehicle_card(v: Dict[str, Any]) -> str:
    title = _escape(v.get("title") or f"{v.get('year') or ''} {v.get('make') or ''} {v.get('model') or ''}".strip())
    url = _escape(v.get("url") or v.get("dealer_website") or "#")
    img = v.get("image_url")
    fuel = (v.get("fuel_type") or "EV").upper()
    fuel_cls = "badge-phev" if fuel == "PHEV" else "badge-ev"
    cond = (v.get("condition") or "Used")
    cond_cls = "badge-new" if cond.lower() == "new" else "badge-used"

    vxc_badge = ""
    if v.get("vxc_price_eligible") is True:
        vxc_badge = '<span class="badge badge-vxc">&le; $80k VXC Cap</span>'

    if img:
        media_inner = f'<img src="{_escape(img)}" alt="{title}" loading="lazy">'
    else:
        media_inner = f'<div class="card-placeholder">{_escape(v.get("make") or "EV/PHEV")}<br>{_escape(v.get("model") or "No photo")}</div>'

    specs: List[str] = []
    if v.get("year"):
        specs.append(f'<span class="chip">{_escape(v["year"])}</span>')
    if v.get("drivetrain"):
        specs.append(f'<span class="chip">{_escape(v["drivetrain"])}</span>')
    if v.get("exterior_color"):
        specs.append(f'<span class="chip">{_escape(v["exterior_color"])}</span>')
    if v.get("stock_number"):
        specs.append(f'<span class="chip">Stock #{_escape(v["stock_number"])}</span>')
    if v.get("vin"):
        specs.append(f'<span class="chip">VIN {_escape(v["vin"])}</span>')

    phone = v.get("dealer_phone")
    phone_html = ""
    if phone:
        tel_href = "".join(ch for ch in str(phone) if ch.isdigit() or ch == "+")
        phone_html = f'<div><a href="tel:{_escape(tel_href)}">{_escape(phone)}</a></div>'

    return f"""
    <article class="card">
      <a class="card-media" href="{url}" target="_blank" rel="noopener noreferrer">
        {media_inner}
        <div class="badges">
          <span class="badge {fuel_cls}">{_escape(fuel)}</span>
          <span class="badge {cond_cls}">{_escape(cond)}</span>
          {vxc_badge}
        </div>
      </a>
      <div class="card-body">
        <h3 class="card-title"><a href="{url}" target="_blank" rel="noopener noreferrer">{title}</a></h3>
        <div class="price-row">
          <span class="price">{_escape(_format_price(v.get("price")))}</span>
          <span class="mileage">{_escape(_format_mileage(v.get("mileage")))}</span>
        </div>
        <div class="specs">{"".join(specs)}</div>
        <div class="dealer-box">
          <strong>{_escape(v.get("dealer_name") or "")}</strong>
          <div>{_escape(v.get("dealer_address") or v.get("dealer_city") or "")}</div>
          {phone_html}
          <div class="card-footer-links">
            <a href="{url}" target="_blank" rel="noopener noreferrer">View Listing &rarr;</a>
            <a href="{_escape(v.get('dealer_website') or '#')}" target="_blank" rel="noopener noreferrer">Dealer Site</a>
          </div>
        </div>
      </div>
    </article>
    """


def render_inventory_html(
    dealers_db: Dict[str, Any],
    vehicles_db: Dict[str, Any],
    scrape_status: Dict[str, Any],
    default_city: str = "Colorado Springs",
    query_params: Optional[Dict[str, str]] = None,
    flash_message: str = "",
    serve_only: bool = False,
) -> str:
    """Render the complete HTML5 + CSS dashboard with zero JavaScript."""
    qp = query_params or {}
    city_q = qp.get("city", default_city)
    dealer_q = qp.get("dealer", "")
    fuel_q = qp.get("fuel", "")
    cond_q = qp.get("condition", "")
    max_price_raw = qp.get("max_price", "")
    max_mileage_raw = qp.get("max_mileage", "")
    vxc_cap_only = qp.get("vxc_cap", "") in ("1", "true", "on")
    search_q = qp.get("q", "")
    sort_by = qp.get("sort", "price_asc")
    view_mode = qp.get("view", "cards")

    max_price = _parse_optional_int(max_price_raw)
    max_mileage = _parse_optional_int(max_mileage_raw)

    all_vehicles = vehicles_db.get("vehicles", [])
    filtered = filter_vehicles(
        all_vehicles,
        city_query=city_q,
        dealer_query=dealer_q,
        fuel_query=fuel_q,
        condition_query=cond_q,
        max_price=max_price,
        max_mileage=max_mileage,
        vxc_cap_only=vxc_cap_only,
        search_query=search_q,
        sort_by=sort_by,
    )

    ev_count = sum(1 for v in filtered if (v.get("fuel_type") or "").upper() == "EV")
    phev_count = sum(1 for v in filtered if (v.get("fuel_type") or "").upper() == "PHEV")

    city_dealers = filter_dealerships(dealers_db, city=city_q, active_only=True)
    cities = list_cities(dealers_db, active_only=True)

    # Banner for background scrape progress or flash message.
    banner_html = ""
    if not serve_only and scrape_status.get("running"):
        banner_html = f"""
        <div class="status-banner">
          <div>
            <strong>Scraping in progress:</strong> {_escape(scrape_status.get("message") or "")}
            ({scrape_status.get("completed", 0)}/{scrape_status.get("total", 0)} dealers &middot;
            {scrape_status.get("vehicles_found", 0)} EV/PHEV found so far)
          </div>
          <a class="btn" href="/?{_escape(urlencode({k: v for k, v in qp.items() if v}))}">Reload Progress</a>
        </div>
        """
    elif flash_message:
        banner_html = f'<div class="status-banner idle-notice"><div>{_escape(flash_message)}</div></div>'

    # City select options
    city_options = [f'<option value="all"{" selected" if city_q.lower() == "all" else ""}>All Colorado Cities ({dealers_db.get("metadata", {}).get("active_dealers", 0)})</option>']
    for c_name, c_count in cities:
        sel = " selected" if c_name.lower() == city_q.lower() else ""
        city_options.append(f'<option value="{_escape(c_name)}"{sel}>{_escape(c_name)} ({c_count})</option>')

    # Dealer select options (scoped to selected city)
    dealer_options = ['<option value="">All Dealerships</option>']
    for d in city_dealers:
        sel = " selected" if d["id"] == dealer_q else ""
        cnt = d.get("last_vehicle_count", 0)
        suffix = f" ({cnt})" if cnt else ""
        dealer_options.append(f'<option value="{_escape(d["id"])}"{sel}>{_escape(d["name"])}{suffix}</option>')

    # Main vehicle listing output
    if not filtered:
        empty_hint = (
            "Try widening your filters to view cached EV/PHEV listings."
            if serve_only
            else "If a scrape is currently running, reload in a moment. Otherwise try widening your filters or click <strong>Refresh Inventory</strong> above."
        )
        listings_html = f"""
        <div class="empty-state">
          <h3>No matching EV or PHEV vehicles found</h3>
          <p>{empty_hint}</p>
        </div>
        """
    elif view_mode == "grouped":
        by_dealer: Dict[str, List[Dict[str, Any]]] = {}
        for v in filtered:
            by_dealer.setdefault(v.get("dealer_name") or "Unknown Dealership", []).append(v)
        groups: List[str] = []
        for d_name, items in sorted(by_dealer.items(), key=lambda kv: kv[0].lower()):
            sample = items[0]
            meta = " &middot; ".join(
                p for p in (sample.get("dealer_address"), sample.get("dealer_phone")) if p
            )
            cards = "".join(_render_vehicle_card(v) for v in items)
            groups.append(
                f"""
                <details class="dealer-group" open>
                  <summary>
                    <span>{_escape(d_name)} ({len(items)})</span>
                    <span class="summary-meta">{_escape(meta)}</span>
                  </summary>
                  <div class="group-content">
                    <div class="cards-grid">{cards}</div>
                  </div>
                </details>
                """
            )
        listings_html = "".join(groups)
    else:
        listings_html = f'<div class="cards-grid">{"".join(_render_vehicle_card(v) for v in filtered)}</div>'

    # Collapsible Dealership Directory table (from dealerships.json)
    dir_rows: List[str] = []
    for d in city_dealers:
        status = d.get("last_status")
        if status == "ok":
            st_html = '<span class="pill-ok">OK</span>'
        elif status == "error":
            st_html = f'<span class="pill-err" title="{_escape(d.get("last_error") or "")}">Error</span>'
        else:
            st_html = '<span class="summary-meta">Not scraped</span>'

        phone = d.get("phone")
        phone_cell = f'<a href="tel:{_escape("".join(c for c in phone if c.isdigit()))}">{_escape(phone)}</a>' if phone else "—"
        dir_rows.append(
            f"""
            <tr>
              <td><a href="{_escape(d.get('website') or '#')}" target="_blank" rel="noopener noreferrer">{_escape(d.get('name'))}</a></td>
              <td>{_escape(d.get('city'))}</td>
              <td>{_escape(d.get('address'))}</td>
              <td>{phone_cell}</td>
              <td>{_escape(d.get('fetch_method') or 'auto')} / {_escape(d.get('platform') or 'unknown')}</td>
              <td>{d.get('last_vehicle_count', 0)}</td>
              <td>{st_html}</td>
            </tr>
            """
        )

    last_vehicles_update = vehicles_db.get("metadata", {}).get("last_updated") or "Never"
    last_dealers_update = (
        dealers_db.get("metadata", {}).get("last_checked")
        or dealers_db.get("metadata", {}).get("last_updated")
        or "Never"
    )
    vehicles_ttl = vehicles_db.get("metadata", {}).get("update_interval_hours", DEFAULT_UPDATE_INTERVAL_HOURS)
    dealers_ttl = dealers_db.get("metadata", {}).get("update_interval_hours", DEFAULT_UPDATE_INTERVAL_HOURS)

    refresh_city = city_q if city_q else default_city
    header_actions_html = ""
    if not serve_only:
        header_actions_html = f"""
      <div class="actions">
        <form method="POST" action="/sync-dealers">
          <input type="hidden" name="city" value="{_escape(city_q)}">
          <button class="btn" type="submit">Sync VXC Spreadsheet</button>
        </form>
        <form method="POST" action="/refresh">
          <input type="hidden" name="city" value="{_escape(refresh_city)}">
          <button class="btn btn-primary" type="submit">Refresh Inventory ({_escape(refresh_city)})</button>
        </form>
      </div>"""

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>VXC Car Search — Colorado EV &amp; PHEV Inventory</title>
  <style>{_CSS}</style>
</head>
<body>
  <div class="container">
    <header class="topbar">
      <div class="brand">
        <h1>VXC Car Search</h1>
        <p>Vehicle Exchange Colorado &mdash; Participating Dealership EV &amp; PHEV Inventory</p>
      </div>{header_actions_html}
    </header>

    {banner_html}

    <section class="stats-grid">
      <div class="stat-card">
        <div class="stat-label">Matching Vehicles</div>
        <div class="stat-value">{len(filtered)}</div>
        <div class="stat-sub">{ev_count} EV &middot; {phev_count} PHEV (of {len(all_vehicles)} total)</div>
      </div>
      <div class="stat-card">
        <div class="stat-label">Eligible Dealerships</div>
        <div class="stat-value">{len(city_dealers)}</div>
        <div class="stat-sub">{dealers_db.get("metadata", {}).get("active_dealers", 0)} active statewide</div>
      </div>
      <div class="stat-card">
        <div class="stat-label">Vehicles Updated</div>
        <div class="stat-value" style="font-size:1rem;">{_escape(last_vehicles_update)}</div>
        <div class="stat-sub">Saved in vehicles.json &middot; {_escape(f"{vehicles_ttl:g}")}h cache</div>
      </div>
      <div class="stat-card">
        <div class="stat-label">Dealer Sheet Synced</div>
        <div class="stat-value" style="font-size:1rem;">{_escape(last_dealers_update)}</div>
        <div class="stat-sub"><a href="{_escape(VXC_SHEET_VIEW_URL)}" target="_blank" rel="noopener noreferrer">Official VXC Sheet</a> &middot; {_escape(f"{dealers_ttl:g}")}h cache</div>
      </div>
    </section>

    <form class="filters" method="GET" action="/">
      <div class="field">
        <label for="city">City</label>
        <select id="city" name="city">{"".join(city_options)}</select>
      </div>
      <div class="field">
        <label for="dealer">Dealership</label>
        <select id="dealer" name="dealer">{"".join(dealer_options)}</select>
      </div>
      <div class="field">
        <label for="fuel">Fuel Type</label>
        <select id="fuel" name="fuel">
          <option value=""{" selected" if not fuel_q else ""}>All (EV + PHEV)</option>
          <option value="EV"{" selected" if fuel_q.upper() == "EV" else ""}>Full Electric (EV)</option>
          <option value="PHEV"{" selected" if fuel_q.upper() == "PHEV" else ""}>Plug-In Hybrid (PHEV)</option>
        </select>
      </div>
      <div class="field">
        <label for="condition">Condition</label>
        <select id="condition" name="condition">
          <option value=""{" selected" if not cond_q else ""}>New &amp; Used</option>
          <option value="Used"{" selected" if cond_q.lower() == "used" else ""}>Used</option>
          <option value="New"{" selected" if cond_q.lower() == "new" else ""}>New</option>
        </select>
      </div>
      <div class="field">
        <label for="max_price">Max Price ($)</label>
        <input id="max_price" name="max_price" type="number" min="0" step="1000" placeholder="e.g. 40000" value="{_escape(max_price_raw)}">
      </div>
      <div class="field">
        <label for="max_mileage">Max Mileage</label>
        <input id="max_mileage" name="max_mileage" type="number" min="0" step="5000" placeholder="e.g. 50000" value="{_escape(max_mileage_raw)}">
      </div>
      <div class="field">
        <label for="q">Search</label>
        <input id="q" name="q" type="text" placeholder="Model, make, VIN..." value="{_escape(search_q)}">
      </div>
      <div class="field">
        <label for="sort">Sort By</label>
        <select id="sort" name="sort">
          <option value="price_asc"{" selected" if sort_by == "price_asc" else ""}>Price: Low to High</option>
          <option value="price_desc"{" selected" if sort_by == "price_desc" else ""}>Price: High to Low</option>
          <option value="mileage_asc"{" selected" if sort_by == "mileage_asc" else ""}>Mileage: Low to High</option>
          <option value="year_desc"{" selected" if sort_by == "year_desc" else ""}>Year: Newest First</option>
          <option value="dealer_asc"{" selected" if sort_by == "dealer_asc" else ""}>Dealership: A–Z</option>
        </select>
      </div>
      <div class="field">
        <label for="view">Layout</label>
        <select id="view" name="view">
          <option value="cards"{" selected" if view_mode != "grouped" else ""}>Vehicle Cards</option>
          <option value="grouped"{" selected" if view_mode == "grouped" else ""}>Grouped by Dealer</option>
        </select>
      </div>
      <div class="field-check">
        <input id="vxc_cap" name="vxc_cap" type="checkbox" value="1"{" checked" if vxc_cap_only else ""}>
        <label for="vxc_cap" style="margin:0; cursor:pointer;">VXC &le; $80,000 cap</label>
      </div>
      <div class="filter-actions">
        <button class="btn btn-primary" type="submit">Apply Filters</button>
        <a class="btn" href="/?city={_escape(default_city)}">Reset</a>
      </div>
    </form>

    <main>
      {listings_html}
    </main>

    <section style="margin-top: 26px;">
      <details class="directory">
        <summary>
          <span>Cached VXC Dealership Directory ({len(city_dealers)} shown)</span>
          <span class="summary-meta">From dealerships.json &mdash; click to expand</span>
        </summary>
        <div class="table-wrap">
          <table class="dir-table">
            <thead>
              <tr>
                <th>Dealership</th>
                <th>City</th>
                <th>Address</th>
                <th>Phone</th>
                <th>Method / Platform</th>
                <th>Vehicles</th>
                <th>Status</th>
              </tr>
            </thead>
            <tbody>
              {"".join(dir_rows)}
            </tbody>
          </table>
        </div>
      </details>
    </section>

    <footer class="site-footer">
      <div>JSON APIs: <a href="/api/vehicles">/api/vehicles</a> &middot; <a href="/api/dealerships">/api/dealerships</a> &middot; <a href="/api/status">/api/status</a></div>
      <div>Pure HTML/CSS server-side viewer (Python stdlib <code>http.server</code>)</div>
    </footer>
  </div>
</body>
</html>
"""


def make_request_handler(
    default_city: str,
    allow_selenium: bool,
    max_age_hours: float = DEFAULT_UPDATE_INTERVAL_HOURS,
    serve_only: bool = False,
    dealerships_path: str = DEALERSHIPS_PATH,
    vehicles_path: str = VEHICLES_PATH,
):
    """Create a configured ``BaseHTTPRequestHandler`` subclass."""

    class InventoryRequestHandler(BaseHTTPRequestHandler):
        def _send_bytes(self, body: bytes, content_type: str, status: int = 200) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _redirect(self, location: str) -> None:
            self.send_response(303)
            self.send_header("Location", location)
            self.end_headers()

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path
            raw_qs = parse_qs(parsed.query, keep_blank_values=True)
            qp = {k: vals[0] for k, vals in raw_qs.items() if vals}

            if path == "/api/vehicles":
                data = load_vehicles_db(vehicles_path)
                self._send_bytes(json.dumps(data, indent=2).encode("utf-8"), "application/json; charset=utf-8")
                return

            if path == "/api/dealerships":
                data = load_dealerships(dealerships_path)
                self._send_bytes(json.dumps(data, indent=2).encode("utf-8"), "application/json; charset=utf-8")
                return

            if path == "/api/status":
                data = SCRAPE_STATUS.snapshot()
                self._send_bytes(json.dumps(data, indent=2).encode("utf-8"), "application/json; charset=utf-8")
                return

            if path in ("/", "/index.html"):
                dealers_db = load_dealerships(dealerships_path)
                vehicles_db = load_vehicles_db(vehicles_path)
                flash = qp.pop("msg", "")
                page = render_inventory_html(
                    dealers_db=dealers_db,
                    vehicles_db=vehicles_db,
                    scrape_status=SCRAPE_STATUS.snapshot(),
                    default_city=default_city,
                    query_params=qp,
                    flash_message=flash,
                    serve_only=serve_only,
                )
                self._send_bytes(page.encode("utf-8"), "text/html; charset=utf-8")
                return

            self._send_bytes(b"Not Found", "text/plain; charset=utf-8", status=404)

        def do_POST(self) -> None:
            parsed = urlparse(self.path)
            if serve_only and parsed.path in ("/sync-dealers", "/refresh"):
                self._send_bytes(
                    b"Read-only mode (--serve-only): syncing and refreshing are disabled.",
                    "text/plain; charset=utf-8",
                    status=403,
                )
                return

            length = int(self.headers.get("Content-Length", "0") or 0)
            body = self.rfile.read(length).decode("utf-8", errors="replace") if length > 0 else ""
            form = {k: v[0] for k, v in parse_qs(body).items() if v}
            target_city = form.get("city") or default_city

            if parsed.path == "/sync-dealers":
                force_req = form.get("force") in ("1", "true", "on")
                res = sync_dealerships(
                    db_path=dealerships_path,
                    force=force_req,
                    max_age_hours=max_age_hours,
                )
                if res["error"]:
                    msg = f"Spreadsheet sync failed: {res['error']}"
                elif res.get("skipped"):
                    nxt = res.get("next_update_after")
                    nxt_note = f" Next update after {nxt}." if nxt else ""
                    msg = f"Skipped dealerships.json sync: {res['reason']}.{nxt_note}"
                elif res["changed"]:
                    msg = (
                        f"dealerships.json updated: +{res['added']} added, "
                        f"{res['updated']} updated, {res['deactivated']} deactivated "
                        f"({res['total_active']} active)."
                    )
                else:
                    msg = f"dealerships.json already up to date ({res['total_active']} active dealerships)."
                self._redirect("/?" + urlencode({"city": target_city, "msg": msg}))
                return

            if parsed.path == "/refresh":
                if SCRAPE_STATUS.snapshot().get("running"):
                    msg = "A vehicle scrape is already running in the background."
                else:
                    force_req = form.get("force") in ("1", "true", "on")
                    scrape_city = None if target_city.lower() == "all" else target_city
                    dealers_db = load_dealerships(dealerships_path)
                    vehicles_db = load_vehicles_db(vehicles_path)
                    targets = filter_dealerships(dealers_db, city=scrape_city, active_only=True)
                    stale_targets, fresh_targets, next_after = partition_stale_dealers(
                        targets,
                        vehicles_db,
                        max_age_hours=max_age_hours,
                        force=force_req,
                    )
                    if targets and not stale_targets:
                        nxt_note = f" Next update after {next_after}." if next_after else ""
                        msg = (
                            f"Skipped refresh for {target_city}: all {len(targets)} dealership(s) "
                            f"were updated within the last {max_age_hours:g}h.{nxt_note}"
                        )
                    else:
                        threading.Thread(
                            target=run_scrape,
                            kwargs={
                                "city": scrape_city,
                                "allow_selenium": allow_selenium,
                                "force": force_req,
                                "max_age_hours": max_age_hours,
                                "dealerships_path": dealerships_path,
                                "vehicles_path": vehicles_path,
                            },
                            daemon=True,
                        ).start()
                        if fresh_targets:
                            msg = (
                                f"Started background EV/PHEV scrape for {target_city} "
                                f"({len(stale_targets)} stale, {len(fresh_targets)} cached < {max_age_hours:g}h skipped)."
                            )
                        else:
                            msg = f"Started background EV/PHEV scrape for {target_city}."
                self._redirect("/?" + urlencode({"city": target_city, "msg": msg}))
                return

            self._send_bytes(b"Not Found", "text/plain; charset=utf-8", status=404)

        def log_message(self, format: str, *args: Any) -> None:
            msg = f"{self.address_string()} - {format % args}"
            http_logger.info("%s", msg)
            print(f"[http] {msg}", flush=True)

    return InventoryRequestHandler


def start_server(
    host: str = "127.0.0.1",
    port: int = 5000,
    default_city: str = "Colorado Springs",
    allow_selenium: bool = True,
    max_age_hours: float = DEFAULT_UPDATE_INTERVAL_HOURS,
    serve_only: bool = False,
    dealerships_path: str = DEALERSHIPS_PATH,
    vehicles_path: str = VEHICLES_PATH,
) -> None:
    """Start the standard-library HTTP server."""
    handler_cls = make_request_handler(
        default_city=default_city,
        allow_selenium=allow_selenium,
        max_age_hours=max_age_hours,
        serve_only=serve_only,
        dealerships_path=dealerships_path,
        vehicles_path=vehicles_path,
    )
    server = ThreadingHTTPServer((host, port), handler_cls)
    print(f"VXC Car Search web viewer running at http://{host}:{port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down web server...", flush=True)
    finally:
        server.server_close()


def parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Vehicle Exchange Colorado (VXC) EV/PHEV inventory scraper and web viewer."
    )
    parser.add_argument("--host", default="127.0.0.1", help="Web server bind host (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=5000, help="Web server port (default: 5000)")
    parser.add_argument(
        "--city",
        default="Colorado Springs",
        help="City to scrape by default (default: 'Colorado Springs'). Use --all for statewide.",
    )
    parser.add_argument("--all", action="store_true", help="Scrape all Colorado VXC dealerships statewide.")
    parser.add_argument("--dealer", default=None, help="Filter to dealership ID/name/domain substring.")
    parser.add_argument("--limit", type=int, default=None, help="Maximum number of dealerships to scrape.")
    parser.add_argument("--serve-only", action="store_true", help="Start web server without syncing or scraping.")
    parser.add_argument("--update-only", action="store_true", help="Sync dealerships & scrape vehicles, then exit.")
    parser.add_argument(
        "--sync-dealers-only",
        action="store_true",
        help="Sync dealerships.json from the VXC Google Sheet and exit.",
    )
    parser.add_argument(
        "--max-age-hours",
        type=float,
        default=DEFAULT_UPDATE_INTERVAL_HOURS,
        help="Minimum hours before refreshing cached dealerships.json/vehicles.json (default: 8). Use 0 to disable.",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Force syncing dealerships.json and scraping vehicles.json even if updated within --max-age-hours.",
    )
    parser.add_argument(
        "--force-dealer-sync",
        action="store_true",
        help="Force syncing and rewriting dealerships.json even if fresh or hash unchanged.",
    )
    parser.add_argument(
        "--no-selenium",
        action="store_true",
        help="Disable headless Chrome Selenium fallback (requests only).",
    )
    parser.add_argument(
        "--log-file",
        default=DEFAULT_LOG_PATH,
        help=f"Path to save detailed runtime/scraper logs (default: {DEFAULT_LOG_PATH}).",
    )
    return parser.parse_args(argv)


def main(argv: Optional[List[str]] = None) -> int:
    args = parse_args(argv)
    log_path = configure_logging(args.log_file)
    if log_path:
        print(f"Saving detailed logs to {log_path}", flush=True)
    scrape_city = None if args.all else args.city
    display_city = "all" if args.all else args.city
    allow_selenium = not args.no_selenium

    if not args.serve_only:
        sync_res = sync_dealerships(
            force=(args.force or args.force_dealer_sync),
            max_age_hours=args.max_age_hours,
        )
        if sync_res["error"]:
            print(f"Warning: could not sync spreadsheet ({sync_res['error']}); using cached dealerships.json.", flush=True)
        elif sync_res.get("skipped"):
            nxt = sync_res.get("next_update_after")
            nxt_note = f" (next update after {nxt})" if nxt else ""
            print(
                f"Skipping dealerships.json sync: {sync_res['reason']}{nxt_note} "
                f"({sync_res['total_active']} active cached).",
                flush=True,
            )
        elif sync_res["changed"]:
            print(
                f"Updated dealerships.json: +{sync_res['added']} added, "
                f"{sync_res['updated']} updated, {sync_res['deactivated']} deactivated "
                f"({sync_res['total_active']} active total).",
                flush=True,
            )
        else:
            print(
                f"dealerships.json is up to date ({sync_res['total_active']} active dealerships).",
                flush=True,
            )

    if args.sync_dealers_only:
        return 0

    if args.update_only:
        run_scrape(
            city=scrape_city,
            dealer_filter=args.dealer,
            limit=args.limit,
            allow_selenium=allow_selenium,
            force=args.force,
            max_age_hours=args.max_age_hours,
        )
        return 0

    if not args.serve_only:
        threading.Thread(
            target=run_scrape,
            kwargs={
                "city": scrape_city,
                "dealer_filter": args.dealer,
                "limit": args.limit,
                "allow_selenium": allow_selenium,
                "force": args.force,
                "max_age_hours": args.max_age_hours,
            },
            daemon=True,
        ).start()

    start_server(
        host=args.host,
        port=args.port,
        default_city=display_city,
        allow_selenium=allow_selenium,
        max_age_hours=args.max_age_hours,
        serve_only=args.serve_only,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
