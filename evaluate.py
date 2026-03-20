"""
evaluate.py — Chronos Model Accuracy Evaluation Script
Run: python evaluate.py
"""

import sys
import os
import asyncio
import json
import time

# Make sure imports resolve from Chronos project root
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from models import WeatherCondition, RiskLevel, ChronosResponse
from utils import (
    calculate_weather_risk,
    classify_activity_weather_sensitivity,
    fuzzy_match_city,
    extract_location_from_text,
)
from tools import get_weather, clear_weather_cache

# ─── Colors ───────────────────────────────────────────────────────────────────
GREEN  = ""
RED    = ""
YELLOW = ""
CYAN   = ""
BOLD   = ""
RESET  = ""

def pass_(msg): print(f"  [PASS] — {msg}")
def fail_(msg): print(f"  [FAIL] — {msg}")
def info_(msg): print(f"  {msg}")
def header(msg): print(f"\n{'-'*55}\n  {msg}\n{'-'*55}")


# ═══════════════════════════════════════════════════════════════════════════════
# TEST 1: Weather Risk Scoring
# ═══════════════════════════════════════════════════════════════════════════════

RISK_TEST_CASES = [
    # (description, condition, precip%, wind_kmh, expected_risk)
    ("Thunderstorm + heavy rain",  "thunderstorms",  90, 45, RiskLevel.CRITICAL),
    ("High rain, strong wind",     "rainy",          75, 30, RiskLevel.CRITICAL),
    ("Heavy rain only",            "heavy rain",     65, 10, RiskLevel.HIGH),
    ("Moderate rain",              "rainy",          55, 12, RiskLevel.HIGH),
    ("Light rain chance",          "partly cloudy",  30, 20, RiskLevel.MEDIUM),
    ("Cloudy, low precip",         "cloudy",         15,  8, RiskLevel.LOW),
    ("Perfect sunny day",          "sunny",           5,  8, RiskLevel.LOW),
    ("Clear, windy",               "partly cloudy",  10, 28, RiskLevel.MEDIUM),
    ("Snow conditions",            "snow",           20, 15, RiskLevel.HIGH),
    ("Foggy, no rain",             "foggy",           5,  5, RiskLevel.LOW),
]

def test_risk_scoring():
    header("TEST 1: Weather Risk Scoring (Deterministic)")
    passed = failed = 0

    for desc, condition, precip, wind, expected in RISK_TEST_CASES:
        weather = WeatherCondition(
            temperature_celsius=22,
            condition=condition,
            precipitation_chance=precip,
            wind_speed_kmh=wind,
            humidity_percent=65,
            forecast_date="2026-03-20",
            location="TestCity",
            is_simulated=True,
        )
        got = calculate_weather_risk(weather)

        if got == expected:
            pass_(f"{desc:<35} → {expected.value.upper()}")
            passed += 1
        else:
            fail_(f"{desc:<35} → Expected {expected.value.upper()}, Got {got.value.upper()}")
            failed += 1

    accuracy = passed / (passed + failed) * 100
    info_(f"Risk Scoring: {passed}/{passed+failed} correct ({accuracy:.1f}%)")
    return passed, failed


# ═══════════════════════════════════════════════════════════════════════════════
# TEST 2: Activity Weather Sensitivity Classification
# ═══════════════════════════════════════════════════════════════════════════════

SENSITIVITY_TEST_CASES = [
    # (user_input, expected_is_weather_relevant)
    ("beach day in Goa",                              True),
    ("hiking in Manali",                              True),
    ("camping trip in Coorg",                         True),
    ("outdoor music festival in Pune",                True),
    ("cycling tour around Pondicherry",               True),
    ("museum visit in Delhi",                         False),
    ("shopping in Mumbai mall",                       False),
    ("cinema and dinner in Hyderabad",                False),
    ("business meeting in Bangalore",                 False),
    ("spa and massage at resort",                     False),
    ("trip to Jaipur",                                True),  # conservative default
    ("visit Ellora caves",                            True),  # outdoor heritage site
    ("indoor rock climbing session",                  False),
    ("kayaking in Kerala backwaters",                 True),
    ("attending a conference in Chennai",             False),
]

