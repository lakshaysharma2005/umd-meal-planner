# UMD Meal Planner — Architecture Diagram

## System Overview

```mermaid
flowchart TB
    subgraph EntryPoints["Entry Points"]
        CLI["main.py\n(CLI)"]
        Web["app.py\n(Streamlit)"]
    end

    subgraph Core["Core Modules"]
        scraper["scraper.py\nMenu scraping"]
        nutrition["nutrition.py\nNutrition models & enrichment"]
        profile["profile.py\nUser profile"]
        optimizer["optimizer.py\nMeal optimization"]
        ai["ai_advisor.py\nAI features (Claude)"]
    end

    subgraph Data["Data & Storage"]
        cache[".nutrition_cache.json\nNutrition label cache"]
        profile_json["~/.umd-meal-planner/profile.json"]
        prefs_json["~/.umd-meal-planner/preferences.json"]
    end

    subgraph External["External"]
        umd["nutrition.umd.edu\n(Menu + labels)"]
        anthropic["Anthropic API\n(Claude)"]
    end

    CLI --> scraper
    CLI --> nutrition
    CLI --> optimizer
    CLI --> profile
    CLI --> ai

    Web --> scraper
    Web --> nutrition
    Web --> optimizer
    Web --> profile
    Web --> ai

    scraper --> umd
    scraper --> nutrition

    nutrition --> umd
    nutrition --> cache
    nutrition --> profile

    profile --> profile_json
    profile --> nutrition

    optimizer --> nutrition
    optimizer --> profile

    ai --> profile
    ai --> prefs_json
    ai --> anthropic
```

## Data Flow Pipeline

```mermaid
flowchart LR
    subgraph Input
        A[nutrition.umd.edu]
    end

    subgraph Pipeline
        B[scraper.py\nFetch menu HTML]
        C[nutrition.py\nScrape labels\nEnrich items]
        D[profile.py\nUser targets\nAllergens]
        E[optimizer.py\nGreedy selection]
    end

    subgraph Output
        F[Meal Plan]
    end

    A --> B
    B --> C
    C --> D
    D --> E
    E --> F
```

## Module Dependencies

```mermaid
flowchart TD
    main["main.py"]
    app["app.py"]
    cli["cli.py"]

    main --> cli
    app --> cli

    cli --> scraper
    cli --> nutrition
    cli --> optimizer
    cli --> profile
    cli --> ai_advisor

    profile --> nutrition
    optimizer --> nutrition
    optimizer --> profile
    ai_advisor --> profile

    scraper --> requests
    scraper --> bs4
    nutrition --> requests
    nutrition --> bs4
    ai_advisor --> anthropic
```

## Component Responsibilities

```mermaid
mindmap
  root((UMD Meal Planner))
    Entry Points
      main.py
        Click CLI
        Rich UI
      app.py
        Streamlit web app
    Data Sources
      scraper.py
        nutrition.umd.edu
        3 dining halls
        Menu + label URLs
      nutrition.py
        Label scraping
        TDEE calculation
        Enrichment + cache
    User Context
      profile.py
        UserProfile model
        Allergens
        Dietary prefs
        Daily targets
    Planning
      optimizer.py
        Greedy algorithm
        Protein-first
        Calorie fill
    AI Optional
      ai_advisor.py
        Claude pairings
        Nutrition Q&A
        Interview
```

## Dining Halls & Scraping Flow

```mermaid
flowchart TB
    subgraph Halls["Dining Halls"]
        H1[251 North]
        H2[South Campus]
        H3[Yahentamitsi]
    end

    scraper["scraper.py"]
    menu["Menu items\nname, meal, station, label_url, tags"]

    H1 --> scraper
    H2 --> scraper
    H3 --> scraper

    scraper --> menu
    menu --> nutrition["nutrition.py\nenrich_menu()"]
    nutrition --> enriched["Enriched items\n+ nutrition facts"]
```

---

*View this file in any Markdown viewer that supports Mermaid (e.g., GitHub, VS Code with Mermaid extension, or [mermaid.live](https://mermaid.live)).*
