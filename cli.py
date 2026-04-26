"""
cli.py – Click + Rich CLI for the UMD Meal Planner.

Commands
--------
  setup           Interactive profile wizard (alias kept for backward compat)
  profile         Show saved profile & targets; --edit re-runs the wizard
  menu            Browse today's menu (--hall, --meal, --date, --vegan, …)
  plan            Full-day optimised meal plan (--hall, --date, --max-items, …)
  nutrition NAME  Look up nutrition facts for a specific menu item
"""

from __future__ import annotations

import sys

import click
from rich import box
from rich.console import Console
from rich.panel import Panel
from rich.rule import Rule
from rich.table import Table

from nutrition import enrich_menu, scrape_nutrition
from optimizer import DayPlan, MealPlan, PlannedItem, optimize_day
from profile import UserProfile, load_profile, profile_exists, prompt_profile
from scraper import DINING_HALL_NAMES, DINING_HALLS, scrape_menu

console = Console()

# Consistent colour per meal period
_PERIOD_STYLE: dict[str, str] = {
    "breakfast": "bright_yellow",
    "brunch":    "bright_magenta",
    "lunch":     "bright_green",
    "dinner":    "cornflower_blue",
}


# ---------------------------------------------------------------------------
# Colour-coding helpers
# ---------------------------------------------------------------------------

def _macro_color(actual: float, target: float) -> str:
    """Green ≤5 %, yellow ≤10 %, red otherwise."""
    if target == 0:
        return "white"
    pct = abs(actual - target) / target
    if pct <= 0.05:
        return "green"
    if pct <= 0.10:
        return "yellow"
    return "red"


def _colored(actual: float, target: float, fmt: str = ".0f", unit: str = "") -> str:
    color = _macro_color(actual, target)
    return f"[{color}]{actual:{fmt}}{unit}[/{color}]"


def _pct_diff(actual: float, target: float) -> str:
    if target == 0:
        return "[dim]n/a[/dim]"
    delta = (actual - target) / target * 100
    color = _macro_color(actual, target)
    sign  = "+" if delta >= 0 else ""
    return f"[{color}]{sign}{delta:.0f}%[/{color}]"


def _require_profile() -> UserProfile:
    try:
        return load_profile()
    except FileNotFoundError as exc:
        console.print(f"[red]{exc}[/red]")
        sys.exit(1)


# ---------------------------------------------------------------------------
# Root group
# ---------------------------------------------------------------------------

@click.group()
def cli() -> None:
    """UMD Meal Planner – eat well at UMD dining halls."""


# ---------------------------------------------------------------------------
# setup  (kept as a convenience alias)
# ---------------------------------------------------------------------------

@cli.command("setup")
@click.option("--force", is_flag=True, help="Overwrite existing profile without asking.")
@click.option("--ai", "use_ai", is_flag=True,
              help="After setup, run an AI interview to capture extra preferences "
                   "(meals/day, food focus). Requires ANTHROPIC_API_KEY.")
def setup(force: bool, use_ai: bool) -> None:
    """Create or overwrite your personal nutrition profile."""
    profile = prompt_profile(force=force)

    if use_ai:
        try:
            from ai_advisor import conduct_interview, save_preferences
            console.print(
                "\n[cyan]Starting AI follow-up interview…[/cyan] "
                "[dim](Ctrl-C to skip)[/dim]"
            )
            prefs = conduct_interview(profile)
            save_preferences(prefs)
            console.print("[green]✓ AI preferences saved.[/green]")
        except KeyboardInterrupt:
            console.print("\n[yellow]AI interview skipped.[/yellow]")
        except RuntimeError as exc:
            console.print(f"[yellow]{exc}[/yellow]")
        except Exception as exc:
            console.print(f"[red]AI interview failed: {exc}[/red]")


# ---------------------------------------------------------------------------
# profile
# ---------------------------------------------------------------------------

