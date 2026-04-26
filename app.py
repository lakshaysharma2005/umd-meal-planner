"""
app.py – Streamlit web frontend for UMD Meal Planner.

Run with:
    streamlit run app.py --server.port 8000
"""

from __future__ import annotations

import os
import sys
from datetime import date, timedelta
from pathlib import Path

import streamlit as st

# Make sure project modules are importable regardless of working directory
sys.path.insert(0, str(Path(__file__).parent))

from nutrition import enrich_menu, scrape_nutrition
from optimizer import optimize_day
from profile import (
    VALID_ACTIVITY_LEVELS,
    VALID_DIET_PREFS,
    VALID_GOALS,
    UserProfile,
    load_profile,
    profile_exists,
    save_profile,
)
from scraper import DINING_HALL_NAMES, DINING_HALLS, scrape_menu

# ---------------------------------------------------------------------------
# Page config (must be first Streamlit call)
# ---------------------------------------------------------------------------

st.set_page_config(
    page_title="UMD Meal Planner",
    page_icon="🍽️",
    layout="wide",
    initial_sidebar_state="expanded",
)

# ---------------------------------------------------------------------------
# Session-state defaults
# ---------------------------------------------------------------------------

def _init_state() -> None:
    defaults = {
        "page":           "Meal Plan",
        "menu_cache":     {},   # (hall, date_str) → list[dict]
        "enriched_cache": {},   # (hall, date_str) → list[dict]
        "day_plan":       None,
        "plan_key":       None, # (hall, date_str) to detect stale plan
        "chat_messages":  [],
        "nutrition_result": None,
    }
    for k, v in defaults.items():
        st.session_state.setdefault(k, v)

_init_state()

# ---------------------------------------------------------------------------
# Sidebar navigation
# ---------------------------------------------------------------------------

PAGES = ["🥗 Meal Plan", "📋 Menu", "🔍 Nutrition", "👤 Profile", "🤖 AI Advisor"]

with st.sidebar:
    st.title("🍽️ UMD Meal Planner")
    st.caption("Eat well at UMD dining halls")
    st.divider()

    selected = st.radio("Go to", PAGES, label_visibility="collapsed")
    page_key = selected.split(" ", 1)[1]   # strip emoji

    st.divider()

    # Profile status
    if profile_exists():
        try:
            _p = load_profile()
            st.success(f"Profile: **{_p.name}**")
        except Exception:
            st.error("Profile corrupted — re-run setup")
    else:
        st.warning("No profile yet — visit **Profile**")

    # API key status
    if os.environ.get("ANTHROPIC_API_KEY"):
        st.success("AI: API key set ✓")
    else:
        st.info("AI: set `ANTHROPIC_API_KEY` for AI features")


# ---------------------------------------------------------------------------
# Helper: load profile (with Streamlit error gate)
# ---------------------------------------------------------------------------

def _get_profile() -> UserProfile | None:
    if not profile_exists():
        st.warning("No profile found. Please fill in your **Profile** first.")
        return None
    try:
        return load_profile()
    except Exception as exc:
        st.error(f"Could not load profile: {exc}")
        return None


# ---------------------------------------------------------------------------
# Helper: colour a metric delta
# ---------------------------------------------------------------------------

def _delta_color(actual: float, target: float) -> str:
    if target == 0:
        return "off"
    pct = abs(actual - target) / target
    return "normal" if pct <= 0.10 else "inverse"


# ---------------------------------------------------------------------------
# ── PAGE: Meal Plan ─────────────────────────────────────────────────────────
# ---------------------------------------------------------------------------

