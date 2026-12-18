"""Declarative platform and per-dealer scraping overrides.

Rather than hardcoding 29+ separate scraper functions, dealerships are loaded
from ``dealerships.json`` (synced from the official Colorado VXC Google Sheet).
This module supplies default hints—such as which domains require headless
Selenium or known EV/PHEV inventory paths—while allowing ``dealerships.json``
to persist learned settings and manual per-dealer overrides.
"""

from __future__ import annotations

from typing import Any, Dict, List
from urllib.parse import urlparse


# Domains known to rely heavily on client-side JS / anti-bot protection.
SELENIUM_PREFERRED_DOMAINS = (
    "tesla.com",
    "echopark.com",
    "autonation",
    "byrider",
    "carmax.com",
    "carvana.com",
)


# Curated starting inventory URL overrides keyed by lowercase host substring.
# Each entry may provide:
#   - fetch_method: "requests" | "selenium" | "auto"
#   - platform: known dealership platform hint
#   - inventory_urls: list of {"url": "...", "params": {...}, "condition": "all"|"new"|"used"}
DOMAIN_OVERRIDES: Dict[str, Dict[str, Any]] = {
    "tesla.com": {
        "fetch_method": "selenium",
        "platform": "tesla",
        "inventory_urls": [
            {
                "url": "https://www.tesla.com/inventory/used/m3",
                "params": {"arrangeby": "plh", "zip": "80905", "range": "50"},
                "condition": "used",
            },
            {
                "url": "https://www.tesla.com/inventory/used/my",
                "params": {"arrangeby": "plh", "zip": "80905", "range": "50"},
                "condition": "used",
            },
            {
                "url": "https://www.tesla.com/inventory/new/m3",
                "params": {"arrangeby": "plh", "zip": "80905", "range": "50"},
                "condition": "new",
            },
            {
                "url": "https://www.tesla.com/inventory/new/my",
                "params": {"arrangeby": "plh", "zip": "80905", "range": "50"},
                "condition": "new",
            },
        ],
    },
    "echopark.com": {
        "fetch_method": "selenium",
        "platform": "echopark",
        "inventory_urls": [
            {
                "url": "https://www.echopark.com/used-cars",
                "params": {"fuelType": "Electric,Plug-In Hybrid", "zipCode": "80920"},
                "condition": "used",
            }
        ],
    },
    "autonationacuracoloradosprings.com": {
        "fetch_method": "selenium",
        "platform": "dealer.com",
        "inventory_urls": [
            {
                "url": "https://www.autonationacuracoloradosprings.com/all-inventory/index.htm",
                "params": {"normalFuelType": "Electric"},
                "condition": "all",
            },
            {
                "url": "https://www.autonationacuracoloradosprings.com/all-inventory/index.htm",
                "params": {"normalFuelType": "Plug-In Hybrid"},
                "condition": "all",
            },
        ],
    },
    "fordmotorcity.com": {
        "fetch_method": "selenium",
        "platform": "dealer.com",
        "inventory_urls": [
            {
                "url": "https://www.fordmotorcity.com/all-inventory/index.htm",
                "params": {"normalFuelType": "Electric"},
                "condition": "all",
            },
            {
                "url": "https://www.fordmotorcity.com/all-inventory/index.htm",
                "params": {"normalFuelType": "Plug-In Hybrid"},
                "condition": "all",
            },
        ],
    },
    "phillongford.com": {
        "fetch_method": "selenium",
        "platform": "dealer.com",
        "inventory_urls": [
            {
                "url": "https://www.phillongford.com/all-inventory/index.htm",
                "params": {"normalFuelType": "Electric"},
                "condition": "all",
            },
            {
                "url": "https://www.phillongford.com/all-inventory/index.htm",
                "params": {"normalFuelType": "Plug-In Hybrid"},
                "condition": "all",
            },
        ],
    },
    "hyundaicoloradosprings.com": {
        "fetch_method": "selenium",
        "platform": "dealer.com",
        "inventory_urls": [
            {
                "url": "https://www.hyundaicoloradosprings.com/all-inventory/index.htm",
                "params": {"normalFuelType": "Electric"},
                "condition": "all",
            },
            {
                "url": "https://www.hyundaicoloradosprings.com/all-inventory/index.htm",
                "params": {"normalFuelType": "Plug-In Hybrid"},
                "condition": "all",
            },
        ],
    },
    "toyotaofcoloradosprings.com": {
        "fetch_method": "selenium",
        "platform": "dealerinspire",
        "inventory_urls": [
            {
                "url": "https://www.toyotaofcoloradosprings.com/new-vehicles/",
                "params": {"_dFR[fueltype][0]": "Electric", "_dFR[fueltype][1]": "Plug-In Hybrid"},
                "condition": "new",
            },
            {
                "url": "https://www.toyotaofcoloradosprings.com/used-vehicles/",
                "params": {"_dFR[fueltype][0]": "Electric", "_dFR[fueltype][1]": "Plug-In Hybrid"},
                "condition": "used",
            },
        ],
    },
    "audicoloradosprings.com": {
        "fetch_method": "selenium",
        "platform": "custom",
        "inventory_urls": [
            {
                "url": "https://www.audicoloradosprings.com/en/inventory/new/",
                "params": {},
                "condition": "new",
            },
            {
                "url": "https://www.audicoloradosprings.com/en/inventory/used/",
                "params": {},
                "condition": "used",
            },
        ],
    },
    "bobpenkhusvolvocars.com": {
        "fetch_method": "auto",
        "platform": "dealer.com",
        "inventory_urls": [
            {
                "url": "https://www.bobpenkhusvolvocars.com/all-inventory/index.htm",
                "params": {"normalFuelType": "Electric"},
                "condition": "all",
            },
            {
                "url": "https://www.bobpenkhusvolvocars.com/all-inventory/index.htm",
                "params": {"normalFuelType": "Plug-In Hybrid"},
                "condition": "all",
            },
        ],
    },
    "bobpenkhusvw.com": {
        "fetch_method": "auto",
        "platform": "dealer.com",
        "inventory_urls": [
            {
                "url": "https://www.bobpenkhusvw.com/all-inventory/index.htm",
                "params": {"normalFuelType": "Electric"},
                "condition": "all",
            },
            {
                "url": "https://www.bobpenkhusvw.com/all-inventory/index.htm",
                "params": {"normalFuelType": "Plug-In Hybrid"},
                "condition": "all",
            },
        ],
    },
    "bobpenkhusmazdaatpowers.com": {
        "fetch_method": "auto",
        "platform": "dealer.com",
        "inventory_urls": [
            {
                "url": "https://www.bobpenkhusmazdaatpowers.com/all-inventory/index.htm",
                "params": {"normalFuelType": "Electric"},
                "condition": "all",
            },
            {
                "url": "https://www.bobpenkhusmazdaatpowers.com/all-inventory/index.htm",
                "params": {"normalFuelType": "Plug-In Hybrid"},
                "condition": "all",
            },
        ],
    },
    "rednolandcadillac.com": {
        "fetch_method": "auto",
        "platform": "dealerinspire",
        "inventory_urls": [],
    },
    "benzcoloradosprings.com": {
        "fetch_method": "auto",
        "platform": "dealer.com",
        "inventory_urls": [
            {
                "url": "https://www.benzcoloradosprings.com/all-inventory/index.htm",
                "params": {"normalFuelType": "Electric"},
                "condition": "all",
            },
            {
                "url": "https://www.benzcoloradosprings.com/all-inventory/index.htm",
                "params": {"normalFuelType": "Plug-In Hybrid"},
                "condition": "all",
            },
        ],
    },
}


