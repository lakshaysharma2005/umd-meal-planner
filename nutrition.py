"""
nutrition.py - Nutrition label scraping, data models, and daily-target calculations.

Label page structure (confirmed against nutrition.umd.edu/label.aspx):
  - Serving size : second <div class="nutfactsservsize"> (first is the label "Serving size")
  - Calories     : <p> immediately after <p>Calories per serving</p> inside the facts table
  - Nutrients    : <span class="nutfactstopnutrient"> — bold label + value in the same span
                   e.g. <b>Total Fat</b>10.5g  or  Dietary Fiber 2g
  - Ingredients  : <span class="labelingredientsvalue">
  - Allergens    : <span class="labelallergensvalue">
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import requests
from bs4 import BeautifulSoup

# ---------------------------------------------------------------------------
# Cache
# ---------------------------------------------------------------------------

CACHE_PATH = Path(__file__).parent / ".nutrition_cache.json"


def _load_cache() -> dict:
    if CACHE_PATH.exists():
        try:
            return json.loads(CACHE_PATH.read_text())
        except (json.JSONDecodeError, OSError):
            return {}
    return {}


def _save_cache(cache: dict) -> None:
    CACHE_PATH.write_text(json.dumps(cache, indent=2))


# ---------------------------------------------------------------------------
# Nutrient parsing helpers
# ---------------------------------------------------------------------------

# Maps lowercase substring → output key and expected unit
_NUTRIENT_TARGETS: list[tuple[str, str, str]] = [
    ("total fat",         "total_fat_g",  "g"),
    ("total carbohydrate","carbs_g",       "g"),
    ("dietary fiber",     "fiber_g",       "g"),
    ("protein",           "protein_g",     "g"),
    ("sodium",            "sodium_mg",     "mg"),
]


def _parse_nutrients(soup: BeautifulSoup) -> dict:
    """
    Walk every <span class="nutfactstopnutrient"> and extract the five
    nutrients we care about.

    Strategy
    --------
    The bold label sits inside a <b> tag (sometimes with a trailing period);
    the numeric value is the text node that follows, e.g.:
        <b>Total Fat</b>10.5g
        <b>Total Carbohydrate.</b>26g
        Dietary Fiber 2g          ← no <b> tag, value is embedded

    We normalise the whole span text (collapse whitespace, lowercase) and
    use a regex anchored to the unit to pull the number.  Because we require
    \\d+ at the start of the number, stray leading periods (like ".26g") are
    ignored and the real digits are found instead.
    """
    found: dict[str, float] = {}

    for span in soup.find_all("span", class_="nutfactstopnutrient"):
        raw = span.get_text(separator=" ", strip=True)
        text = re.sub(r"\s+", " ", raw).lower()

        for label, key, unit in _NUTRIENT_TARGETS:
            if key in found:
                continue
            if label not in text:
                continue
            # e.g.  rf"(\d+\.?\d*)\s*g"  — requires at least one leading digit
            m = re.search(rf"(\d+\.?\d*)\s*{unit}", text)
            if m:
                found[key] = float(m.group(1))
            break  # each span only matches one target

    return found


# ---------------------------------------------------------------------------
# Public scraper
# ---------------------------------------------------------------------------

def scrape_nutrition(label_url: str) -> dict:
    """
    Fetch a label.aspx page and return a nutrition-facts dict.

    Returns
    -------
    {
        "serving_size": "1 ea",
        "calories":     251,
        "total_fat_g":  10.5,
        "carbs_g":      26.0,
        "protein_g":    10.9,
        "fiber_g":       2.0,
        "sodium_mg":   307.7,
        "ingredients":  "...",
        "allergens":    "Milk, Eggs, Wheat, Soybeans",
    }

    Values that cannot be parsed are None.

    Raises
    ------
    ConnectionError  – if the HTTP request fails.
    """
    try:
        resp = requests.get(label_url, timeout=15)
        resp.raise_for_status()
    except requests.RequestException as exc:
        raise ConnectionError(f"Failed to fetch {label_url}: {exc}") from exc

    soup = BeautifulSoup(resp.text, "html.parser")

    # -- Serving size --------------------------------------------------------
    # Two <div class="nutfactsservsize"> exist: [0] = "Serving size" label,
    # [1] = actual value, e.g. "1 ea" or "4 oz"
    serv_divs = soup.find_all("div", class_="nutfactsservsize")
    serving_size = serv_divs[1].get_text(strip=True) if len(serv_divs) > 1 else ""

    # -- Calories ------------------------------------------------------------
    # Structure inside the facts table <td>:
    #   <p>Calories per serving</p>
    #   <p>251</p>
    calories: Optional[float] = None
    for p in soup.select("td p"):
        if "Calories per serving" in p.get_text():
            next_p = p.find_next_sibling("p")
            if next_p:
                m = re.search(r"(\d+\.?\d*)", next_p.get_text(strip=True))
                if m:
                    calories = float(m.group(1))
            break

    # -- Macronutrients ------------------------------------------------------
    nutrients = _parse_nutrients(soup)

    # -- Ingredients & allergens ---------------------------------------------
    ing_span = soup.find("span", class_="labelingredientsvalue")
    allerg_span = soup.find("span", class_="labelallergensvalue")

    return {
        "serving_size": serving_size,
        "calories":     calories,
        "total_fat_g":  nutrients.get("total_fat_g"),
        "carbs_g":      nutrients.get("carbs_g"),
        "protein_g":    nutrients.get("protein_g"),
        "fiber_g":      nutrients.get("fiber_g"),
        "sodium_mg":    nutrients.get("sodium_mg"),
        "ingredients":  ing_span.get_text(strip=True) if ing_span else "",
        "allergens":    allerg_span.get_text(strip=True) if allerg_span else "",
    }


# ---------------------------------------------------------------------------
# Menu enrichment
# ---------------------------------------------------------------------------

def enrich_menu(
    menu_items: list[dict],
    delay: float = 0.5,
) -> list[dict]:
    """
    Add a ``"nutrition"`` key to every item in *menu_items*.

    Nutrition data is fetched from each item's ``label_url``.  Results are
    cached in ``.nutrition_cache.json`` so the same URL is only fetched once
    across calls (and across script runs).

    Parameters
    ----------
    menu_items:
        The list returned by ``scraper.scrape_menu``.
    delay:
        Seconds to wait between live HTTP requests (ignored for cache hits).

    Returns
    -------
    The same list with a ``"nutrition"`` key added to each dict.
    ``"nutrition"`` is ``None`` when the URL is missing or the fetch fails.
    """
    cache = _load_cache()
    enriched: list[dict] = []
    cache_dirty = False

    for item in menu_items:
        url = item.get("label_url", "")

        if not url:
            enriched.append({**item, "nutrition": None})
            continue

        if url in cache:
            enriched.append({**item, "nutrition": cache[url]})
            continue

        # Live fetch
        try:
            nutrition = scrape_nutrition(url)
        except Exception:
            nutrition = None

        cache[url] = nutrition
        cache_dirty = True
        enriched.append({**item, "nutrition": nutrition})
        time.sleep(delay)

    if cache_dirty:
        _save_cache(cache)

    return enriched


# ---------------------------------------------------------------------------
# Data models
# ---------------------------------------------------------------------------

@dataclass
class NutritionFacts:
    """Macronutrient and calorie summary for a single item or a full meal plan."""
    calories:  float = 0.0
    protein_g: float = 0.0
    carbs_g:   float = 0.0
    fat_g:     float = 0.0
    fiber_g:   float = 0.0
    sodium_mg: float = 0.0

    def __add__(self, other: "NutritionFacts") -> "NutritionFacts":
        return NutritionFacts(
            calories  = self.calories  + other.calories,
            protein_g = self.protein_g + other.protein_g,
            carbs_g   = self.carbs_g   + other.carbs_g,
            fat_g     = self.fat_g     + other.fat_g,
            fiber_g   = self.fiber_g   + other.fiber_g,
            sodium_mg = self.sodium_mg + other.sodium_mg,
        )

    def __radd__(self, other: int) -> "NutritionFacts":
        if other == 0:
            return self
        return NotImplemented


@dataclass
class DailyTargets:
    """User-specific daily nutrition goals."""
    calories:  float
    protein_g: float
    carbs_g:   float
    fat_g:     float
    fiber_g:   float = 25.0
    sodium_mg: float = 2300.0


# ---------------------------------------------------------------------------
# TDEE / target calculations
# ---------------------------------------------------------------------------

def calculate_tdee(
    weight_kg: float,
    height_cm: float,
    age: int,
    sex: str,
    activity_level: str = "moderate",
) -> float:
    """
    Estimate Total Daily Energy Expenditure using the Mifflin-St Jeor equation.

    activity_level: sedentary / light / moderate / active / very_active
    """
    if sex.lower() == "male":
        bmr = 10 * weight_kg + 6.25 * height_cm - 5 * age + 5
    elif sex.lower() == "female":
        bmr = 10 * weight_kg + 6.25 * height_cm - 5 * age - 161
    else:
        raise ValueError("sex must be 'male' or 'female'")

    multipliers = {
        "sedentary":  1.2,
        "light":      1.375,
        "moderate":   1.55,
        "active":     1.725,
        "very_active":1.9,
    }
    multiplier = multipliers.get(activity_level.lower())
    if multiplier is None:
        raise ValueError(f"Unknown activity level '{activity_level}'")

    return bmr * multiplier


def build_targets(
    tdee: float,
    goal: str = "maintain",
    protein_ratio: float = 0.30,
    carb_ratio: float = 0.45,
    fat_ratio: float = 0.25,
) -> DailyTargets:
    """
    Derive macro targets from a TDEE and a goal (lose / maintain / gain).
    """
    adjustments = {"lose": -500, "maintain": 0, "gain": 300}
    if goal not in adjustments:
        raise ValueError(f"goal must be one of: {list(adjustments)}")

    target_cal = tdee + adjustments[goal]
    return DailyTargets(
        calories  = target_cal,
        protein_g = (target_cal * protein_ratio) / 4,
        carbs_g   = (target_cal * carb_ratio)    / 4,
        fat_g     = (target_cal * fat_ratio)     / 9,
    )


# ---------------------------------------------------------------------------
# Scoring / summarisation helpers (work with enriched menu-item dicts)
# ---------------------------------------------------------------------------

def score_item(item: dict, targets: DailyTargets, meal_fraction: float = 0.33) -> float:
    """
    Score an enriched menu-item dict based on how well it fits the user's
    per-meal macro targets.  Returns a value in [0, ∞); higher is better.
    """
    nutrition = item.get("nutrition") or {}
    calories = nutrition.get("calories")
    if calories is None:
        return 0.0

    protein = nutrition.get("protein_g") or 0.0
    per_meal_cal     = targets.calories  * meal_fraction
    per_meal_protein = targets.protein_g * meal_fraction

    cal_score     = 1 - abs(calories - per_meal_cal) / per_meal_cal
    protein_score = protein / per_meal_protein if per_meal_protein else 0.0

    return max(0.0, (cal_score + protein_score) / 2)


def summarize(items: list[dict]) -> NutritionFacts:
    """Sum the nutrition facts for a list of enriched menu-item dicts."""
    total = NutritionFacts()
    for item in items:
        n = item.get("nutrition") or {}
        total = total + NutritionFacts(
            calories  = n.get("calories")    or 0,
            protein_g = n.get("protein_g")   or 0,
            carbs_g   = n.get("carbs_g")     or 0,
            fat_g     = n.get("total_fat_g") or 0,
            fiber_g   = n.get("fiber_g")     or 0,
            sodium_mg = n.get("sodium_mg")   or 0,
        )
    return total