def page_meal_plan() -> None:
    st.header("🥗 Meal Plan")
    st.caption("Generate a full-day optimised plan for any dining hall.")

    profile = _get_profile()
    if profile is None:
        return

    # ── Controls ─────────────────────────────────────────────────────────
    col1, col2, col3, col4 = st.columns([2, 2, 2, 1])

    with col1:
        hall_display = list(DINING_HALL_NAMES.values())
        hall_keys    = list(DINING_HALL_NAMES.keys())
        default_hall = (
            hall_keys.index(profile.preferred_halls[0])
            if profile.preferred_halls and profile.preferred_halls[0] in hall_keys
            else 0
        )
        hall_choice = st.selectbox("Dining Hall", hall_display, index=default_hall)
        hall_key    = hall_keys[hall_display.index(hall_choice)]

    with col2:
        plan_date = st.date_input(
            "Date",
            value=date.today(),
            min_value=date.today() - timedelta(days=7),
            max_value=date.today() + timedelta(days=14),
        )
        date_str = plan_date.strftime("%Y-%m-%d")

    with col3:
        meals_per_day = st.selectbox(
            "Meals at dining hall today",
            options=[1, 2, 3],
            index=2,
            format_func=lambda n: {
                1: "1 meal  (dinner only)",
                2: "2 meals  (lunch + dinner)",
                3: "3 meals  (breakfast + lunch + dinner)",
            }[n],
        )

    with col4:
        max_servings = st.number_input("Max portions / item", min_value=1, max_value=5, value=3)

    generate = st.button("⚡ Generate Plan", type="primary", use_container_width=True)

    # ── Scrape + enrich + optimise ────────────────────────────────────────
    cache_key = (hall_key, date_str)

    if generate:
        with st.spinner(f"Scraping {hall_choice}…"):
            try:
                raw = scrape_menu(hall_key, date_str)
                st.session_state.menu_cache[cache_key] = raw
            except Exception as exc:
                st.error(f"Could not fetch menu: {exc}")
                return

        with st.spinner("Fetching nutrition data (uses cache)…"):
            enriched = enrich_menu(raw)
            st.session_state.enriched_cache[cache_key] = enriched

        with st.spinner("Claude is planning your meals… (this may take ~15 seconds)"):
            try:
                from ai_advisor import ai_optimize_day
                day_plan = ai_optimize_day(
                    enriched,
                    profile,
                    hall=hall_choice,
                    date=date_str,
                    meals_per_day=int(meals_per_day),
                    max_servings=int(max_servings),
                )
            except RuntimeError as exc:
                st.warning(f"AI unavailable ({exc}) — using built-in optimizer instead.")
                day_plan = optimize_day(
                    enriched, profile,
                    hall=hall_choice, date=date_str,
                    meals_per_day=int(meals_per_day),
                    max_servings=int(max_servings),
                )
            st.session_state.day_plan  = day_plan
            st.session_state.plan_key  = cache_key

    day_plan = st.session_state.day_plan
    if day_plan is None:
        st.info("Click **Generate Plan** to get started.")
        return

    # Guard against stale plan from a different hall/date
    if st.session_state.plan_key != cache_key:
        st.info("Settings changed — click **Generate Plan** to refresh.")
        return

    # ── Render meals ──────────────────────────────────────────────────────
    targets = day_plan.targets

    MEAL_COLORS = {
        "breakfast": "#f5a623",
        "brunch":    "#bd10e0",
        "lunch":     "#7ed321",
        "dinner":    "#4a90e2",
    }

    for meal in day_plan.meals:
        color  = MEAL_COLORS.get(meal.period.lower(), "#888")
        pct    = meal.total.calories / meal.target.calories * 100 if meal.target.calories else 0

        with st.expander(
            f"**{meal.period}** — "
            f"{meal.total.calories:.0f} / {meal.target.calories:.0f} kcal  "
            f"({pct:.0f}%)",
            expanded=True,
        ):
            if not meal.items:
                st.warning("No items selected for this meal period.")
            else:
                rows = []
                for pi in meal.items:
                    rows.append({
                        "Station":  pi.station,
                        "Item":     pi.name,
                        "Servings": f"{pi.servings}× {pi.serving_size}",
                        "Cal":      f"{pi.calories:.0f}",
                        "Protein":  f"{pi.protein_g:.1f} g",
                        "Carbs":    f"{pi.carbs_g:.1f} g",
                        "Fat":      f"{pi.fat_g:.1f} g",
                    })
                st.dataframe(rows, use_container_width=True, hide_index=True)

            # Subtotal progress bars
            sub_col1, sub_col2, sub_col3, sub_col4 = st.columns(4)
            sub_col1.metric(
                "Calories",
                f"{meal.total.calories:.0f}",
                f"target {meal.target.calories:.0f}",
                delta_color="off",
            )
            sub_col2.metric("Protein",  f"{meal.total.protein_g:.1f} g",
                            f"target {meal.target.protein_g:.1f} g", delta_color="off")
            sub_col3.metric("Carbs",    f"{meal.total.carbs_g:.1f} g",
                            f"target {meal.target.carbs_g:.1f} g",   delta_color="off")
            sub_col4.metric("Fat",      f"{meal.total.fat_g:.1f} g",
                            f"target {meal.target.fat_g:.1f} g",     delta_color="off")

            # AI pairings
            enriched_cached = st.session_state.enriched_cache.get(cache_key, [])
            meal_items = [
                i for i in enriched_cached
                if i.get("meal", "").lower() == meal.period.lower()
            ]
            if st.button(f"🤖 AI Pairings for {meal.period}", key=f"ai_{meal.period}"):
                if not os.environ.get("ANTHROPIC_API_KEY"):
                    st.warning("Set `ANTHROPIC_API_KEY` to use AI pairings.")
                else:
                    try:
                        from ai_advisor import load_preferences, stream_ai_pairings
                        prefs = load_preferences()
                        with st.container(border=True):
                            st.markdown("**AI Pairing Suggestions**")
                            st.write_stream(
                                stream_ai_pairings(meal_items, profile, prefs, meal.period)
                            )
                    except Exception as exc:
                        st.error(f"AI error: {exc}")

    # ── Day totals ────────────────────────────────────────────────────────
    st.divider()
    st.subheader("Day Totals vs. Targets")

    total = day_plan.total
    c1, c2, c3, c4, c5, c6 = st.columns(6)

    def _metric(col, label, actual, target, unit):
        diff = actual - target
        sign = "+" if diff >= 0 else ""
        col.metric(label, f"{actual:.0f} {unit}",
                   f"{sign}{diff:.0f} {unit}",
                   delta_color=_delta_color(actual, target))

    _metric(c1, "Calories",  total.calories,  targets.calories,  "kcal")
    _metric(c2, "Protein",   total.protein_g, targets.protein_g, "g")
    _metric(c3, "Carbs",     total.carbs_g,   targets.carbs_g,   "g")
    _metric(c4, "Fat",       total.fat_g,     targets.fat_g,     "g")
    _metric(c5, "Fiber",     total.fiber_g,   targets.fiber_g,   "g")
    _metric(c6, "Sodium",    total.sodium_mg, targets.sodium_mg, "mg")