@cli.command("profile")
@click.option("--edit", is_flag=True, help="Re-run the setup wizard to edit your profile.")
def show_profile(edit: bool) -> None:
    """Display your saved profile and daily nutrition targets."""
    if edit:
        prompt_profile(force=True)
        return

    profile = _require_profile()
    targets = profile.daily_targets()
    tdee    = profile.tdee()
    adj     = {"lose": -500, "gain": +300, "maintain": 0}[profile.goal]
    sign    = "+" if adj >= 0 else ""

    # ── Profile info ──────────────────────────────────────────────────────
    info = Table(box=box.ROUNDED, show_header=False, padding=(0, 1))
    info.add_column("Field", style="bold cyan", width=20)
    info.add_column("Value")
    info.add_row("Name",            profile.name)
    info.add_row("Age / Sex",       f"{profile.age} / {profile.sex}")
    info.add_row("Weight",          f"{profile.weight_lbs:.1f} lbs")
    info.add_row("Height",          f"{profile.height_in:.1f} in")
    info.add_row("Activity",        profile.activity_level)
    info.add_row("Goal",            f"{profile.goal}  "
                                    f"[dim](TDEE {tdee:.0f} kcal {sign}{adj})[/dim]")
    info.add_row("Dietary pref",    profile.dietary_preference)
    info.add_row("Allergens",       ", ".join(profile.allergens) or "[dim]none[/dim]")
    info.add_row("Preferred halls", ", ".join(profile.preferred_halls) or "[dim]all[/dim]")
    console.print(info)
    console.print()

    # ── Macro targets ─────────────────────────────────────────────────────
    tgt = Table(title="Daily Macro Targets", box=box.ROUNDED, padding=(0, 1))
    tgt.add_column("Nutrient", style="bold cyan")
    tgt.add_column("Target", justify="right")
    tgt.add_column("Note", style="dim")
    tgt.add_row("Calories", f"{targets.calories:.0f} kcal", "")
    tgt.add_row("Protein",  f"{targets.protein_g:.0f} g",
                "1 g/lb body weight" if profile.goal == "lose" else "30 % of calories")
    tgt.add_row("Carbs",    f"{targets.carbs_g:.0f} g",   "")
    tgt.add_row("Fat",      f"{targets.fat_g:.0f} g",     "25 % of calories")
    tgt.add_row("Fiber",    f"{targets.fiber_g:.0f} g",   "guideline")
    tgt.add_row("Sodium",   f"{targets.sodium_mg:.0f} mg","guideline")
    console.print(tgt)


# ---------------------------------------------------------------------------
# menu
# ---------------------------------------------------------------------------

@cli.command("menu")
@click.option("--hall",
              type=click.Choice(list(DINING_HALLS), case_sensitive=False),
              default=None,
              help="Dining hall to show (default: profile preferred, or all).")
@click.option("--meal",  default=None,
              help="Meal period filter: Breakfast, Lunch, Dinner, …")
@click.option("--date",  default=None,
              help="Date as YYYY-MM-DD (default: today).")
@click.option("--vegan", is_flag=True, help="Show only vegan items.")
@click.option("--vegetarian", is_flag=True, help="Show only vegetarian items.")
@click.option("--no-filter",  is_flag=True,
              help="Ignore profile allergen/dietary filters.")
