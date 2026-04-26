"""
profile.py - User profile management.

Persisted at: ~/.umd-meal-planner/profile.json

Macro strategy
--------------
Lose   : TDEE − 500 kcal deficit
         Protein  = 1 g × weight_lbs  (high-protein cut)
         Fat      = 25 % of target calories
         Carbs    = remainder

Gain   : TDEE + 300 kcal surplus
         Split 30 % protein / 45 % carbs / 25 % fat

Maintain: TDEE, same balanced split as gain
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path

from nutrition import DailyTargets, calculate_tdee

# ---------------------------------------------------------------------------
# Paths & constants
# ---------------------------------------------------------------------------

PROFILE_DIR  = Path.home() / ".umd-meal-planner"
PROFILE_PATH = PROFILE_DIR / "profile.json"

VALID_ACTIVITY_LEVELS = ("sedentary", "light", "moderate", "active", "very_active")
VALID_GOALS           = ("lose", "maintain", "gain")
VALID_DIET_PREFS      = ("any", "vegetarian", "vegan")


# ---------------------------------------------------------------------------
# Data model
# ---------------------------------------------------------------------------

@dataclass
class UserProfile:
    name:               str
    age:                int
    sex:                str          # "male" | "female"
    weight_lbs:         float        # stored in lbs so protein target is trivial
    height_in:          float        # stored in inches
    activity_level:     str          # sedentary / light / moderate / active / very_active
    goal:               str          # lose / maintain / gain
    allergens:          list[str]   = field(default_factory=list)
    dietary_preference: str          = "any"   # any / vegetarian / vegan
    preferred_halls:    list[str]   = field(default_factory=list)

    # ------------------------------------------------------------------
    # Unit conversion helpers (not serialised — derived from stored fields)
    # ------------------------------------------------------------------

    @property
    def weight_kg(self) -> float:
        return self.weight_lbs * 0.453592

    @property
    def height_cm(self) -> float:
        return self.height_in * 2.54

    # ------------------------------------------------------------------
    # Macro targets
    # ------------------------------------------------------------------

    def tdee(self) -> float:
        """Mifflin-St Jeor TDEE in kcal."""
        return calculate_tdee(
            weight_kg=self.weight_kg,
            height_cm=self.height_cm,
            age=self.age,
            sex=self.sex,
            activity_level=self.activity_level,
        )

    def daily_targets(self) -> DailyTargets:
        """
        Personalised daily macro targets.

        Fat loss  → 500 kcal deficit, 1 g protein per lb bodyweight,
                    25 % fat, remaining calories as carbs.
        Gain      → 300 kcal surplus, 30/45/25 protein/carb/fat split.
        Maintain  → TDEE, same 30/45/25 split.
        """
        base = self.tdee()

        if self.goal == "lose":
            target_cal = base - 500
            protein_g  = self.weight_lbs                      # 1 g / lb
            fat_g      = (target_cal * 0.25) / 9              # 25 % of cals
            carbs_cal  = target_cal - protein_g * 4 - fat_g * 9
            carbs_g    = max(carbs_cal, 0) / 4

        elif self.goal == "gain":
            target_cal = base + 300
            protein_g  = (target_cal * 0.30) / 4
            fat_g      = (target_cal * 0.25) / 9
            carbs_g    = (target_cal * 0.45) / 4

        else:  # maintain
            target_cal = base
            protein_g  = (target_cal * 0.30) / 4
            fat_g      = (target_cal * 0.25) / 9
            carbs_g    = (target_cal * 0.45) / 4

        return DailyTargets(
            calories  = round(target_cal, 1),
            protein_g = round(protein_g,  1),
            carbs_g   = round(carbs_g,    1),
            fat_g     = round(fat_g,      1),
        )

    # ------------------------------------------------------------------
    # Item filtering
    # ------------------------------------------------------------------

    def excludes_item(self, item: dict) -> bool:
        """
        Return True if *item* should be hidden based on this profile's
        allergen list and dietary preference.

        Tags on each item come from the scraper's ``_normalize_tag`` output,
        e.g. "dairy", "gluten", "vegan", "vegetarian", "soy", …
        """
        tags = {t.lower() for t in item.get("tags", [])}

        # Allergen check
        for allergen in self.allergens:
            if allergen.lower() in tags:
                return True

        # Dietary preference check
        if self.dietary_preference == "vegetarian":
            if "vegetarian" not in tags and "vegan" not in tags:
                return True
        elif self.dietary_preference == "vegan":
            if "vegan" not in tags:
                return True

        return False


# ---------------------------------------------------------------------------
# Persistence
# ---------------------------------------------------------------------------

def _ensure_dir() -> None:
    PROFILE_DIR.mkdir(parents=True, exist_ok=True)


def save_profile(profile: UserProfile, path: Path = PROFILE_PATH) -> None:
    """Write *profile* to disk as JSON, creating the directory if needed."""
    _ensure_dir()
    path.write_text(json.dumps(asdict(profile), indent=2))


def load_profile(path: Path = PROFILE_PATH) -> UserProfile:
    """
    Load and return the saved UserProfile.

    Raises
    ------
    FileNotFoundError  – if no profile exists yet.
    """
    if not path.exists():
        raise FileNotFoundError(
            f"No profile found at {path}.\n"
            "Run 'python main.py setup' to create one."
        )
    data = json.loads(path.read_text())
    # Forward-compatibility: provide defaults for fields added after initial save
    data.setdefault("dietary_preference", "any")
    data.setdefault("preferred_halls", [])
    return UserProfile(**data)


def profile_exists(path: Path = PROFILE_PATH) -> bool:
    return path.exists()


def update_profile(updates: dict, path: Path = PROFILE_PATH) -> UserProfile:
    """
    Merge *updates* into the saved profile and write it back.

    Only the keys present in *updates* are changed; everything else is
    preserved from the existing file.

    Parameters
    ----------
    updates:
        Mapping of field name → new value.  Accepted keys match the
        UserProfile dataclass fields.

    Returns
    -------
    The updated UserProfile.

    Raises
    ------
    FileNotFoundError – if no profile has been saved yet.
    ValueError        – if a supplied value fails validation.
    """
    current_data = asdict(load_profile(path))
    current_data.update(updates)
    _validate(current_data)
    new_profile = UserProfile(**current_data)
    save_profile(new_profile, path)
    return new_profile


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------

def _validate(data: dict) -> None:
    """Raise ValueError if any field contains an invalid value."""
    errors: list[str] = []

    if data.get("sex", "").lower() not in ("male", "female"):
        errors.append("sex must be 'male' or 'female'")
    if data.get("activity_level", "").lower() not in VALID_ACTIVITY_LEVELS:
        errors.append(f"activity_level must be one of {VALID_ACTIVITY_LEVELS}")
    if data.get("goal", "").lower() not in VALID_GOALS:
        errors.append(f"goal must be one of {VALID_GOALS}")
    if data.get("dietary_preference", "any").lower() not in VALID_DIET_PREFS:
        errors.append(f"dietary_preference must be one of {VALID_DIET_PREFS}")
    if not isinstance(data.get("age"), int) or data["age"] <= 0:
        errors.append("age must be a positive integer")
    if not (50 <= data.get("weight_lbs", 0) <= 700):
        errors.append("weight_lbs must be between 50 and 700")
    if not (36 <= data.get("height_in", 0) <= 108):
        errors.append("height_in must be between 36 and 108 (3 ft – 9 ft)")

    if errors:
        raise ValueError("; ".join(errors))


# ---------------------------------------------------------------------------
# Interactive setup wizard
# ---------------------------------------------------------------------------

def prompt_profile(force: bool = False) -> UserProfile:
    """
    Run an interactive terminal wizard to create (or overwrite) a profile.

    Parameters
    ----------
    force:
        If True, overwrite an existing profile without asking.
    """
    if profile_exists() and not force:
        ans = input(
            f"A profile already exists at {PROFILE_PATH}. Overwrite? [y/N]: "
        ).strip().lower()
        if ans != "y":
            print("Keeping existing profile.")
            return load_profile()

    print("\n=== UMD Meal Planner – Profile Setup ===\n")

    name = input("Your name: ").strip() or "User"
    age  = _ask_int("Age (years): ", 10, 120)

    sex = _ask_choice("Sex", ("male", "female"))

    weight_lbs = _ask_float("Weight (lbs): ", 50, 700)
    height_in  = _ask_float("Height (inches): ", 36, 108)

    print(f"\nActivity levels: {', '.join(VALID_ACTIVITY_LEVELS)}")
    activity_level = _ask_choice("Activity level", VALID_ACTIVITY_LEVELS)

    print(f"\nGoals: {', '.join(VALID_GOALS)}")
    goal = _ask_choice("Goal", VALID_GOALS)

    print(f"\nDietary preference: {', '.join(VALID_DIET_PREFS)}")
    dietary_preference = _ask_choice("Dietary preference", VALID_DIET_PREFS, default="any")

    allergens_raw = input(
        "\nAllergens to exclude (comma-separated, e.g. dairy,gluten,nuts — or leave blank): "
    ).strip()
    allergens = [a.strip().lower() for a in allergens_raw.split(",") if a.strip()]

    from scraper import DINING_HALLS
    print(f"\nAvailable dining halls: {', '.join(DINING_HALLS.keys())}")
    halls_raw = input(
        "Preferred halls (comma-separated, or leave blank for all): "
    ).strip()
    preferred_halls = [h.strip().lower() for h in halls_raw.split(",") if h.strip()]

    profile = UserProfile(
        name=name,
        age=age,
        sex=sex,
        weight_lbs=weight_lbs,
        height_in=height_in,
        activity_level=activity_level,
        goal=goal,
        allergens=allergens,
        dietary_preference=dietary_preference,
        preferred_halls=preferred_halls,
    )

    save_profile(profile)
    print(f"\nProfile saved → {PROFILE_PATH}")
    _print_summary(profile)
    return profile


# ---------------------------------------------------------------------------
# Display helpers
# ---------------------------------------------------------------------------

def _print_summary(profile: UserProfile) -> None:
    t    = profile.daily_targets()
    tdee = profile.tdee()
    adj  = {"lose": -500, "gain": +300, "maintain": 0}[profile.goal]
    sign = "+" if adj >= 0 else ""

    print(f"""
  Name              : {profile.name}
  Age / Sex         : {profile.age} / {profile.sex}
  Weight / Height   : {profile.weight_lbs:.1f} lbs / {profile.height_in:.1f} in
  Activity          : {profile.activity_level}
  Goal              : {profile.goal}  (TDEE {tdee:.0f} kcal {sign}{adj})
  Dietary pref      : {profile.dietary_preference}
  Allergen exclusions: {', '.join(profile.allergens) or 'none'}
  Preferred halls   : {', '.join(profile.preferred_halls) or 'all'}

  ── Daily targets ───────────────────────────────
  Calories  {t.calories:.0f} kcal
  Protein   {t.protein_g:.0f} g
  Carbs     {t.carbs_g:.0f} g
  Fat       {t.fat_g:.0f} g
  Fiber     {t.fiber_g:.0f} g  (guideline)
  Sodium    {t.sodium_mg:.0f} mg (guideline)
""")


# ---------------------------------------------------------------------------
# Low-level prompt helpers
# ---------------------------------------------------------------------------

def _ask_choice(
    label: str,
    options: tuple[str, ...],
    default: str = "",
) -> str:
    hint = "/".join(options)
    while True:
        raw = input(f"{label} [{hint}]: ").strip().lower() or default
        if raw in options:
            return raw
        print(f"  Please enter one of: {', '.join(options)}")


def _ask_int(label: str, lo: int, hi: int) -> int:
    while True:
        try:
            val = int(input(label).strip())
            if lo <= val <= hi:
                return val
            print(f"  Enter a whole number between {lo} and {hi}.")
        except ValueError:
            print("  Please enter a whole number.")


def _ask_float(label: str, lo: float, hi: float) -> float:
    while True:
        try:
            val = float(input(label).strip())
            if lo <= val <= hi:
                return val
            print(f"  Enter a number between {lo} and {hi}.")
        except ValueError:
            print("  Please enter a number.")