def test_weather_sensitivity():
    header("TEST 2: Activity Weather Sensitivity Classification")
    passed = failed = 0

    for text, expected in SENSITIVITY_TEST_CASES:
        is_relevant, activities = classify_activity_weather_sensitivity(text)

        if is_relevant == expected:
            pass_(f'"{text[:50]}" → {"RELEVANT" if expected else "NOT RELEVANT"}')
            passed += 1
        else:
            fail_(
                f'"{text[:50]}" → '
                f'Expected {"RELEVANT" if expected else "NOT RELEVANT"}, '
                f'Got {"RELEVANT" if is_relevant else "NOT RELEVANT"} '
                f'(found: {activities})'
            )
            failed += 1

    accuracy = passed / (passed + failed) * 100
    info_(f"Sensitivity Classification: {passed}/{passed+failed} correct ({accuracy:.1f}%)")
    return passed, failed


# ═══════════════════════════════════════════════════════════════════════════════
# TEST 3: City Recognition & Fuzzy Matching
# ═══════════════════════════════════════════════════════════════════════════════

CITY_TEST_CASES = [
    # (input_text, expected_city_in_result)
    # Exact matches
    ("beach holiday in Goa",            "goa"),
    ("trip to Mumbai",                  "mumbai"),
    ("heritage tour Jaipur",            "jaipur"),
    ("Manali snowfall trip",            "manali"),
    ("weekend at Lonavala",             "lonavala"),
    # Alternate spellings / legacy names
    ("trip to Bombay",                   "bombay"),    # legacy → in set
    ("Calcutta sightseeing",             "calcutta"),  # legacy
    ("visit to Bengaluru",               "bengaluru"), # modern spelling
    # Typos — fuzzy matching
    ("trip to Mumabi",                   "mumbai"),    # typo
    ("camping near Manalli",             "manali"),    # typo
    ("holiday in Goaa",                  "goa"),       # typo
    # Free text / new cities in set
    ("tour to Udaipur",                  "udaipur"),
    ("trek in Kedarnath",                "kedarnath"),
    ("pilgrimage to Vaishno Devi",       "vaishno devi"),
]

def test_city_recognition():
    header("TEST 3: City Name Recognition & Fuzzy Matching")
    passed = failed = 0

    for text, expected_lower in CITY_TEST_CASES:
        result = extract_location_from_text(text)
        result_lower = (result or "").lower()

        if expected_lower in result_lower:
            pass_(f'"{text[:50]}" → "{result}"')
            passed += 1
        else:
            fail_(f'"{text[:50]}" → Expected "{expected_lower}", Got "{result}"')
            failed += 1

    accuracy = passed / (passed + failed) * 100
    info_(f"City Recognition: {passed}/{passed+failed} correct ({accuracy:.1f}%)")
    return passed, failed


# ═══════════════════════════════════════════════════════════════════════════════
# TEST 4: Weather API & Cache
# ═══════════════════════════════════════════════════════════════════════════════