def show_menu(
    hall: str | None,
    meal: str | None,
    date: str | None,
    vegan: bool,
    vegetarian: bool,
    no_filter: bool,
) -> None:
    """Browse today's dining hall menu."""
    # Determine which halls to display
    if hall:
        halls = [hall]
    else:
        try:
            p     = load_profile()
            halls = p.preferred_halls or list(DINING_HALLS)
        except FileNotFoundError:
            halls = list(DINING_HALLS)

    # Load profile for allergen filtering
    profile: UserProfile | None = None
    if not no_filter:
        try:
            profile = load_profile()
        except FileNotFoundError:
            pass

    for hall_key in halls:
        hall_name = DINING_HALL_NAMES.get(hall_key, hall_key)
        with console.status(f"[cyan]Fetching {hall_name}…[/cyan]"):
            try:
                items = scrape_menu(hall_key, date)
            except Exception as exc:
                console.print(f"[red]Error fetching {hall_name}: {exc}[/red]")
                continue

        # Apply filters
        if meal:
            items = [i for i in items if i["meal"].lower() == meal.lower()]
        if vegan:
            items = [i for i in items if "vegan" in i.get("tags", [])]
        elif vegetarian:
            items = [i for i in items
                     if "vegetarian" in i.get("tags", [])
                     or "vegan"      in i.get("tags", [])]
        if profile:
            items = [i for i in items if not profile.excludes_item(i)]

        if not items:
            console.print(
                f"[yellow]{hall_name}: no items match the given filters.[/yellow]"
            )
            continue

        # Group by meal period and render one table per period
        periods: dict[str, list[dict]] = {}
        for item in items:
            periods.setdefault(item.get("meal", "Other"), []).append(item)

        for period_name, period_items in periods.items():
            p_style = _PERIOD_STYLE.get(period_name.lower(), "white")
            tbl = Table(
                title=f"[{p_style}]{hall_name} – {period_name}[/{p_style}]",
                box=box.SIMPLE_HEAD,
                show_edge=True,
                padding=(0, 1),
            )
            tbl.add_column("Station",  style="dim",  width=22, no_wrap=True)
            tbl.add_column("Item",     width=38)
            tbl.add_column("Tags",     style="dim",  width=30)

            for item in period_items:
                tag_parts: list[str] = []
                for tag in item.get("tags", []):
                    if tag == "vegan":
                        tag_parts.append("[green]vegan[/green]")
                    elif tag == "vegetarian":
                        tag_parts.append("[green3]vegetarian[/green3]")
                    else:
                        tag_parts.append(f"[dim]{tag}[/dim]")

                tbl.add_row(
                    item.get("station", "")[:22],
                    item.get("name",    ""),
                    "  ".join(tag_parts),
                )

            console.print(tbl)
            console.print()


# ---------------------------------------------------------------------------
# plan
# ---------------------------------------------------------------------------

@cli.command("plan")
@click.option("--hall",
              type=click.Choice(list(DINING_HALLS), case_sensitive=False),
              default=None,
              help="Dining hall (default: profile preferred, or all).")
@click.option("--date", default=None, help="Date YYYY-MM-DD (default: today).")
@click.option("--meals", default=3, show_default=True,
              type=click.Choice(["1", "2", "3"]),
              help="How many dining-hall meals you will eat today "
                   "(1=dinner only, 2=lunch+dinner, 3=all).")
@click.option("--max-servings", default=3, show_default=True,
              help="Max serving multiplier for any single item.")
@click.option("--ai-pairings", is_flag=True,
              help="After the plan, ask Claude to suggest food pairings per meal. "
                   "Requires ANTHROPIC_API_KEY.")