def get_domain_override(website: str, zip_code: str = "") -> Dict[str, Any]:
    """Return a copy of any curated default override for ``website``."""
    host = (urlparse(website or "").hostname or "").lower()
    if not host:
        return {}

    for key, override in DOMAIN_OVERRIDES.items():
        if key in host:
            result = {
                "fetch_method": override.get("fetch_method", "auto"),
                "platform": override.get("platform", "unknown"),
                "inventory_urls": [],
            }
            for entry in override.get("inventory_urls", []):
                params = dict(entry.get("params") or {})
                if zip_code and "zip" in params:
                    params["zip"] = zip_code
                if zip_code and "zipCode" in params:
                    params["zipCode"] = zip_code
                result["inventory_urls"].append(
                    {
                        "url": entry["url"],
                        "params": params,
                        "condition": entry.get("condition", "all"),
                    }
                )
            return result

    for pattern in SELENIUM_PREFERRED_DOMAINS:
        if pattern in host:
            return {"fetch_method": "selenium", "platform": "unknown", "inventory_urls": []}

    return {}


def build_platform_inventory_candidates(base_url: str, platform: str) -> List[Dict[str, Any]]:
    """Build ordered candidate EV/PHEV inventory URLs for a detected dealer platform."""
    root = base_url.rstrip("/")

    if platform == "dealer.com":
        return [
            {
                "url": f"{root}/all-inventory/index.htm",
                "params": {"normalFuelType": "Electric"},
                "condition": "all",
            },
            {
                "url": f"{root}/all-inventory/index.htm",
                "params": {"normalFuelType": "Plug-In Hybrid"},
                "condition": "all",
            },
            {
                "url": f"{root}/used-inventory/index.htm",
                "params": {"normalFuelType": "Electric"},
                "condition": "used",
            },
        ]

    if platform == "dealerinspire":
        return [
            {
                "url": f"{root}/new-vehicles/",
                "params": {"_dFR[fueltype][0]": "Electric", "_dFR[fueltype][1]": "Plug-In Hybrid"},
                "condition": "new",
            },
            {
                "url": f"{root}/used-vehicles/",
                "params": {"_dFR[fueltype][0]": "Electric", "_dFR[fueltype][1]": "Plug-In Hybrid"},
                "condition": "used",
            },
        ]

    if platform == "dealeron":
        return [
            {
                "url": f"{root}/searchall.aspx",
                "params": {"FuelType": "Electric"},
                "condition": "all",
            },
            {
                "url": f"{root}/searchall.aspx",
                "params": {"FuelType": "Plug-In Hybrid"},
                "condition": "all",
            },
        ]

    if platform == "sincro":
        return [
            {
                "url": f"{root}/VehicleSearchResults",
                "params": {"fuelType": "Electric"},
                "condition": "all",
            },
        ]

    # Generic fallback candidates across common US dealership sites.
    return [
        {
            "url": f"{root}/all-inventory/index.htm",
            "params": {"normalFuelType": "Electric"},
            "condition": "all",
        },
        {
            "url": f"{root}/searchall.aspx",
            "params": {"FuelType": "Electric"},
            "condition": "all",
        },
        {
            "url": f"{root}/inventory/",
            "params": {},
            "condition": "all",
        },
        {
            "url": f"{root}/used-vehicles/",
            "params": {},
            "condition": "used",
        },
        {
            "url": f"{root}/new-vehicles/",
            "params": {},
            "condition": "new",
        },
    ]