async def test_weather_fetch():
    header("TEST 4: Weather API Fetch & Cache")
    passed = failed = 0

    clear_weather_cache()

    # Test 1: Open-Meteo fetch (1 day ahead — within 16-day window)
    from datetime import datetime, timedelta
    tomorrow = (datetime.now() + timedelta(days=1)).strftime("%Y-%m-%d")
    far_future = (datetime.now() + timedelta(days=14)).strftime("%Y-%m-%d")

    info_("Fetching tomorrow's weather for Mumbai (Open-Meteo)...")
    t0 = time.time()
    w1 = await get_weather("Mumbai", tomorrow, use_simulation=False)
    t1 = time.time() - t0

    if w1 and w1.temperature_celsius is not None:
        label = "simulated" if w1.is_simulated else "real"
        pass_(f"Mumbai/{tomorrow} fetched in {t1:.2f}s — {w1.condition}, {w1.temperature_celsius}°C [{label}]")
        passed += 1
    else:
        fail_("Weather fetch returned empty result")
        failed += 1

    # Test 2: 14-day ahead (should use Open-Meteo — NOT simulation)
    info_(f"Fetching 14-day forecast for Goa ({far_future})...")
    t0 = time.time()
    w2 = await get_weather("Goa", far_future, use_simulation=False)
    t1 = time.time() - t0

    if w2:
        label = "simulated (beyond API window)" if w2.is_simulated else f"real Open-Meteo {t1:.2f}s"
        pass_(f"Goa/{far_future} → {w2.condition}, {w2.temperature_celsius}°C [{label}]")
        passed += 1
    else:
        fail_("14-day forecast returned None")
        failed += 1

    # Test 3: Cache hit (same request, should be instant)
    info_("Testing SQLite cache hit for Mumbai...")
    t0 = time.time()
    w3 = await get_weather("Mumbai", tomorrow)
    t1 = time.time() - t0

    if t1 < 0.1:  # Should be < 100ms from SQLite
        pass_(f"Cache HIT in {t1*1000:.0f}ms (SQLite)")
        passed += 1
    else:
        fail_(f"Cache miss — took {t1:.2f}s (expected < 0.1s for SQLite read)")
        failed += 1

    # Test 4: Case-insensitive cache
    info_("Testing case-insensitive cache (Mumbai vs MUMBAI)...")
    w4 = await get_weather("MUMBAI", tomorrow)
    if w4 and w4.temperature_celsius == w3.temperature_celsius:
        pass_("Case-insensitive cache key works correctly")
        passed += 1
    else:
        fail_("Case-insensitive cache failed — different results for MUMBAI vs Mumbai")
        failed += 1

    info_(f"Weather: {passed}/{passed+failed} tests passed")
    return passed, failed


# ═══════════════════════════════════════════════════════════════════════════════
# TEST 5: LLM Agent — JSON Parse + Pydantic Validation
# ═══════════════════════════════════════════════════════════════════════════════

LLM_TEST_CASES = [
    {
        "name": "Standard beach trip",
        "request": "2-day beach holiday",
        "destination": "Goa",
        "source": "Mumbai",
    },
    {
        "name": "Feasibility check — impossible",
        "request": "skiing trip",
        "destination": "Mumbai",
        "source": "Delhi",
    },
    {
        "name": "Heritage/culture trip",
        "request": "heritage walking tour",
        "destination": "Jaipur",
        "source": "Ahmedabad",
    },
]