def plan_cmd(
    hall: str | None,
    date: str | None,
    meals: str,
    max_servings: int,
    ai_pairings: bool,
) -> None:
    """Generate a full-day optimised meal plan."""
    profile = _require_profile()

    halls = [hall] if hall else (profile.preferred_halls or list(DINING_HALLS))

    # ── Scrape ────────────────────────────────────────────────────────────
    all_items: list[dict] = []
    for hall_key in halls:
        hall_name = DINING_HALL_NAMES.get(hall_key, hall_key)
        with console.status(f"[cyan]Scraping {hall_name}…[/cyan]"):
            try:
                fetched = scrape_menu(hall_key, date)
                for item in fetched:
                    item["hall"] = hall_key
                all_items.extend(fetched)
            except Exception as exc:
                console.print(f"[red]Could not fetch {hall_name}: {exc}[/red]")

    if not all_items:
        console.print("[red]No menu items found. Check your hall/date.[/red]")
        sys.exit(1)

    # ── Enrich with nutrition data (cached) ───────────────────────────────
    cached_count = sum(1 for i in all_items if not i.get("label_url"))
    console.print(
        f"[cyan]Fetching nutrition for [bold]{len(all_items)}[/bold] items "
        f"(cache speeds this up)…[/cyan]"
    )
    with console.status("[cyan]Enriching menu items…[/cyan]"):
        enriched = enrich_menu(all_items)

    with_data = sum(1 for i in enriched if i.get("nutrition"))
    console.print(
        f"[dim]  {with_data}/{len(enriched)} items have nutrition data.[/dim]"
    )

    # ── Plan with Claude AI ───────────────────────────────────────────────
    hall_label = DINING_HALL_NAMES.get(hall, hall) if hall else "All Halls"
    date_label = date or "today"

    from ai_advisor import ai_optimize_day
    try:
        with console.status("[cyan]Claude is planning your meals…[/cyan]"):
            day_plan = ai_optimize_day(
                enriched,
                profile,
                hall=hall_label,
                date=date_label,
                meals_per_day=int(meals),
                max_servings=max_servings,
            )
    except RuntimeError as exc:
        console.print(f"[yellow]AI unavailable ({exc}), falling back to built-in optimizer.[/yellow]")
        day_plan = optimize_day(
            enriched, profile,
            hall=hall_label, date=date_label,
            meals_per_day=int(meals), max_servings=max_servings,
        )

    _render_plan(day_plan)

    if ai_pairings:
        try:
            from ai_advisor import get_ai_pairings, load_preferences
            prefs = load_preferences()
            for meal in day_plan.meals:
                meal_items = [
                    i for i in enriched
                    if i.get("meal", "").lower() == meal.period.lower()
                ]
                console.print(
                    f"\n[bold cyan]AI Pairings – {meal.period}[/bold cyan]"
                )
                with console.status("[cyan]Asking Claude…[/cyan]"):
                    text = get_ai_pairings(meal_items, profile, prefs, meal.period)
                console.print(text)
        except RuntimeError as exc:
            console.print(f"\n[yellow]{exc}[/yellow]")
        except Exception as exc:
            console.print(f"\n[red]AI pairings failed: {exc}[/red]")


