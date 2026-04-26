"""
main.py – Entry point for the UMD Meal Planner.

Usage
-----
  python main.py --help
  python main.py setup
  python main.py profile
  python main.py menu --hall 251north --meal Lunch
  python main.py plan  --hall yahentamitsi
  python main.py nutrition "French Toast"
"""

from cli import cli

if __name__ == "__main__":
    cli()
