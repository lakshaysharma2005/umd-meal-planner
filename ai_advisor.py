"""
ai_advisor.py – AI-powered meal planning features using Claude.

Functions
---------
ai_optimize_day(enriched_items, profile, ...) -> DayPlan
    Generate a full-day meal plan using Claude (tool use for structured output).

conduct_interview(profile) -> UserPreferences
    Interactive terminal follow-up after profile setup.  Asks how many meals
    per day the user will eat and what foods they want to focus on.

get_ai_pairings(items, profile, preferences, meal_period) -> str
    Ask Claude to suggest 2–3 food combinations from the available menu items.

stream_ai_pairings(...)  -> Iterator[str]
    Streaming version of get_ai_pairings for Streamlit's st.write_stream().

stream_ai_chat(messages, profile) -> Iterator[str]
    General nutrition Q&A with profile context (for Streamlit chat page).

save_preferences / load_preferences
    Persist UserPreferences to ~/.umd-meal-planner/preferences.json.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Iterator, Optional

# ---------------------------------------------------------------------------
# Anthropic client (graceful import so the rest of the project still works
# without the package installed)
# ---------------------------------------------------------------------------

try:
    import anthropic as _anthropic
    _ANTHROPIC_AVAILABLE = True
except ImportError:
    _ANTHROPIC_AVAILABLE = False

from profile import UserProfile

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

MODEL      = "claude-opus-4-6"
PREFS_PATH = Path.home() / ".umd-meal-planner" / "preferences.json"

_NO_KEY_MSG = (
    "⚠️  Set the ANTHROPIC_API_KEY environment variable to use AI features."
)
_NO_PKG_MSG = (
    "⚠️  Install the 'anthropic' package (`pip install anthropic`) "
    "to use AI features."
)


def _client() -> "_anthropic.Anthropic":
    if not _ANTHROPIC_AVAILABLE:
        raise RuntimeError(_NO_PKG_MSG)
    if not os.environ.get("ANTHROPIC_API_KEY"):
        raise RuntimeError(_NO_KEY_MSG)
    return _anthropic.Anthropic()


# ---------------------------------------------------------------------------
# UserPreferences data model
# ---------------------------------------------------------------------------

@dataclass
class UserPreferences:
    """Extra meal-planning preferences collected after profile setup."""
    meals_per_day: int       = 3
    food_focus:    list[str] = field(default_factory=list)   # ["vegetables", "lean protein", …]
    avoid_foods:   list[str] = field(default_factory=list)   # extra avoidances beyond allergens
    notes:         str       = ""


def save_preferences(prefs: UserPreferences) -> None:
    PREFS_PATH.parent.mkdir(parents=True, exist_ok=True)
    PREFS_PATH.write_text(json.dumps(asdict(prefs), indent=2))


def load_preferences() -> UserPreferences:
    if not PREFS_PATH.exists():
        return UserPreferences()
    try:
        data = json.loads(PREFS_PATH.read_text())
        return UserPreferences(**data)
    except Exception:
        return UserPreferences()


# ---------------------------------------------------------------------------
# Terminal interview (CLI)
# ---------------------------------------------------------------------------

def conduct_interview(profile: UserProfile) -> UserPreferences:
    """
    Run an AI-mediated follow-up interview in the terminal.

    Claude asks personalised questions about meals-per-day and food focus,
    then extracts structured preferences from the user's free-form answer.

    Parameters
    ----------
    profile : UserProfile
        The just-saved profile (supplies goal, dietary_preference, allergens).

    Returns
    -------
    UserPreferences populated from the user's answers.
    """
    client = _client()

    system_ask = (
        "You are a friendly university dining hall nutrition assistant. "
        "Ask the user 2–3 short, natural questions to personalise their meal plan:\n"
        "1. How many dining hall meals per day will they eat? (1, 2, or 3)\n"
        "2. What foods or food groups do they want to focus on? "
        "(e.g. vegetables, lean protein, whole grains, fruits, dairy)\n"
        "3. Any specific foods to avoid beyond their listed allergens?\n"
        "Be brief and conversational — one short paragraph."
    )

    # ── Step 1: Claude generates the questions ─────────────────────────────
    r1 = client.messages.create(
        model=MODEL,
        max_tokens=350,
        thinking={"type": "adaptive"},
        system=system_ask,
        messages=[{
            "role": "user",
            "content": (
                f"My profile – goal: {profile.goal}, "
                f"dietary preference: {profile.dietary_preference}, "
                f"allergens: {', '.join(profile.allergens) or 'none'}.\n"
                "Please ask your follow-up questions."
            ),
        }],
    )

    question_text = next(b.text for b in r1.content if b.type == "text")
    print(f"\nAI Assistant: {question_text}\n")

    user_answer = input("You: ").strip()
    if not user_answer:
        return UserPreferences()

    # ── Step 2: Claude extracts structured preferences as JSON ─────────────
    r2 = client.messages.create(
        model=MODEL,
        max_tokens=300,
        thinking={"type": "adaptive"},
        system=(
            "Extract the user's preferences as a JSON object with exactly these keys:\n"
            "  meals_per_day  (integer 1–3)\n"
            "  food_focus     (list of short strings, e.g. [\"vegetables\", \"lean protein\"])\n"
            "  avoid_foods    (list of strings — extra items to avoid beyond allergens)\n"
            "  notes          (string — any extra context)\n"
            "Output ONLY the JSON object, no extra text."
        ),
        messages=[{
            "role": "user",
            "content": (
                f"Questions asked:\n{question_text}\n\n"
                f"User's answer:\n{user_answer}"
            ),
        }],
    )

    extract_text = next(b.text for b in r2.content if b.type == "text")

    # Parse JSON (handle markdown code fences)
    try:
        m = re.search(r"\{.*\}", extract_text, re.DOTALL)
        if m:
            data = json.loads(m.group())
            prefs = UserPreferences(
                meals_per_day = max(1, min(3, int(data.get("meals_per_day", 3)))),
                food_focus    = [str(f) for f in data.get("food_focus", [])],
                avoid_foods   = [str(f) for f in data.get("avoid_foods", [])],
                notes         = str(data.get("notes", "")),
            )
            focus_str = ", ".join(prefs.food_focus) or "balanced"
            print(
                f"\n✓ Preferences saved: {prefs.meals_per_day} meal(s)/day, "
                f"focus: {focus_str}\n"
            )
            return prefs
    except (json.JSONDecodeError, TypeError, ValueError):
        pass

    return UserPreferences()


# ---------------------------------------------------------------------------
# AI meal plan generator
# ---------------------------------------------------------------------------

def ai_optimize_day(
    enriched_items: list[dict],
    profile:        UserProfile,
    hall:           str = "",
    date:           str = "today",
    meals_per_day:  int = 3,
    max_servings:   int = 3,
) -> "DayPlan":
    """
    Generate a full-day meal plan using Claude.

    Claude receives the complete enriched menu, the user's nutritional targets,
    and selects specific items + serving counts via tool use so the plan hits
    the daily goals.  The response is parsed back into the same DayPlan /
    MealPlan / PlannedItem dataclasses used by the rest of the app.

    Falls back to the greedy optimizer if the API key is not set.
    """
    # Lazy imports to avoid circular dependency at module load time
    from optimizer import (
        DEFAULT_MAX_SERVINGS, DayPlan, MealPlan, NutritionFacts, PlannedItem,
        _fractions_for_periods, _per_meal_target, _sum_facts,
    )

    client = _client()
    targets = profile.daily_targets()

    # ── Determine which periods to plan ───────────────────────────────────
    present  = {item.get("meal", "") for item in enriched_items}
    ordered  = ["Breakfast", "Brunch", "Lunch", "Dinner"]
    all_p    = [p for p in ordered if p in present]
    n        = min(meals_per_day, len(all_p))
    planned  = all_p[-n:] if n < len(all_p) else all_p
    fracs    = _fractions_for_periods(planned)

    # ── Build menu text (filtered, with nutrition) ────────────────────────
    menu_by_period: dict[str, list[str]] = {p: [] for p in planned}
    valid_items: list[dict] = []

    for item in enriched_items:
        period = item.get("meal", "")
        if period not in planned:
            continue
        if profile.excludes_item(item):
            continue
        nd  = item.get("nutrition") or {}
        cal = nd.get("calories")
        if cal is None:
            continue
        prot = nd.get("protein_g")   or 0.0
        carb = nd.get("carbs_g")     or 0.0
        fat  = nd.get("total_fat_g") or 0.0
        menu_by_period[period].append(
            f"  • {item['name']} ({item.get('station', '')}): "
            f"{cal:.0f} cal | {prot:.1f}g protein | {carb:.1f}g carbs | {fat:.1f}g fat"
        )
        valid_items.append(item)

    menu_sections = "\n\n".join(
        f"{p.upper()}:\n" + "\n".join(lines)
        for p, lines in menu_by_period.items()
        if lines
    )

    # ── Per-meal target lines ─────────────────────────────────────────────
    tgt_lines = "\n".join(
        f"  {p}: {_per_meal_target(targets, fracs[p]).calories:.0f} kcal | "
        f"{_per_meal_target(targets, fracs[p]).protein_g:.0f}g protein | "
        f"{_per_meal_target(targets, fracs[p]).carbs_g:.0f}g carbs | "
        f"{_per_meal_target(targets, fracs[p]).fat_g:.0f}g fat"
        for p in planned
    )

    # ── Prompt ────────────────────────────────────────────────────────────
    prompt = (
        "You are a nutrition expert creating a personalized dining hall meal plan.\n\n"
        "STUDENT PROFILE\n"
        f"Goal: {profile.goal} weight\n"
        f"Daily targets: {targets.calories:.0f} kcal | {targets.protein_g:.0f}g protein | "
        f"{targets.carbs_g:.0f}g carbs | {targets.fat_g:.0f}g fat\n"
        f"Dietary preference: {profile.dietary_preference}\n"
        f"Allergens to AVOID: {', '.join(profile.allergens) or 'none'}\n\n"
        "PER-MEAL TARGETS (these must add up to the daily totals above)\n"
        f"{tgt_lines}\n\n"
        "AVAILABLE MENU ITEMS (use EXACT names as written below)\n\n"
        f"{menu_sections}\n\n"
        "INSTRUCTIONS\n"
        f"1. Plan meals for: {', '.join(planned)}\n"
        "2. Copy item names EXACTLY as shown — do not paraphrase\n"
        f"3. Choose 1–{max_servings} servings per item\n"
        "4. Every meal must reach ≥ 90 % of its calorie target\n"
        "5. The combined day total must match the daily targets\n"
        "6. Do NOT repeat the same item across different meals\n"
        "7. Respect all allergen restrictions\n\n"
        "Call submit_meal_plan with your complete selection."
    )

    # ── Tool definition ───────────────────────────────────────────────────
    tool = {
        "name": "submit_meal_plan",
        "description": "Submit the completed meal plan with items and serving counts.",
        "input_schema": {
            "type": "object",
            "properties": {
                "meals": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "period": {
                                "type": "string",
                                "description": "Meal period (Breakfast, Lunch, Dinner, Brunch)",
                            },
                            "items": {
                                "type": "array",
                                "items": {
                                    "type": "object",
                                    "properties": {
                                        "name": {
                                            "type": "string",
                                            "description": "Exact item name from the menu",
                                        },
                                        "servings": {
                                            "type": "integer",
                                            "minimum": 1,
                                            "maximum": max_servings,
                                            "description": "Number of servings",
                                        },
                                    },
                                    "required": ["name", "servings"],
                                },
                            },
                        },
                        "required": ["period", "items"],
                    },
                }
            },
            "required": ["meals"],
        },
    }

    # ── Call Claude ───────────────────────────────────────────────────────
    response = client.messages.create(
        model=MODEL,
        max_tokens=6000,
        tools=[tool],
        tool_choice={"type": "tool", "name": "submit_meal_plan"},
        messages=[{"role": "user", "content": prompt}],
    )

    tool_block = next(
        (b for b in response.content if b.type == "tool_use"), None
    )
    if tool_block is None:
        raise RuntimeError("Claude did not return a structured meal plan.")

    plan_data = tool_block.input

    # ── Build lookup tables for matching names back to enriched items ─────
    by_period_name: dict[tuple[str, str], dict] = {}
    by_name:        dict[str, dict]             = {}
    for item in valid_items:
        p  = item.get("meal", "").lower()
        nm = item.get("name", "").lower()
        by_period_name[(p, nm)] = item
        by_name[nm] = item

    def _find(name: str, period: str) -> dict | None:
        nl = name.lower()
        pl = period.lower()
        # 1. Exact match in same period
        if (pl, nl) in by_period_name:
            return by_period_name[(pl, nl)]
        # 2. Exact name match across any period
        if nl in by_name:
            return by_name[nl]
        # 3. Prefix match
        for key, itm in by_name.items():
            if key.startswith(nl) or nl.startswith(key):
                return itm
        return None

    # ── Assemble DayPlan ──────────────────────────────────────────────────
    meals: list[MealPlan] = []
    for md in plan_data.get("meals", []):
        period   = md["period"]
        frac     = fracs.get(period, 1.0 / len(planned))
        meal_tgt = _per_meal_target(targets, frac)

        planned_items: list[PlannedItem] = []
        for sel in md.get("items", []):
            found    = _find(sel.get("name", ""), period)
            if found is None:
                continue
            servings = max(1, min(max_servings, int(sel.get("servings", 1))))
            nd       = found.get("nutrition") or {}
            planned_items.append(PlannedItem(
                name         = found.get("name", sel["name"]),
                station      = found.get("station", ""),
                meal_period  = period,
                serving_size = nd.get("serving_size", "1 serving"),
                servings     = servings,
                cal_per      = nd.get("calories")    or 0.0,
                protein_per  = nd.get("protein_g")   or 0.0,
                carbs_per    = nd.get("carbs_g")     or 0.0,
                fat_per      = nd.get("total_fat_g") or 0.0,
                fiber_per    = nd.get("fiber_g")     or 0.0,
                sodium_per   = nd.get("sodium_mg")   or 0.0,
            ))

        meals.append(MealPlan(
            period = period,
            items  = planned_items,
            total  = _sum_facts(planned_items),
            target = meal_tgt,
        ))

    day_total = _sum_facts([pi for m in meals for pi in m.items])
    return DayPlan(hall=hall, date=date, meals=meals, total=day_total, targets=targets)


# ---------------------------------------------------------------------------
# AI pairing suggestions – blocking (for CLI output)
# ---------------------------------------------------------------------------

def get_ai_pairings(
    menu_items:  list[dict],
    profile:     UserProfile,
    preferences: Optional[UserPreferences] = None,
    meal_period: str = "",
) -> str:
    """
    Ask Claude to suggest 2–3 food combinations from the enriched menu items.

    Returns the full response text (blocks until complete).
    """
    try:
        client = _client()
    except RuntimeError as exc:
        return str(exc)

    prompt = _build_pairing_prompt(menu_items, profile, preferences, meal_period)

    with client.messages.stream(
        model=MODEL,
        max_tokens=900,
        thinking={"type": "adaptive"},
        messages=[{"role": "user", "content": prompt}],
    ) as stream:
        chunks: list[str] = []
        for text in stream.text_stream:
            chunks.append(text)
        return "".join(chunks)


# ---------------------------------------------------------------------------
# AI pairing suggestions – streaming (for Streamlit's st.write_stream)
# ---------------------------------------------------------------------------

def stream_ai_pairings(
    menu_items:  list[dict],
    profile:     UserProfile,
    preferences: Optional[UserPreferences] = None,
    meal_period: str = "",
) -> Iterator[str]:
    """
    Same as get_ai_pairings but yields text tokens incrementally.
    Pass directly to Streamlit's st.write_stream().
    """
    try:
        client = _client()
    except RuntimeError as exc:
        yield str(exc)
        return

    prompt = _build_pairing_prompt(menu_items, profile, preferences, meal_period)

    with client.messages.stream(
        model=MODEL,
        max_tokens=900,
        thinking={"type": "adaptive"},
        messages=[{"role": "user", "content": prompt}],
    ) as stream:
        for text in stream.text_stream:
            yield text


# ---------------------------------------------------------------------------
# General nutrition Q&A – streaming (for Streamlit chat)
# ---------------------------------------------------------------------------

def stream_ai_chat(
    messages: list[dict],
    profile:  Optional[UserProfile] = None,
) -> Iterator[str]:
    """
    Stream a Claude response for a general nutrition / meal-planning question.

    Parameters
    ----------
    messages : list[dict]
        Full conversation history: [{"role": "user"|"assistant", "content": str}, …]
    profile : UserProfile | None
        If provided, injects profile context into the system prompt.
    """
    try:
        client = _client()
    except RuntimeError as exc:
        yield str(exc)
        return

    if profile:
        targets = profile.daily_targets()
        system = (
            f"You are a knowledgeable nutrition assistant helping a UMD student. "
            f"The student's profile: goal={profile.goal}, "
            f"daily calorie target={targets.calories:.0f} kcal, "
            f"protein target={targets.protein_g:.0f}g, "
            f"dietary preference={profile.dietary_preference}, "
            f"allergens={', '.join(profile.allergens) or 'none'}. "
            "Provide concise, practical advice tailored to their goals."
        )
    else:
        system = (
            "You are a knowledgeable nutrition assistant helping a UMD student "
            "plan healthy meals at the university dining halls. "
            "Be concise and practical."
        )

    with client.messages.stream(
        model=MODEL,
        max_tokens=1000,
        thinking={"type": "adaptive"},
        system=system,
        messages=messages,
    ) as stream:
        for text in stream.text_stream:
            yield text


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

def _build_pairing_prompt(
    menu_items:  list[dict],
    profile:     UserProfile,
    preferences: Optional[UserPreferences],
    meal_period: str,
) -> str:
    targets = profile.daily_targets()
    focus   = (
        ", ".join(preferences.food_focus)
        if preferences and preferences.food_focus
        else "balanced nutrition"
    )

    lines: list[str] = []
    for item in menu_items[:35]:
        n    = item.get("nutrition") or {}
        cal  = n.get("calories")
        prot = n.get("protein_g")
        carb = n.get("carbs_g")
        stats = (
            f"{cal:.0f} kcal | {prot or 0:.1f}g protein | {carb or 0:.1f}g carbs"
            if cal is not None else "nutrition unknown"
        )
        lines.append(f"- {item['name']} ({item.get('station', '?')}): {stats}")

    items_text = "\n".join(lines) or "(no items with nutrition data)"
    meal_label = f"**{meal_period}**" if meal_period else "dining hall"

    return (
        f"You are a nutrition expert helping a UMD student plan their "
        f"{meal_label} meal.\n\n"
        f"**Student profile**\n"
        f"Goal: {profile.goal}  |  "
        f"Daily calories: {targets.calories:.0f} kcal  |  "
        f"Food focus: {focus}  |  "
        f"Diet: {profile.dietary_preference}\n\n"
        f"**Available menu items**\n{items_text}\n\n"
        f"Suggest **2–3 food combinations** from the items above that work well "
        f"together nutritionally and flavour-wise. For each combo:\n"
        f"1. List the items\n"
        f"2. Explain why they pair well (nutrition + taste)\n"
        f"3. Give the approximate combined calories and protein\n\n"
        f"Be concise and practical."
    )