def _render_plan(day_plan: DayPlan) -> None:
    """Render the DayPlan as a Rich table plus a summary panel."""
    targets = day_plan.targets

    console.print()
    console.print(Rule(
        f"[bold cyan]UMD Meal Plan — {day_plan.hall}  [{day_plan.date}][/bold cyan]"
    ))
    console.print()

    # ── Main item table ───────────────────────────────────────────────────
    tbl = Table(box=box.ROUNDED, padding=(0, 1), show_edge=True)
    tbl.add_column("Meal",     style="bold", min_width=9,  no_wrap=True)
    tbl.add_column("Station",  style="dim",  min_width=14, no_wrap=True)
    tbl.add_column("Item",                   min_width=22)
    tbl.add_column("Servings",               min_width=8,  justify="center", no_wrap=True)
    tbl.add_column("Cal",                    min_width=5,  justify="right",  no_wrap=True)
    tbl.add_column("Protein",                min_width=7,  justify="right",  no_wrap=True)
    tbl.add_column("Carbs",                  min_width=6,  justify="right",  no_wrap=True)
    tbl.add_column("Fat",                    min_width=5,  justify="right",  no_wrap=True)

    for meal in day_plan.meals:
        p_style   = _PERIOD_STYLE.get(meal.period.lower(), "white")
        meal_label = f"[{p_style}]{meal.period}[/{p_style}]"
        first_row  = True

        for pi in meal.items:
            srv_txt = (
                f"{pi.servings}× {pi.serving_size}"
                if pi.servings > 1
                else f"1× {pi.serving_size}"
            )
            tbl.add_row(
                meal_label if first_row else "",
                pi.station[:18],
                pi.name,
                srv_txt,
                f"{pi.calories:.0f}",
                f"{pi.protein_g:.1f}g",
                f"{pi.carbs_g:.1f}g",
                f"{pi.fat_g:.1f}g",
            )
            first_row = False

        if not meal.items:
            tbl.add_row(meal_label, "", "[dim italic]no items selected[/dim italic]",
                        "", "", "", "", "")

        # Meal subtotal vs. per-meal target (colour-coded)
        t, g = meal.total, meal.target
        tbl.add_row(
            "",
            "",
            "[dim italic]  subtotal[/dim italic]",
            "",
            _colored(t.calories,  g.calories),
            _colored(t.protein_g, g.protein_g, unit="g"),
            _colored(t.carbs_g,   g.carbs_g,   unit="g"),
            _colored(t.fat_g,     g.fat_g,      unit="g"),
        )
        tbl.add_section()

    console.print(tbl)
    console.print()

    # ── Day-total summary panel ───────────────────────────────────────────
    total = day_plan.total

    summary = Table(box=box.SIMPLE, show_header=True, padding=(0, 2))
    summary.add_column("",         width=9)
    summary.add_column("Calories", width=12, justify="right")
    summary.add_column("Protein",  width=9,  justify="right")
    summary.add_column("Carbs",    width=8,  justify="right")
    summary.add_column("Fat",      width=7,  justify="right")
    summary.add_column("Fiber",    width=7,  justify="right")
    summary.add_column("Sodium",   width=10, justify="right")

    summary.add_row(
        "[bold]Actual[/bold]",
        f"{total.calories:.0f} kcal",
        f"{total.protein_g:.0f} g",
        f"{total.carbs_g:.0f} g",
        f"{total.fat_g:.0f} g",
        f"{total.fiber_g:.0f} g",
        f"{total.sodium_mg:.0f} mg",
    )
    summary.add_row(
        "[bold]Target[/bold]",
        f"{targets.calories:.0f} kcal",
        f"{targets.protein_g:.0f} g",
        f"{targets.carbs_g:.0f} g",
        f"{targets.fat_g:.0f} g",
        f"{targets.fiber_g:.0f} g",
        f"{targets.sodium_mg:.0f} mg",
    )
    summary.add_row(
        "[bold]Δ[/bold]",
        _pct_diff(total.calories,  targets.calories),
        _pct_diff(total.protein_g, targets.protein_g),
        _pct_diff(total.carbs_g,   targets.carbs_g),
        _pct_diff(total.fat_g,     targets.fat_g),
        _pct_diff(total.fiber_g,   targets.fiber_g),
        _pct_diff(total.sodium_mg, targets.sodium_mg),
    )

    console.print(Panel(
        summary,
        title="[bold]Day Totals vs. Targets[/bold]",
        subtitle="[dim]green ≤5 %   yellow ≤10 %   red >10 %[/dim]",
        box=box.ROUNDED,
    ))


# ---------------------------------------------------------------------------
# nutrition
# ---------------------------------------------------------------------------

@cli.command("nutrition")
@click.argument("food_name")
@click.option("--hall",
              type=click.Choice(list(DINING_HALLS), case_sensitive=False),
              default="251north", show_default=True,
              help="Hall to search.")