# ---------------------------------------------------------------------------
# ── PAGE: Menu ──────────────────────────────────────────────────────────────
# ---------------------------------------------------------------------------

def page_menu() -> None:
    st.header("📋 Menu")
    st.caption("Browse what's available at each dining hall today.")

    col1, col2, col3 = st.columns([2, 2, 2])

    with col1:
        hall_display = list(DINING_HALL_NAMES.values())
        hall_keys    = list(DINING_HALL_NAMES.keys())
        hall_choice  = st.selectbox("Dining Hall", hall_display)
        hall_key     = hall_keys[hall_display.index(hall_choice)]

    with col2:
        menu_date = st.date_input(
            "Date",
            value=date.today(),
            min_value=date.today() - timedelta(days=7),
            max_value=date.today() + timedelta(days=14),
        )
        date_str = menu_date.strftime("%Y-%m-%d")

    with col3:
        meal_filter = st.selectbox(
            "Meal period", ["All", "Breakfast", "Brunch", "Lunch", "Dinner"]
        )

    diet_col1, diet_col2, diet_col3 = st.columns(3)
    vegan_only = diet_col1.checkbox("Vegan only")
    veg_only   = diet_col2.checkbox("Vegetarian only")
    use_profile_filter = diet_col3.checkbox("Apply profile filters", value=True)

    browse = st.button("🔍 Browse Menu", type="primary")

    if not browse:
        st.info("Select options above and click **Browse Menu**.")
        return

    cache_key = (hall_key, date_str)
    if cache_key not in st.session_state.menu_cache:
        with st.spinner(f"Fetching {hall_choice} menu…"):
            try:
                items = scrape_menu(hall_key, date_str)
                st.session_state.menu_cache[cache_key] = items
            except Exception as exc:
                st.error(f"Could not fetch menu: {exc}")
                return
    else:
        items = st.session_state.menu_cache[cache_key]

    # Apply filters
    if meal_filter != "All":
        items = [i for i in items if i["meal"].lower() == meal_filter.lower()]
    if vegan_only:
        items = [i for i in items if "vegan" in i.get("tags", [])]
    elif veg_only:
        items = [i for i in items
                 if "vegetarian" in i.get("tags", []) or "vegan" in i.get("tags", [])]

    if use_profile_filter and profile_exists():
        try:
            p = load_profile()
            items = [i for i in items if not p.excludes_item(i)]
        except Exception:
            pass

    if not items:
        st.warning("No items match the selected filters.")
        return

    st.success(f"{len(items)} items found at {hall_choice}")

    # Group by meal period
    by_period: dict[str, list[dict]] = {}
    for item in items:
        by_period.setdefault(item.get("meal", "Other"), []).append(item)

    for period_name, period_items in by_period.items():
        with st.expander(f"**{period_name}** ({len(period_items)} items)", expanded=True):
            rows = []
            for item in period_items:
                tags = item.get("tags", [])
                rows.append({
                    "Station": item.get("station", ""),
                    "Item":    item.get("name", ""),
                    "Tags":    ", ".join(tags),
                })
            st.dataframe(rows, use_container_width=True, hide_index=True)


