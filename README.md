# UMD Meal Planner

A command-line tool that scrapes UMD Dining Services menus, analyses their
nutritional content, and generates personalised meal plans based on your
calorie and macro targets.

## Features

- **Menu browser** – view today's (or any day's) menu for any UMD dining hall
- **Nutrition targets** – calculated from your weight, height, age, activity
  level, and goal (lose / maintain / gain) using the Mifflin-St Jeor equation
- **Meal optimizer** – greedy selection of dishes that best hit your per-meal
  macro targets
- **Allergen filtering** – automatically excludes items that contain allergens
  you want to avoid
- **Rich terminal UI** – coloured tables and panels powered by [Rich](https://github.com/Textualize/rich)

## Supported Dining Halls

| Key | Name |
|-----|------|
| `251north` | 251 North |
| `southcampus` | South Campus Dining Hall |
| `yahentamitsi` | Yahentamitsi Dining Hall |

## Installation

```bash
# Clone / download the project
cd umd-meal-planner

# Create and activate a virtual environment (recommended)
python -m venv .venv
source .venv/bin/activate   # Windows: .venv\Scripts\activate

# Install dependencies
pip install -r requirements.txt
```

## Quick Start

```bash
# 1. Create your profile (run once)
python main.py setup

# 2. View today's lunch menu at all halls
python main.py menu --meal lunch

# 3. View breakfast at a specific hall
python main.py menu --hall 251north --meal breakfast

# 4. Generate an optimised lunch plan for today
python main.py plan --meal lunch

# 5. Display your saved profile and daily targets
python main.py profile
```

## Commands

| Command | Description |
|---------|-------------|
| `setup [--force]` | Create or overwrite your profile |
| `profile` | Show saved profile and daily targets |
| `menu [--hall HALL] [--meal MEAL] [--date DATE]` | Browse menus |
| `plan [--meal MEAL] [--date DATE] [--max-items N]` | Generate a meal plan |

## Project Structure

```
umd-meal-planner/
├── main.py          # Entry point
├── cli.py           # Click command definitions and Rich UI
├── scraper.py       # HTTP scraping of UMD Dining pages
├── nutrition.py     # Nutrition models, TDEE, macro targets
├── profile.py       # User profile creation and persistence
├── optimizer.py     # Greedy meal selection algorithm
└── requirements.txt
```

## Notes

- Nutrition data (calories, macros) is only available when the UMD Dining
  website exposes it in the page HTML. Items without data are still shown
  but are deprioritised by the optimizer.
- The scraper targets `https://dining.umd.edu`. If the site structure changes,
  the CSS selectors in `scraper.py` may need updating.
