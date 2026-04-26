"""
scraper.py - Scrapes menus from nutrition.umd.edu.

Site mechanics (confirmed by inspection):
  - Base URL : https://nutrition.umd.edu/
  - Hall is selected via GET param  ?locationNum=<num>
  - Date is selected via GET param  &dtdate=MM/DD/YYYY  (empty = today)
  - Meal periods are Bootstrap tab panes  #pane-1, #pane-2, …
    Tab labels vary: (Breakfast/Lunch/Dinner) or (Brunch/Dinner)
  - Each meal pane contains <div class="card"> blocks — one per station.
  - Station name : <h5 class="card-title"> inside the card
  - Food items   : <div class="row menu-item-row"> inside the card
      name       : <a class='menu-item-name' href='label.aspx?RecNumAndPort=…'>
      tags       : <img class='nutri-icon' alt="Contains dairy"> / alt="vegan" / …
"""

from __future__ import annotations

import re
from datetime import date as _date
from typing import Optional
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup, Tag

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

NUTRITION_BASE = "https://nutrition.umd.edu/"

# Friendly key → locationNum value used by the site
DINING_HALLS: dict[str, int] = {
    "southcampus": 16,
    "yahentamitsi": 19,
    "251north":     51,
}

# Human-readable hall names for display
DINING_HALL_NAMES: dict[str, str] = {
    "southcampus": "South Campus",
    "yahentamitsi": "Yahentamitsi Dining Hall",
    "251north":     "251 North",
}


# ---------------------------------------------------------------------------
# Tag normalisation
# ---------------------------------------------------------------------------

# Mapping of exact (lowercased) alt texts that need a custom short form
_TAG_OVERRIDES: dict[str, str] = {
    "halalfriendly": "halal",
    "contains peanuts": "peanuts",   # site may use "peanuts" or "tree nuts"
}


def _normalize_tag(alt_text: str) -> str:
    """
    Convert an img alt attribute to a short, lowercase tag string.

    Examples
    --------
    "Contains dairy"   → "dairy"
    "Contains gluten"  → "gluten"
    "vegan"            → "vegan"
    "HalalFriendly"    → "halal"
    """
    text = alt_text.strip().lower()
    override = _TAG_OVERRIDES.get(text)
    if override:
        return override
    if text.startswith("contains "):
        return text[len("contains "):]
    return text


# ---------------------------------------------------------------------------
# Core scraper
# ---------------------------------------------------------------------------

def scrape_menu(
    dining_hall: str,
    date: Optional[str] = None,
) -> list[dict]:
    """
    Fetch and parse the full menu for one dining hall.

    Parameters
    ----------
    dining_hall:
        One of the keys in DINING_HALLS:
        "southcampus", "yahentamitsi", or "251north".
    date:
        Optional date string in YYYY-MM-DD format.
        Defaults to today when omitted.

    Returns
    -------
    A list of dicts, each with the shape::

        {
            "name":      "French Toast",
            "meal":      "Breakfast",
            "station":   "Smash Burger",
            "label_url": "https://nutrition.umd.edu/label.aspx?RecNumAndPort=119370*1",
            "tags":      ["dairy", "egg", "gluten", "soy", "vegetarian"],
        }

    Raises
    ------
    ValueError
        If *dining_hall* is not a recognised key.
    ConnectionError
        If the HTTP request fails.
    """
    if dining_hall not in DINING_HALLS:
        raise ValueError(
            f"Unknown dining hall '{dining_hall}'. "
            f"Choose from: {list(DINING_HALLS)}"
        )

    location_num = DINING_HALLS[dining_hall]

    # Convert YYYY-MM-DD → MM/DD/YYYY (site format); empty string = today
    dtdate = ""
    if date:
        try:
            y, m, d = date.split("-")
            dtdate = f"{m}/{d}/{y}"
        except ValueError:
            dtdate = date  # pass through if already in another format

    params: dict[str, str | int] = {"locationNum": location_num, "dtdate": dtdate}

    try:
        resp = requests.get(NUTRITION_BASE, params=params, timeout=15)
        resp.raise_for_status()
    except requests.RequestException as exc:
        raise ConnectionError(f"Failed to fetch menu for '{dining_hall}': {exc}") from exc

    return _parse_page(resp.text)


def _parse_page(html: str) -> list[dict]:
    """Parse the full page HTML into a list of menu-item dicts."""
    soup = BeautifulSoup(html, "html.parser")
    items: list[dict] = []

    # Build pane-id → meal-name mapping from tab links
    # e.g. <a class="nav-link" href="#pane-1">Breakfast</a>
    meal_for_pane: dict[str, str] = {}
    for tab_link in soup.select("a.nav-link[href^='#pane-']"):
        pane_id = tab_link["href"].lstrip("#")        # "pane-1"
        meal_for_pane[pane_id] = tab_link.get_text(strip=True)

    # Walk each tab pane
    for pane_id, meal_name in meal_for_pane.items():
        pane = soup.find("div", id=pane_id)
        if not pane or not isinstance(pane, Tag):
            continue

        # Each <div class="card"> is one station
        for card in pane.select("div.card"):
            h5 = card.select_one("h5.card-title")
            station = h5.get_text(strip=True) if h5 else "Unknown"

            # Each menu-item row holds one food entry
            for row in card.select("div.row.menu-item-row"):
                link = row.select_one("a.menu-item-name")
                if not link:
                    continue

                name = link.get_text(strip=True)
                href = link.get("href", "")
                label_url = urljoin(NUTRITION_BASE, href) if href else ""

                tags = [
                    _normalize_tag(img["alt"])
                    for img in row.select("img.nutri-icon")
                    if img.get("alt")
                ]

                items.append(
                    {
                        "name":      name,
                        "meal":      meal_name,
                        "station":   station,
                        "label_url": label_url,
                        "tags":      tags,
                    }
                )

    return items


# ---------------------------------------------------------------------------
# Convenience helpers (used by other modules)
# ---------------------------------------------------------------------------

def scrape_all_halls(date: Optional[str] = None) -> dict[str, list[dict]]:
    """Scrape every dining hall, returning a hall-key → items mapping."""
    results: dict[str, list[dict]] = {}
    for hall_key in DINING_HALLS:
        try:
            results[hall_key] = scrape_menu(hall_key, date)
        except (ConnectionError, ValueError):
            results[hall_key] = []
    return results


def scrape_meal(
    dining_hall: str,
    meal: str,
    date: Optional[str] = None,
) -> list[dict]:
    """
    Return only the items for a specific meal period.

    Parameters
    ----------
    meal:
        Case-insensitive meal name, e.g. "Breakfast", "lunch", "Dinner".
    """
    all_items = scrape_menu(dining_hall, date)
    target = meal.strip().lower()
    return [item for item in all_items if item["meal"].lower() == target]