# ---------------------------------------------------------------------------
# ── PAGE: Nutrition ─────────────────────────────────────────────────────────
# ---------------------------------------------------------------------------

def page_nutrition() -> None:
    st.header("🔍 Nutrition Lookup")
    st.caption("Look up the full nutrition label for any menu item.")

    col1, col2, col3 = st.columns([2, 2, 2])
    with col1:
        hall_display = list(DINING_HALL_NAMES.values())
        hall_keys    = list(DINING_HALL_NAMES.keys())
        hall_choice  = st.selectbox("Dining Hall", hall_display, index=2)  # 251north default
        hall_key     = hall_keys[hall_display.index(hall_choice)]
    with col2:
        lookup_date = st.date_input("Date", value=date.today())
        date_str    = lookup_date.strftime("%Y-%m-%d")
    with col3:
        query = st.text_input("Search item name", placeholder="e.g. Chicken, French Toast…")

    search = st.button("🔍 Search", type="primary")

    if not search or not query:
        st.info("Enter an item name and click **Search**.")
        return

    cache_key = (hall_key, date_str)
    if cache_key not in st.session_state.menu_cache:
        with st.spinner("Fetching menu…"):
            try:
                items = scrape_menu(hall_key, date_str)
                st.session_state.menu_cache[cache_key] = items
            except Exception as exc:
                st.error(f"Could not fetch menu: {exc}")
                return
    else:
        items = st.session_state.menu_cache[cache_key]

    matches = [i for i in items if query.lower() in i.get("name", "").lower()]
    if not matches:
        st.warning(f"No items matching '{query}' found at {hall_choice}.")
        return

    if len(matches) == 1:
        chosen = matches[0]
    else:
        names  = [f"{m['name']}  ({m['meal']} – {m['station']})" for m in matches[:10]]
        choice = st.selectbox(f"Found {len(matches)} matches — pick one:", names)
        chosen = matches[names.index(choice)]

    url = chosen.get("label_url", "")
    if not url:
        st.warning("No nutrition label URL available for this item.")
        return

    with st.spinner("Fetching nutrition label…"):
        try:
            n = scrape_nutrition(url)
        except Exception as exc:
            st.error(f"Could not fetch label: {exc}")
            return

    # Render label
    st.subheader(chosen["name"])
    st.caption(f"{chosen.get('meal', '')} — {chosen.get('station', '')}")

    c1, c2 = st.columns(2)
    with c1:
        st.metric("Calories",        f"{n.get('calories') or '–'} kcal")
        st.metric("Protein",         f"{n.get('protein_g') or '–'} g")
        st.metric("Total Carbs",     f"{n.get('carbs_g') or '–'} g")
        st.metric("Dietary Fiber",   f"{n.get('fiber_g') or '–'} g")
    with c2:
        st.metric("Serving Size",    n.get("serving_size") or "–")
        st.metric("Total Fat",       f"{n.get('total_fat_g') or '–'} g")
        st.metric("Sodium",          f"{n.get('sodium_mg') or '–'} mg")

    if n.get("allergens"):
        st.error(f"**Allergens:** {n['allergens']}")
    if n.get("ingredients"):
        with st.expander("Ingredients"):
            st.write(n["ingredients"])