@click.option("--date", default=None, help="Date YYYY-MM-DD (default: today).")
def nutrition_lookup(food_name: str, hall: str, date: str | None) -> None:
    """Look up nutrition facts for a specific menu item.

    \b
    Example:
      python main.py nutrition "French Toast"
      python main.py nutrition chicken --hall yahentamitsi
    """
    hall_name = DINING_HALL_NAMES.get(hall, hall)
    with console.status(f"[cyan]Searching {hall_name} menu…[/cyan]"):
        try:
            items = scrape_menu(hall, date)
        except Exception as exc:
            console.print(f"[red]Could not fetch menu: {exc}[/red]")
            sys.exit(1)

    query   = food_name.lower()
    matches = [i for i in items if query in i.get("name", "").lower()]

    if not matches:
        console.print(
            f"[yellow]No items matching '{food_name}' found "
            f"in {hall_name}.[/yellow]"
        )
        sys.exit(0)

    # Let the user pick when multiple results
    if len(matches) == 1:
        chosen = matches[0]
    else:
        console.print(
            f"\nFound [bold]{len(matches)}[/bold] matches in {hall_name}:\n"
        )
        for idx, m in enumerate(matches[:10], 1):
            console.print(
                f"  [cyan]{idx:2}.[/cyan]  {m['name']}"
                f"  [dim]({m['meal']} – {m['station']})[/dim]"
            )
        console.print()
        raw = click.prompt("Pick a number", default="1")
        try:
            chosen = matches[int(raw) - 1]
        except (ValueError, IndexError):
            console.print("[red]Invalid selection.[/red]")
            sys.exit(1)

    url = chosen.get("label_url", "")
    if not url:
        console.print(f"[yellow]No nutrition label URL for '{chosen['name']}'.[/yellow]")
        sys.exit(0)

    with console.status("[cyan]Fetching nutrition label…[/cyan]"):
        try:
            n = scrape_nutrition(url)
        except Exception as exc:
            console.print(f"[red]Failed to fetch nutrition: {exc}[/red]")
            sys.exit(1)

    _render_nutrition_label(chosen, n)


def _render_nutrition_label(item: dict, n: dict) -> None:
    """Pretty-print a single nutrition label."""
    # ── Macros table (Rich Table is directly renderable inside Panel) ──────
    tbl = Table(box=box.SIMPLE, show_header=False, padding=(0, 1))
    tbl.add_column("Nutrient",    style="bold", width=24)
    tbl.add_column("Per serving", justify="right", width=14)

    def _row(label: str, key: str, unit: str = "") -> None:
        val = n.get(key)
        tbl.add_row(label, f"{val}{unit}" if val is not None else "[dim]–[/dim]")

    tbl.add_row("[bold]Serving size[/bold]", n.get("serving_size") or "[dim]–[/dim]")
    tbl.add_section()
    tbl.add_row("[bold]Calories[/bold]", f"{n.get('calories') or '–'} kcal")
    tbl.add_section()
    _row("Total Fat",          "total_fat_g",  " g")
    _row("  Dietary Fiber",    "fiber_g",      " g")
    _row("Total Carbohydrate", "carbs_g",      " g")
    _row("Protein",            "protein_g",    " g")
    _row("Sodium",             "sodium_mg",    " mg")

    period_style = _PERIOD_STYLE.get(item.get("meal", "").lower(), "dim")
    subtitle = (
        f"[{period_style}]{item.get('meal', '')}[/{period_style}]"
        f"  [dim]– {item.get('station', '')}[/dim]"
    )

    console.print()
    # Rich Panel accepts any renderable (Table, Group, …) as its first arg
    console.print(Panel(
        tbl,
        title=f"[bold]{item['name']}[/bold]",
        subtitle=subtitle,
        box=box.ROUNDED,
    ))

    # ── Allergens ─────────────────────────────────────────────────────────
    if n.get("allergens"):
        console.print(
            f"  [bold]Allergens:[/bold] [red]{n['allergens']}[/red]"
        )

    # ── Ingredients (truncated to keep output tidy) ───────────────────────
    if n.get("ingredients"):
        ing = n["ingredients"]
        preview = ing[:240] + ("…" if len(ing) > 240 else "")
        console.print(f"  [bold]Ingredients:[/bold] [dim]{preview}[/dim]")

    console.print()