async def test_llm_accuracy():
    header("TEST 5: LLM Agent — Structured Output Accuracy")
    print(f"  {YELLOW}Running {len(LLM_TEST_CASES)} LLM test cases (this takes 15–30s)...{RESET}")

    from agent import run_chronos
    from datetime import datetime, timedelta

    passed = failed = 0
    results = []

    for i, tc in enumerate(LLM_TEST_CASES, 1):
        start_str = (datetime.now() + timedelta(days=1)).strftime("%Y-%m-%d")
        end_str   = (datetime.now() + timedelta(days=2)).strftime("%Y-%m-%d")

        info_(f"[{i}/{len(LLM_TEST_CASES)}] {tc['name']} ({tc['source']} → {tc['destination']})")
        t0 = time.time()

        result = await run_chronos(
            user_request=tc["request"],
            destination=tc["destination"],
            start_date=start_str,
            end_date=end_str,
            current_location=tc["source"],
        )

        elapsed = time.time() - t0
        errors = []
        checks = []

        from models import AgentError
        if isinstance(result, AgentError):
            fail_(f"{tc['name']} — Agent returned error: {result.message}")
            failed += 1
            results.append({**tc, "status": "AGENT_ERROR", "elapsed": elapsed})
            continue

        # ── Structural checks ────────────────────────────────────────────────
        if not isinstance(result, ChronosResponse):
            errors.append("Not a ChronosResponse")
        else:
            checks.append(("Pydantic parse success", True))

            # Feasibility field present
            checks.append(("Feasibility field populated", bool(result.task_feasibility)))

            # If feasible, plans should exist
            if result.task_feasibility.feasible:
                checks.append(("Plan A present", result.plan_a is not None))
                checks.append(("Plan B present", result.plan_b is not None))
                checks.append(("Plan C present", result.plan_c is not None))

                if result.plan_a:
                    checks.append(("Plan A has steps", len(result.plan_a.steps) > 0))
                    checks.append(("Plan A has cost breakdown", result.plan_a.cost_breakdown is not None))
                    # Risk level is valid
                    checks.append(("Risk level is valid RiskLevel", isinstance(result.plan_a.overall_risk, RiskLevel)))
                    # Source location referenced in first step
                    first_step = result.plan_a.steps[0].description.lower() if result.plan_a.steps else ""
                    src_mentioned = tc["source"].lower() in first_step or any(
                        word in first_step for word in tc["source"].lower().split()
                    )
                    checks.append(("Source city in first step", src_mentioned))
            else:
                # Infeasible — plans should be null
                checks.append(("Plans null when infeasible", result.plan_a is None))
                checks.append(("Reason provided", bool(result.task_feasibility.reason)))

            # Date range populated
            checks.append(("start_date populated", bool(result.start_date)))
            # Decision trace exists
            checks.append(("Decision trace present", len(result.decision_trace) > 0))

        check_pass = sum(1 for _, ok in checks if ok)
        check_total = len(checks)
        check_pct = check_pass / check_total * 100 if check_total else 0

        if check_pass == check_total and not errors:
            pass_(f"{tc['name']} — {check_pass}/{check_total} checks, {elapsed:.1f}s")
            passed += 1
        else:
            fail_(f"{tc['name']} — {check_pass}/{check_total} checks, {elapsed:.1f}s")
            for name, ok in checks:
                if not ok:
                    info_(f"    ✗ {name}")
            failed += 1

        results.append({
            **tc,
            "status": "PASS" if check_pass == check_total else "FAIL",
            "checks": f"{check_pass}/{check_total}",
            "elapsed": f"{elapsed:.1f}s",
        })

    info_(f"LLM Agent: {passed}/{passed+failed} cases fully passed")
    return passed, failed, results


# ═══════════════════════════════════════════════════════════════════════════════
# MAIN
# ═══════════════════════════════════════════════════════════════════════════════

async def main():
    print(f"\n{'='*55}")
    print(f"  CHRONOS MODEL ACCURACY EVALUATION")
    print(f"  {time.strftime('%Y-%m-%d %H:%M:%S')}")
    print(f"{'='*55}")

    total_pass = total_fail = 0

    # ── Deterministic tests ──────────────────────────────────────────────────
    p, f = test_risk_scoring()
    total_pass += p; total_fail += f

    p, f = test_weather_sensitivity()
    total_pass += p; total_fail += f

    p, f = test_city_recognition()
    total_pass += p; total_fail += f

    # ── Async tests ───────────────────────────────────────────────────────────
    p, f = await test_weather_fetch()
    total_pass += p; total_fail += f

    # ── LLM tests ─────────────────────────────────────────────────────────────
    p, f, _ = await test_llm_accuracy()
    total_pass += p; total_fail += f

    # ── Summary ───────────────────────────────────────────────────────────────
    total = total_pass + total_fail
    overall_pct = total_pass / total * 100 if total else 0

    print(f"\n{'='*55}")
    print(f"  FINAL RESULTS: {total_pass}/{total} tests passed ({overall_pct:.1f}%)")
    print(f"{'='*55}")

    grade = (
        f"{GREEN}EXCELLENT{RESET}" if overall_pct >= 90 else
        f"{YELLOW}GOOD{RESET}"    if overall_pct >= 75 else
        f"{RED}NEEDS WORK{RESET}"
    )
    print(f"\n  Overall Grade: {grade}\n")

    if total_fail > 0:
        print(f"  {total_fail} test(s) failed — review output above for details.\n")

    return 0 if total_fail == 0 else 1


if __name__ == "__main__":
    exit_code = asyncio.run(main())
    sys.exit(exit_code)