# ---------------------------------------------------------------------------
# ── PAGE: Profile ───────────────────────────────────────────────────────────
# ---------------------------------------------------------------------------

def page_profile() -> None:
    st.header("👤 Profile")
    st.caption("Set your body stats and nutrition goals.")

    # Pre-fill from existing profile if available
    existing: UserProfile | None = None
    if profile_exists():
        try:
            existing = load_profile()
        except Exception:
            pass

    e = existing  # shorthand

    with st.form("profile_form"):
        st.subheader("Personal Info")
        fc1, fc2 = st.columns(2)
        name = fc1.text_input("Name", value=e.name if e else "")
        age  = fc2.number_input("Age", min_value=10, max_value=120,
                                value=e.age if e else 20)

        fc3, fc4 = st.columns(2)
        sex = fc3.selectbox("Sex", ["male", "female"],
                            index=0 if (not e or e.sex == "male") else 1)
        weight_lbs = fc4.number_input("Weight (lbs)", min_value=50.0, max_value=700.0,
                                      value=float(e.weight_lbs) if e else 150.0, step=0.5)

        fc5, fc6 = st.columns(2)
        height_in = fc5.number_input("Height (inches)", min_value=36.0, max_value=108.0,
                                     value=float(e.height_in) if e else 68.0, step=0.5)
        activity_level = fc6.selectbox(
            "Activity Level",
            list(VALID_ACTIVITY_LEVELS),
            index=list(VALID_ACTIVITY_LEVELS).index(e.activity_level) if e else 2,
            help="sedentary→desk job  light→1-3x/week  moderate→3-5x  active→6-7x  very_active→athlete",
        )

        st.subheader("Goals & Diet")
        fg1, fg2, fg3 = st.columns(3)
        goal = fg1.selectbox(
            "Goal",
            list(VALID_GOALS),
            index=list(VALID_GOALS).index(e.goal) if e else 1,
        )
        dietary_preference = fg2.selectbox(
            "Dietary Preference",
            list(VALID_DIET_PREFS),
            index=list(VALID_DIET_PREFS).index(e.dietary_preference) if e else 0,
        )
        allergens_raw = fg3.text_input(
            "Allergens (comma-separated)",
            value=", ".join(e.allergens) if e else "",
            placeholder="dairy, gluten, nuts…",
        )

        st.subheader("Dining Halls")
        preferred_halls = st.multiselect(
            "Preferred Halls (leave empty for all)",
            options=list(DINING_HALLS.keys()),
            default=e.preferred_halls if e else [],
            format_func=lambda k: DINING_HALL_NAMES.get(k, k),
        )

        st.subheader("AI Preferences")
        st.caption(
            "These extra preferences are used by the AI Advisor and AI Pairings. "
            "They are saved separately from your profile."
        )
        fp1, fp2 = st.columns(2)
        meals_per_day = fp1.number_input("Meals per day at dining hall", 1, 3, value=3)
        food_focus_raw = fp2.text_input(
            "Food focus (comma-separated)",
            placeholder="vegetables, lean protein, whole grains…",
        )

        submitted = st.form_submit_button("💾 Save Profile", type="primary")

    if submitted:
        allergens = [a.strip().lower() for a in allergens_raw.split(",") if a.strip()]
        try:
            profile = UserProfile(
                name               = name.strip() or "User",
                age                = int(age),
                sex                = sex,
                weight_lbs         = float(weight_lbs),
                height_in          = float(height_in),
                activity_level     = activity_level,
                goal               = goal,
                allergens          = allergens,
                dietary_preference = dietary_preference,
                preferred_halls    = preferred_halls,
            )
            save_profile(profile)

            # Save AI preferences
            focus_list = [f.strip() for f in food_focus_raw.split(",") if f.strip()]
            from ai_advisor import UserPreferences, save_preferences
            save_preferences(UserPreferences(
                meals_per_day=int(meals_per_day),
                food_focus=focus_list,
            ))

            st.success("✅ Profile saved!")

            targets = profile.daily_targets()
            m1, m2, m3, m4 = st.columns(4)
            m1.metric("Daily Calories", f"{targets.calories:.0f} kcal")
            m2.metric("Protein",        f"{targets.protein_g:.0f} g")
            m3.metric("Carbs",          f"{targets.carbs_g:.0f} g")
            m4.metric("Fat",            f"{targets.fat_g:.0f} g")

        except (ValueError, TypeError) as exc:
            st.error(f"Validation error: {exc}")


