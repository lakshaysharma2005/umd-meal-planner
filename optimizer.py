"""
optimizer.py – Greedy meal plan generator.

Algorithm
---------
For each meal period we run two passes over the filtered, enriched item list:

Phase 1 – Protein-first (up to MAX_PROTEIN_ITEMS items)
    Only considers items with ≥ MIN_CAL_PHASE1 calories AND ≥ MIN_PRO_PHASE1 g
    protein per serving so low-calorie garnishes don't dominate.
    Sorted by protein-per-calorie density DESC; serving counts chosen to close
    the remaining protein gap without busting the calorie budget.

Phase 2 – Aggressive calorie fill (no item-count cap)
    If calories are still below CALORIE_FILL_TARGET (92 %) after Phase 1,
    keep adding the highest-calorie-per-serving items available until the
    target is reached.  This ensures the plan hits the user's daily goals.

Cross-meal deduplication
    optimize_day() tracks used item names across meal periods so the same
    dish does not repeat at every meal.

Meals-per-day
    optimize_day() accepts a meals_per_day parameter (1 / 2 / 3).  Fractions
    are normalised so they always sum to 1.0 across whichever periods are
    planned, guaranteeing the day total matches the full daily target.

Serving counts are clamped to [1, max_servings] and floored so they never
exceed the remaining calorie headroom.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

from nutrition import DailyTargets, NutritionFacts
from profile import UserProfile

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

DEFAULT_MAX_SERVINGS = 3
MAX_PROTEIN_ITEMS    = 4     # Phase 1 cap – at most this many protein sources per meal
CALORIE_FILL_TARGET  = 0.92  # Phase 2 keeps adding items until this fraction is reached

# Phase-1 minimum thresholds – items below these are skipped in the
# protein-first pass so tiny-calorie garnishes (e.g. spinach, mushrooms)
# don't crowd out substantive protein sources.
MIN_CAL_PHASE1: float = 50.0   # kcal per serving
MIN_PRO_PHASE1: float = 1.5    # g protein per serving

# Calorie weights used to split the daily target across meal periods.
# Normalised to sum=1.0 for whichever subset of periods is actually planned.
_BASE_MEAL_FRACTIONS: dict[str, float] = {
    "breakfast": 0.25,
    "brunch":    0.35,
    "lunch":     0.35,
    "dinner":    0.40,
}


# ---------------------------------------------------------------------------
# Data structures
# ---------------------------------------------------------------------------

@dataclass
class PlannedItem:
    """One food item selected for the plan, with a specific serving count."""
    name:         str
    station:      str
    meal_period:  str
    serving_size: str
    servings:     int

    # Per-serving macros (straight from the label)
    cal_per:     float
    protein_per: float
    carbs_per:   float
    fat_per:     float
    fiber_per:   float
    sodium_per:  float

    # ------------------------------------------------------------------
    # Scaled totals (per-serving × servings)
    # ------------------------------------------------------------------

    @property
    def calories(self) -> float:
        return self.cal_per * self.servings

    @property
    def protein_g(self) -> float:
        return self.protein_per * self.servings

    @property
    def carbs_g(self) -> float:
        return self.carbs_per * self.servings

    @property
    def fat_g(self) -> float:
        return self.fat_per * self.servings

    @property
    def fiber_g(self) -> float:
        return self.fiber_per * self.servings

    @property
    def sodium_mg(self) -> float:
        return self.sodium_per * self.servings

    def totals(self) -> NutritionFacts:
        return NutritionFacts(
            calories  = self.calories,
            protein_g = self.protein_g,
            carbs_g   = self.carbs_g,
            fat_g     = self.fat_g,
            fiber_g   = self.fiber_g,
            sodium_mg = self.sodium_mg,
        )


@dataclass
class MealPlan:
    """The selected items for one meal period and their aggregate macros."""
    period:  str               # "Breakfast", "Lunch", "Dinner"
    items:   list[PlannedItem]
    total:   NutritionFacts
    target:  NutritionFacts    # per-meal slice of daily targets


@dataclass
class DayPlan:
    """Full-day plan across all meal periods."""
    hall:    str
    date:    str               # "today" or YYYY-MM-DD
    meals:   list[MealPlan]
    total:   NutritionFacts
    targets: DailyTargets


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

def _nutrition(item: dict) -> dict:
    """Return the nutrition sub-dict, or {} if missing."""
    return item.get("nutrition") or {}


def _facts_from(n: dict) -> NutritionFacts:
    return NutritionFacts(
        calories  = n.get("calories")    or 0.0,
        protein_g = n.get("protein_g")   or 0.0,
        carbs_g   = n.get("carbs_g")     or 0.0,
        fat_g     = n.get("total_fat_g") or 0.0,
        fiber_g   = n.get("fiber_g")     or 0.0,
        sodium_mg = n.get("sodium_mg")   or 0.0,
    )


def _protein_density(item: dict) -> float:
    """protein_g / calories; 0 if no calorie data."""
    n = _nutrition(item)
    cal = n.get("calories") or 0
    pro = n.get("protein_g") or 0
    return pro / cal if cal > 0 else 0.0


def _carb_density(item: dict) -> float:
    """carbs_g / calories; 0 if no calorie data."""
    n = _nutrition(item)
    cal = n.get("calories") or 0
    carb = n.get("carbs_g") or 0
    return carb / cal if cal > 0 else 0.0


def _sum_facts(items: list[PlannedItem]) -> NutritionFacts:
    total = NutritionFacts()
    for pi in items:
        total = total + pi.totals()
    return total


def _per_meal_target(targets: DailyTargets, fraction: float) -> NutritionFacts:
    return NutritionFacts(
        calories  = targets.calories  * fraction,
        protein_g = targets.protein_g * fraction,
        carbs_g   = targets.carbs_g   * fraction,
        fat_g     = targets.fat_g     * fraction,
        fiber_g   = targets.fiber_g   * fraction,
        sodium_mg = targets.sodium_mg * fraction,
    )


def _build_planned_item(item: dict, servings: int) -> PlannedItem:
    n = _nutrition(item)
    return PlannedItem(
        name         = item.get("name", "Unknown"),
        station      = item.get("station", ""),
        meal_period  = item.get("meal", ""),
        serving_size = n.get("serving_size", "1 serving"),
        servings     = servings,
        cal_per      = n.get("calories")    or 0.0,
        protein_per  = n.get("protein_g")   or 0.0,
        carbs_per    = n.get("carbs_g")     or 0.0,
        fat_per      = n.get("total_fat_g") or 0.0,
        fiber_per    = n.get("fiber_g")     or 0.0,
        sodium_per   = n.get("sodium_mg")   or 0.0,
    )


# ---------------------------------------------------------------------------
# Core greedy selector
# ---------------------------------------------------------------------------

def _fractions_for_periods(planned: list[str]) -> dict[str, float]:
    """
    Assign a calorie fraction to each planned period so they sum exactly to 1.0.
    Uses _BASE_MEAL_FRACTIONS as relative weights, then normalises.
    """
    raw   = {p: _BASE_MEAL_FRACTIONS.get(p.lower(), 0.33) for p in planned}
    total = sum(raw.values())
    return {p: v / total for p, v in raw.items()}


def _select_items(
    candidates:     list[dict],
    meal_target:    NutritionFacts,
    max_servings:   int,
    excluded_names: set[str] | None = None,
) -> list[PlannedItem]:
    """
    Two-phase greedy selection for a single meal period.

    Phase 1 – protein-first (up to MAX_PROTEIN_ITEMS):
        Only items with ≥ MIN_CAL_PHASE1 cal AND ≥ MIN_PRO_PHASE1 g protein
        are eligible.  Sorted by protein-per-calorie density DESC; serving
        counts chosen to close the remaining protein gap.

    Phase 2 – aggressive calorie fill (no item-count cap):
        If calories < CALORIE_FILL_TARGET (92 %) after Phase 1, keep adding
        the highest-calorie-per-serving items until the target is reached.
        This ensures the plan actually hits the user's daily nutritional goals.

    Parameters
    ----------
    excluded_names:
        Item names already used in earlier meal periods.  Skipped in Phase 1
        to prevent cross-meal repetition; may still appear in Phase 2 if
        needed to fill the calorie budget.
    """
    excl = excluded_names or set()

    # All items that have calorie data
    scoreable = [c for c in candidates if (_nutrition(c).get("calories") or 0) > 0]

    # ── Phase 1: protein-first (substantive items only) ────────────────────
    phase1_pool = [
        c for c in scoreable
        if (_nutrition(c).get("calories")  or 0) >= MIN_CAL_PHASE1
        and (_nutrition(c).get("protein_g") or 0) >= MIN_PRO_PHASE1
        and c.get("name", "") not in excl
    ]
    phase1_sorted = sorted(phase1_pool, key=_protein_density, reverse=True)

    selected: list[PlannedItem] = []
    used_ids: set[int] = set()
    cal_used = 0.0
    pro_used = 0.0

    for item in phase1_sorted:
        if len(selected) >= MAX_PROTEIN_ITEMS:
            break

        n        = _nutrition(item)
        item_cal = n["calories"]
        item_pro = n.get("protein_g") or 0.0
        cal_left = meal_target.calories - cal_used
        pro_left = meal_target.protein_g - pro_used

        if cal_left <= 0:
            break
        if item_cal > cal_left and selected:
            continue

        if item_pro > 0 and pro_left > 0:
            ideal = math.ceil(pro_left / item_pro)
        else:
            ideal = 1

        max_by_cal = max(1, int(cal_left // item_cal))
        servings   = max(1, min(ideal, max_servings, max_by_cal))

        selected.append(_build_planned_item(item, servings))
        used_ids.add(id(item))
        cal_used += item_cal * servings
        pro_used += item_pro * servings

        if pro_used >= meal_target.protein_g * 0.95:
            break

    # ── Phase 2: aggressive calorie fill (no item-count cap) ──────────────
    # Sort the remaining pool by absolute calories per serving DESC so we
    # fill the budget with as few items as possible.
    if cal_used < meal_target.calories * CALORIE_FILL_TARGET:
        leftover = [c for c in scoreable if id(c) not in used_ids]
        leftover.sort(key=lambda c: _nutrition(c).get("calories") or 0, reverse=True)

        for item in leftover:
            cal_left = meal_target.calories - cal_used
            if cal_left <= 0 or cal_used >= meal_target.calories * CALORIE_FILL_TARGET:
                break

            n        = _nutrition(item)
            item_cal = n["calories"]
            if item_cal > cal_left:
                continue

            max_by_cal = max(1, int(cal_left // item_cal))
            servings   = min(max_servings, max_by_cal)

            selected.append(_build_planned_item(item, servings))
            used_ids.add(id(item))
            cal_used += item_cal * servings

    return selected


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def optimize_meal(
    enriched_items: list[dict],
    profile:        UserProfile,
    period:         str,
    max_servings:   int = DEFAULT_MAX_SERVINGS,
    fraction:       float | None = None,
    excluded_names: set[str] | None = None,
) -> MealPlan:
    """
    Build an optimised plan for one meal period.

    Parameters
    ----------
    enriched_items:
        All menu items for this hall/date, enriched with nutrition data.
    profile:
        User profile supplying macro targets, allergen list, and dietary pref.
    period:
        Meal period label, e.g. "Breakfast".
    max_servings:
        Maximum serving multiplier for any single item.
    fraction:
        Fraction of daily targets allocated to this period.  Defaults to the
        value in _BASE_MEAL_FRACTIONS when called directly (e.g. in tests).
    """
    targets  = profile.daily_targets()
    frac     = fraction if fraction is not None else _BASE_MEAL_FRACTIONS.get(period.lower(), 1 / 3)
    meal_tgt = _per_meal_target(targets, frac)

    candidates = [
        item for item in enriched_items
        if item.get("meal", "").lower() == period.lower()
        and not profile.excludes_item(item)
    ]

    planned = _select_items(candidates, meal_tgt, max_servings, excluded_names)
    total   = _sum_facts(planned)
    return MealPlan(period=period, items=planned, total=total, target=meal_tgt)


def optimize_day(
    enriched_items: list[dict],
    profile:        UserProfile,
    hall:           str = "",
    date:           str = "today",
    meals_per_day:  int = 3,
    max_servings:   int = DEFAULT_MAX_SERVINGS,
) -> DayPlan:
    """
    Build a full-day plan across the requested number of meal periods.

    Parameters
    ----------
    enriched_items:
        Full enriched menu for the chosen hall/date.
    profile:
        User profile.
    hall:
        Dining-hall name (for display only).
    date:
        Date string (for display only).
    meals_per_day:
        How many dining-hall meals the user will eat (1, 2, or 3).
        Selects the last N periods of the day (e.g. 1 → Dinner only,
        2 → Lunch + Dinner) and normalises fractions so they sum to 1.0,
        meaning the combined plan always targets the full daily goal.
    """
    present_periods = {item.get("meal", "") for item in enriched_items}
    canonical_order = ["Breakfast", "Brunch", "Lunch", "Dinner"]
    all_periods     = [p for p in canonical_order if p in present_periods]

    # Select the last `meals_per_day` periods (bias toward dinner)
    n               = min(meals_per_day, len(all_periods))
    planned_periods = all_periods[-n:] if n < len(all_periods) else all_periods

    # Normalised fractions → always sum to 1.0 for the chosen periods
    fractions = _fractions_for_periods(planned_periods)

    used_names: set[str] = set()
    meals: list[MealPlan] = []
    for p in planned_periods:
        meal = optimize_meal(
            enriched_items, profile, p,
            max_servings=max_servings,
            fraction=fractions[p],
            excluded_names=used_names,
        )
        for pi in meal.items:
            used_names.add(pi.name)
        meals.append(meal)

    total   = _sum_facts([pi for meal in meals for pi in meal.items])
    targets = profile.daily_targets()
    return DayPlan(hall=hall, date=date, meals=meals, total=total, targets=targets)


# ---------------------------------------------------------------------------
# Text formatting
# ---------------------------------------------------------------------------

def _pct(actual: float, target: float) -> str:
    """Return '±N%' string showing how close actual is to target."""
    if target == 0:
        return "  n/a"
    delta = (actual - target) / target * 100
    sign  = "+" if delta >= 0 else ""
    return f"{sign}{delta:+.0f}%"


def _bar(actual: float, target: float, width: int = 20) -> str:
    """ASCII progress bar scaled to target."""
    if target == 0:
        return " " * width
    filled = min(width, round(actual / target * width))
    over   = actual > target
    char   = "█" if not over else "▓"
    return char * filled + "░" * (width - filled)


def format_plan(day_plan: DayPlan) -> str:
    """
    Render a DayPlan as a plain-text report.

    Shows per-meal item tables (with serving counts and macros), a per-meal
    total vs. target row, and a full-day summary with percentage closeness.
    """
    tgt = day_plan.targets
    lines: list[str] = []

    header = f" UMD Meal Plan — {day_plan.hall or 'All Halls'}  [{day_plan.date}] "
    lines.append("╔" + "═" * (len(header)) + "╗")
    lines.append("║" + header + "║")
    lines.append("╚" + "═" * (len(header)) + "╝")
    lines.append("")

    for meal in day_plan.meals:
        lines.append(f"  ┌─ {meal.period.upper()} "
                     f"(target {meal.target.calories:.0f} kcal / "
                     f"{meal.target.protein_g:.0f}g protein)")

        if not meal.items:
            lines.append("  │   (no items selected)")
            lines.append("  └" + "─" * 60)
            lines.append("")
            continue

        # Column headers
        col_w = 32
        lines.append(
            f"  │  {'Item':<{col_w}}  {'Srv':>3}  "
            f"{'Cal':>6}  {'Pro':>6}  {'Carb':>6}  {'Fat':>6}"
        )
        lines.append("  │  " + "─" * (col_w + 34))

        for pi in meal.items:
            trunc = pi.name[:col_w]
            srv_label = (
                f"{pi.servings}×" if pi.servings > 1
                else f"1× "
            )
            lines.append(
                f"  │  {trunc:<{col_w}}  {srv_label:>3}  "
                f"{pi.calories:>5.0f}  {pi.protein_g:>5.1f}g "
                f"{pi.carbs_g:>5.1f}g  {pi.fat_g:>5.1f}g"
            )
            if pi.servings > 1:
                lines.append(
                    f"  │  {'  ('+pi.serving_size+' per serving)':<{col_w}}  "
                    f"     "
                    f"{pi.cal_per:>5.0f}  {pi.protein_per:>5.1f}g "
                    f"{pi.carbs_per:>5.1f}g  {pi.fat_per:>5.1f}g  ← per srv"
                )

        lines.append("  │  " + "─" * (col_w + 34))

        t, g = meal.total, meal.target
        lines.append(
            f"  │  {'MEAL TOTAL':<{col_w}}       "
            f"{t.calories:>5.0f}  {t.protein_g:>5.1f}g "
            f"{t.carbs_g:>5.1f}g  {t.fat_g:>5.1f}g"
        )
        lines.append(
            f"  │  {'TARGET':<{col_w}}       "
            f"{g.calories:>5.0f}  {g.protein_g:>5.1f}g "
            f"{g.carbs_g:>5.1f}g  {g.fat_g:>5.1f}g"
        )
        lines.append(
            f"  │  {'DIFFERENCE':<{col_w}}       "
            f"{_pct(t.calories,g.calories):>6}  "
            f"{_pct(t.protein_g,g.protein_g):>6}  "
            f"{_pct(t.carbs_g,g.carbs_g):>6}  "
            f"{_pct(t.fat_g,g.fat_g):>6}"
        )
        lines.append("  └" + "─" * 60)
        lines.append("")

    # ── Day summary ────────────────────────────────────────────────────────
    t   = day_plan.total
    dt  = tgt   # DailyTargets
    lines.append("  ╔═ DAY TOTAL vs. DAILY TARGETS " + "═" * 29 + "╗")
    lines.append(f"  ║  {'Nutrient':<14} {'Actual':>8} {'Target':>8}  "
                 f"{'Diff':>6}  {'Progress':<22}  ║")
    lines.append("  ╠" + "═" * 60 + "╣")

    def _row(label, actual, target, unit):
        bar  = _bar(actual, target)
        pct  = _pct(actual, target)
        return (f"  ║  {label:<14} {actual:>6.0f}{unit}  {target:>6.0f}{unit}  "
                f"{pct:>6}  {bar}  ║")

    lines.append(_row("Calories",  t.calories,  dt.calories,  " kcal"))
    lines.append(_row("Protein",   t.protein_g, dt.protein_g, "g    "))
    lines.append(_row("Carbs",     t.carbs_g,   dt.carbs_g,   "g    "))
    lines.append(_row("Fat",       t.fat_g,     dt.fat_g,     "g    "))
    lines.append(_row("Fiber",     t.fiber_g,   dt.fiber_g,   "g    "))
    lines.append(_row("Sodium",  t.sodium_mg,   dt.sodium_mg, "mg   "))
    lines.append("  ╚" + "═" * 60 + "╝")

    return "\n".join(lines)