# ---------------------------------------------------------------------------
# ── PAGE: AI Advisor ────────────────────────────────────────────────────────
# ---------------------------------------------------------------------------

def page_ai_advisor() -> None:
    st.header("🤖 AI Advisor")
    st.caption(
        "Chat with Claude about nutrition, meal planning, and food choices. "
        "Your profile is automatically included for personalised advice."
    )

    if not os.environ.get("ANTHROPIC_API_KEY"):
        st.warning(
            "**ANTHROPIC_API_KEY not set.**  "
            "Export it in your shell before starting the app:\n"
            "```bash\nexport ANTHROPIC_API_KEY=sk-ant-…\n```"
        )
        return

    profile = _get_profile()

    # Clear chat button
    if st.button("🗑️ Clear Chat"):
        st.session_state.chat_messages = []
        st.rerun()

    # Render existing messages
    for msg in st.session_state.chat_messages:
        with st.chat_message(msg["role"]):
            st.markdown(msg["content"])

    # Chat input
    if prompt := st.chat_input("Ask anything about nutrition or meal planning…"):
        # Show user message
        st.session_state.chat_messages.append({"role": "user", "content": prompt})
        with st.chat_message("user"):
            st.markdown(prompt)

        # Build messages list (text-only history for the API call)
        api_messages = [
            {"role": m["role"], "content": m["content"]}
            for m in st.session_state.chat_messages
        ]

        # Stream Claude response
        with st.chat_message("assistant"):
            try:
                from ai_advisor import stream_ai_chat
                response_text = st.write_stream(
                    stream_ai_chat(api_messages, profile)
                )
                st.session_state.chat_messages.append(
                    {"role": "assistant", "content": response_text}
                )
            except Exception as exc:
                err = f"AI error: {exc}"
                st.error(err)
                st.session_state.chat_messages.append(
                    {"role": "assistant", "content": err}
                )


# ---------------------------------------------------------------------------
# Router
# ---------------------------------------------------------------------------

if page_key == "Meal Plan":
    page_meal_plan()
elif page_key == "Menu":
    page_menu()
elif page_key == "Nutrition":
    page_nutrition()
elif page_key == "Profile":
    page_profile()
elif page_key == "AI Advisor":
    page_ai_advisor()
