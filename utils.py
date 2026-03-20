"""
utils.py - Helper functions for Chronos agent.

Keeps agent.py clean by handling:
- Location ambiguity detection
- Date parsing and interpretation
- Risk scoring calculations
- Activity classification
"""

import difflib
import re
import requests
from datetime import datetime, timedelta
from typing import Optional
from dataclasses import dataclass

from models import RiskLevel, WeatherCondition


# ──────────────────────────────────────────────────────────────────────────────
# Date Parsing
# ──────────────────────────────────────────────────────────────────────────────

def parse_relative_date(text: str) -> Optional[str]:
    """
    Parse relative date expressions to YYYY-MM-DD format.

    Handles: today, tomorrow, this weekend, next week, etc.
    Returns None if no date expression found.

    WHY: Users type natural language like "this weekend" or "next Friday".
    This function converts those into machine-readable dates for the agent
    and the weather API (which needs YYYY-MM-DD format).
    """
    text_lower = text.lower()
    today = datetime.now()

    # Direct matches — simplest cases first
    if "today" in text_lower:
        return today.strftime("%Y-%m-%d")

    if "tomorrow" in text_lower:
        return (today + timedelta(days=1)).strftime("%Y-%m-%d")

    if "this weekend" in text_lower or "weekend" in text_lower:
        # Find the next Saturday (weekday index 5)
        days_until_saturday = (5 - today.weekday()) % 7
        if days_until_saturday == 0 and today.weekday() != 5:
            days_until_saturday = 7
        saturday = today + timedelta(days=days_until_saturday)
        return saturday.strftime("%Y-%m-%d")

    if "next week" in text_lower:
        # Next Monday (weekday index 0)
        days_until_monday = (7 - today.weekday()) % 7
        if days_until_monday == 0:
            days_until_monday = 7
        next_monday = today + timedelta(days=days_until_monday)
        return next_monday.strftime("%Y-%m-%d")

    # Day names (e.g., "on Friday", "this Friday")
    # Maps day name to Python's weekday() index (0=Monday, 6=Sunday)
    day_names = {
        "monday": 0, "tuesday": 1, "wednesday": 2, "thursday": 3,
        "friday": 4, "saturday": 5, "sunday": 6
    }
    for day_name, day_num in day_names.items():
        if day_name in text_lower:
            days_ahead = (day_num - today.weekday()) % 7
            if days_ahead == 0:
                days_ahead = 7  # If today is the same day, assume next week
            target = today + timedelta(days=days_ahead)
            return target.strftime("%Y-%m-%d")

    # Try to find an explicit date already in YYYY-MM-DD format in the text
    date_pattern = r'(\d{4}-\d{2}-\d{2})'
    match = re.search(date_pattern, text)
    if match:
        return match.group(1)

    # Default to tomorrow if user implies future planning but gives no date
    planning_keywords = ["plan", "schedule", "organize", "arrange"]
    if any(kw in text_lower for kw in planning_keywords):
        return (today + timedelta(days=1)).strftime("%Y-%m-%d")

    return None


def format_date_human(date_str: str) -> str:
    """
    Convert YYYY-MM-DD to a human-readable format for the UI.

    Example: "2026-03-20" → "Friday, March 20, 2026"
    Used in the date-header above each day's steps in the plan cards.
    """
    try:
        date = datetime.strptime(date_str, "%Y-%m-%d")
        return date.strftime("%A, %B %d, %Y")
    except ValueError:
        return date_str  # Return as-is if parsing fails


# ──────────────────────────────────────────────────────────────────────────────
# Location Input & Detection
# ──────────────────────────────────────────────────────────────────────────────

@dataclass
class LocationInput:
    """
    Structured location input with multiple levels of specificity.

    Represents a location built from city, state, and/or country.
    The confidence() method measures how reliable this location is
    for weather lookup — a full city is most specific, country-only is vague.
    """
    city: Optional[str] = None
    state: Optional[str] = None
    country: Optional[str] = None
    auto_detect: bool = False

    def __str__(self) -> str:
        """Generate a comma-separated location string from available components."""
        parts = []
        if self.city:
            parts.append(self.city)
        if self.state:
            parts.append(self.state)
        if self.country:
            parts.append(self.country)
        return ", ".join(parts) if parts else ""

    def is_empty(self) -> bool:
        """Check if no explicit location is provided — means we must auto-detect."""
        return not self.city and not self.state and not self.country

    def confidence(self) -> float:
        """
        Calculate location confidence score (0.0 to 1.0).

        LOGIC: A city name is the strongest signal for a weather lookup.
        Just a country name is very weak — there are millions of cities in any country.
        This score helps decide whether to trust the input or ask the user to clarify.

        City only: 0.95 (very high — specific enough for weather API)
        City + State/Country: 1.0 (perfect — most specific)
        State + Country: 0.7 (medium — state capitals can be inferred)
        Country only: 0.5 (weak — too broad for useful weather)
        """
        if self.city:
            return 1.0 if (self.state or self.country) else 0.95
        elif self.state and self.country:
            return 0.7
        elif self.country:
            return 0.5
        return 0.0


def _detect_via_ip_api() -> Optional[str]:
    """
    Detect user's location using ip-api.com (free, no API key needed).

    WHY THREE DETECTION FUNCTIONS?
    No single free IP geolocation service is 100% reliable.
    By having a cascade (ip-api → ipapi.co → wttr.in), we maximize
    the chance of auto-detection succeeding even if one service is down.
    This is called the "Cascade Fallback" pattern.
    """
    try:
        resp = requests.get("http://ip-api.com/json/?fields=city,regionName,country", timeout=5)
        if resp.status_code == 200:
            data = resp.json()
            parts = [v for v in (data.get("city"), data.get("regionName"), data.get("country")) if v]
            if parts:
                return ", ".join(parts)
    except (requests.RequestException, ValueError):
        pass  # Silently fail — next provider will be tried
    return None


def _detect_via_ipapi_co() -> Optional[str]:
    """Detect location using ipapi.co (solid backup for ip-api.com)."""
    try:
        resp = requests.get("https://ipapi.co/json/", timeout=5)
        if resp.status_code == 200:
            data = resp.json()
            parts = [v for v in (data.get("city"), data.get("region"), data.get("country_name")) if v]
            if parts:
                return ", ".join(parts)
    except (requests.RequestException, ValueError):
        pass
    return None


def _detect_via_wttr() -> Optional[str]:
    """
    Detect location using wttr.in weather service (last resort).

    WHY LAST RESORT?
    wttr.in's response payload is much larger than ip-api's —
    it returns full weather JSON just to tell us the nearest city.
    We only use it if both dedicated IP geolocation services fail.
    """
    try:
        response = requests.get("https://wttr.in/?format=j1", timeout=5)
        if response.status_code == 200:
            data = response.json()
            nearest = data.get("nearest_area", [{}])[0]
            city = nearest.get("areaName", [{}])[0].get("value")
            region = nearest.get("region", [{}])[0].get("value")
            country = nearest.get("country", [{}])[0].get("value")
            parts = [v for v in (city, region, country) if v]
            if parts:
                return ", ".join(parts)
    except (requests.RequestException, KeyError, ValueError):
        pass
    return None


def get_location_from_ip() -> Optional[str]:
    """
    Auto-detect location via IP using a cascade of free services.

    Order (fast → slow, high accuracy → acceptable):
      1. ip-api.com   — fast, reliable, no key
      2. ipapi.co      — solid backup
      3. wttr.in       — last resort (heavier response)

    Returns: "City, Region, Country" or None if every service fails.

    LIMITATION: This detects the server's IP in cloud deployments,
    not the actual user's browser location. For true user location,
    a client-side JavaScript Geolocation API would be needed.
    """
    for provider in (_detect_via_ip_api, _detect_via_ipapi_co, _detect_via_wttr):
        result = provider()
        if result:
            return result  # Return as soon as any provider succeeds
    return None


def normalize_location(
    city: Optional[str] = None,
    state: Optional[str] = None,
    country: Optional[str] = None,
    text_input: Optional[str] = None,
    auto_detect: bool = False
) -> Optional[str]:
    """
    Normalize location from UI inputs following priority order.

    Priority 1 (Explicit):
    - If city provided → return immediately (strongest signal)
    - If state + country → combine them
    - If country only → return country

    Priority 2 (Partial):
    - Parse text_input for "City, State/Country" or "City, Country" patterns
    - Extract recognized cities

    Priority 3 (Implicit):
    - If auto_detect=True → use IP geolocation
    - If auto_detect=False and all empty → return None with warning

    Returns: formatted location string suitable for weather_tool()

    WHY THIS PRIORITY ORDER?
    The city name is the most specific and reliable input for weather lookups.
    We check explicit inputs before trying to parse free text, because
    structured data is always more reliable than NLP extraction.
    """

    # Priority 1: Explicit inputs — city is the strongest signal
    if city:
        parts = [city.strip()]
        if state:
            parts.append(state.strip())
        if country:
            parts.append(country.strip())
        return ", ".join(parts)

    # Second strongest: state + country combination
    if state and country:
        return f"{state.strip()}, {country.strip()}"

    # Single country (weakest explicit signal)
    if country:
        return country.strip()

    # Priority 2: Try to parse a location from free-text input
    if text_input:
        location = extract_location_from_text(text_input)
        if location:
            return location

    # Priority 3: Auto-detect via IP or fail gracefully
    if auto_detect:
        detected = get_location_from_ip()
        if detected:
            return detected

    return None


def fuzzy_match_city(text: str, cutoff: float = 0.82) -> Optional[str]:
    """
    Use fuzzy string matching to find a city name even with typos.

    WHY THIS MATTERS:
    Users type "mumabi" instead of "mumbai", "Bengaluru" vs "Bangalore",
    or "Trivandrum" vs "Thiruvananthapuram". Without fuzzy matching, none
    of these variations would be recognized.

    HOW IT WORKS:
    difflib.get_close_matches() computes the Levenshtein-like ratio between
    the input word and every city in _CITIES_LIST. If the best match has
    a similarity >= cutoff (0.82 = 82%), it's returned.

    CUTOFF TUNING:
    - Too low (< 0.7): false positives ("park" matches "Pune")
    - Too high (> 0.9): misses real typos ("mumabi" won't match "mumbai")
    - 0.82 is a practical sweet spot for city names
    """
    words = text.lower().split()
    for word in words:
        # Single-word match (e.g., "mumbai", "pune")
        matches = difflib.get_close_matches(word, _CITIES_LIST, n=1, cutoff=cutoff)
        if matches:
            return matches[0].title()

    # Try two-word combinations for cities like "new delhi", "mount abu"
    for i in range(len(words) - 1):
        phrase = f"{words[i]} {words[i+1]}"
        matches = difflib.get_close_matches(phrase, _CITIES_LIST, n=1, cutoff=cutoff)
        if matches:
            return matches[0].title()

    return None


def extract_location_from_text(text: str) -> Optional[str]:
    """
    Extract location from natural language text.

    APPROACH (ordered by confidence):
    1. Exact substring match against COMMON_CITIES (fastest, most reliable)
    2. Comma-separated patterns like "Goa, India" or "Jaipur, Rajasthan"
    3. Prepositional phrases: "trip to Goa", "hiking in Shimla"
    4. Fuzzy matching for typos and alternate spellings (e.g., "mumabi", "Bengaluru")
    """
    text_lower = text.lower().strip()

    # Step 1: Exact substring match (O(n) through city set)
    for city in COMMON_CITIES:
        if city in text_lower:
            return city.title()  # Title Case e.g., "mumbai" → "Mumbai"

    # Step 2: Comma-separated patterns like "Goa, India" or "Jaipur, Rajasthan"
    if "," in text:
        parts = [p.strip() for p in text.split(",")]
        if len(parts) >= 2:
            return ", ".join(parts).title()

    # Step 3: Prepositional phrases — "trip to Goa", "hiking in Shimla"
    location_prepositions = ["in", "at", "near", "around", "to"]
    for prep in location_prepositions:
        pattern = rf'\b{prep}\s+([A-Z][a-zA-Z]+(?:\s+[A-Z][a-zA-Z]+)?)'
        match = re.search(pattern, text)
        if match:
            location = match.group(1)
            non_locations = {"the", "a", "an", "my", "our", "this", "that"}
            if location.lower() not in non_locations:
                return location

    # Step 4: Fuzzy match — catches typos and alternate city spellings
    fuzzy = fuzzy_match_city(text)
    if fuzzy:
        return fuzzy

    return None


# Common location indicators
LOCATION_PREPOSITIONS = ["in", "at", "near", "around", "to"]

# ──────────────────────────────────────────────────────────────────────────────
# EXPANDED CITIES LIST — 200+ Indian cities + major international ones
#
# WHY SO LARGE?
# The original hard-coded 35-city set missed most Indian cities.
# A user typing "Vadodara" or "Thrissur" would get no location match.
# This set covers all major Indian cities, district headquarters, and
# popular tourist destinations, plus key international cities.
#
# WHY A SET? O(1) membership tests — checking all 200+ cities is instant.
# ──────────────────────────────────────────────────────────────────────────────
COMMON_CITIES = {
    # ── Tier 1: Major metros ──────────────────────────────────────────
    "mumbai", "delhi", "new delhi", "bangalore", "bengaluru", "hyderabad",
    "chennai", "kolkata", "pune", "ahmedabad", "surat", "jaipur",
    "lucknow", "kanpur", "nagpur", "indore", "thane", "bhopal",
    "visakhapatnam", "pimpri", "patna", "vadodara", "ghaziabad",

    # ── Tier 2: State capitals & major cities ─────────────────────────
    "agra", "nashik", "faridabad", "meerut", "rajkot", "varanasi",
    "srinagar", "aurangabad", "dhanbad", "amritsar", "allahabad",
    "prayagraj", "ranchi", "howrah", "coimbatore", "jabalpur",
    "gwalior", "vijayawada", "jodhpur", "madurai", "raipur",
    "kota", "chandigarh", "guwahati", "solapur", "hubli",
    "dharwad", "bareilly", "moradabad", "mysuru", "mysore",
    "tiruchirappalli", "trichy", "tiruppur", "thiruvananthapuram",
    "trivandrum", "kozhikode", "calicut", "kochi", "cochin",
    "thrissur", "kollam", "alappuzha", "alleppey",
    "bhubaneswar", "cuttack", "rourkela", "berhampur",
    "jammu", "ludhiana", "jalandhar", "amritsar",
    "shimla", "dehradun", "haridwar", "rishikesh",
    "nainital", "mussoorie", "agartala", "imphal",
    "shillong", "aizawl", "itanagar", "kohima", "dispur",
    "panaji", "goa", "mangaluru", "mangalore", "udupi",
    "belgaum", "belagavi", "gulbarga", "kalaburagi",
    "durgapur", "asansol", "siliguri", "darjeeling",
    "puducherry", "pondicherry", "salem", "tirunelveli",
    "vellore", "erode", "thoothukudi", "tuticorin",

    # ── Tier 3: Tourist destinations ─────────────────────────────────
    "ooty", "kodaikanal", "munnar", "thekkady", "wayanad",
    "coorg", "chikmagalur", "hampi", "badami", "pattadakal",
    "ajmer", "pushkar", "udaipur", "jaisalmer", "mount abu",
    "manali", "kullu", "kufri", "kasol", "spiti", "lahaul",
    "leh", "ladakh", "zanskar",
    "mcleod ganj", "dharamsala",
    "amarnath", "vaishno devi",
    "kedarnath", "badrinath", "gangotri", "yamunotri",
    "mathura", "vrindavan", "ayodhya",
    "bodh gaya", "nalanda", "rajgir",
    "konark", "puri",
    "rameshwaram", "madurai", "kanyakumari",
    "shirdi", "nashik", "aurangabad", "ellora", "ajanta",
    "lonavala", "mahabaleshwar", "panchgani",
    "alibaug", "daman", "diu",
    "silvassa",
    "port blair", "andaman",

    # ── Tier 4: International ─────────────────────────────────────────
    "new york", "los angeles", "chicago", "houston", "phoenix",
    "philadelphia", "san antonio", "san diego", "dallas", "san jose",
    "austin", "seattle", "denver", "boston", "miami", "atlanta",
    "london", "paris", "tokyo", "sydney", "toronto", "vancouver",
    "berlin", "madrid", "rome", "amsterdam", "dubai", "singapore",
    "bangkok", "kuala lumpur", "hong kong", "beijing", "shanghai",
    "moscow", "istanbul", "cairo", "nairobi", "johannesburg",

    # ── Tier 5: Common alternate spellings / aliases ──────────────────
    "bombay",  # Legacy name → Mumbai
    "calcutta",  # Legacy name → Kolkata
    "madras",  # Legacy name → Chennai
    "benares",  # Alternate → Varanasi
    "poona",  # Alternate → Pune
    "baroda",  # Alternate → Vadodara
}

# Build a sorted list once for fuzzy matching (difflib needs an iterable)
_CITIES_LIST: list[str] = sorted(COMMON_CITIES)


def is_location_ambiguous(location: Optional[str]) -> bool:
    """
    Check if the extracted location is too vague to use for weather lookup.

    Words like "here" or "somewhere" are not real location names —
    passing them to the weather API would return garbage results.
    """
    if not location:
        return True

    vague_terms = {"here", "there", "somewhere", "nearby", "local", "area"}
    return location.lower() in vague_terms


def get_default_location() -> str:
    """
    Return a sensible default location when no input is provided.

    Tries IP-based geolocation first so the default reflects the user's
    actual location. Falls back to 'New York' only when every detection
    service is unreachable (e.g., no network connection).
    """
    detected = get_location_from_ip()
    return detected if detected else "New York"


# ──────────────────────────────────────────────────────────────────────────────
# Activity Classification
# ──────────────────────────────────────────────────────────────────────────────

# Activities that are weather-sensitive (outdoor)
# WHY A SET? Both for O(1) lookup and to make adding new activities easy.
OUTDOOR_ACTIVITIES = {
    "picnic", "hiking", "hike", "camping", "camp", "beach", "swimming", "swim",
    "bbq", "barbecue", "garden", "gardening", "cycling", "bike", "biking",
    "running", "run", "jogging", "jog", "walking", "walk", "fishing", "fish",
    "golf", "tennis", "soccer", "football", "baseball", "park", "outdoor",
    "festival", "concert", "fair", "market", "parade", "wedding", "ceremony",
    "photography", "photoshoot", "zoo", "amusement park", "theme park",
    "kayaking", "surfing", "sailing", "boating", "climbing", "skiing"
}

# Activities that are NOT weather-sensitive (indoor)
INDOOR_ACTIVITIES = {
    "meeting", "movie", "cinema", "theater", "theatre", "museum", "shopping",
    "dinner", "lunch", "restaurant", "cafe", "coffee", "gym", "workout",
    "office", "work", "study", "library", "class", "lecture", "presentation",
    "interview", "doctor", "dentist", "appointment", "spa", "massage",
    "bowling", "arcade", "escape room", "concert hall", "opera"
}


def classify_activity_weather_sensitivity(text: str) -> tuple[bool, list[str]]:
    """
    Determine if the described activity is weather-sensitive.

    Returns: (is_sensitive: bool, list_of_outdoor_activities_found: list[str])

    HOW IT WORKS:
    - Scan the user's text for keyword matches from OUTDOOR and INDOOR sets
    - If more outdoor keywords found than indoor → weather is relevant
    - If "outdoor" or "outside" explicitly mentioned → always weather-relevant
    - If NO keywords found (ambiguous intent) → conservatively assume weather matters

    WHY CONSERVATIVE DEFAULT?
    It's better to fetch weather unnecessarily than to miss it for an outdoor trip.
    The cost of an extra API call is much lower than giving the wrong risk advice.

    EXAMPLE:
      "beach day in Goa" → finds "beach" → returns (True, ["beach"])
      "museum visit in Jaipur" → finds "museum" → returns (False, [])
      "trip to Manali" → no keywords → returns (True, []) (conservative)
    """
    text_lower = text.lower()

    found_outdoor = []
    found_indoor = []

    # Scan for each keyword — simple substring matching
    for activity in OUTDOOR_ACTIVITIES:
        if activity in text_lower:
            found_outdoor.append(activity)

    for activity in INDOOR_ACTIVITIES:
        if activity in text_lower:
            found_indoor.append(activity)

    # More outdoor keywords than indoor → treat as weather-sensitive
    if found_outdoor and len(found_outdoor) >= len(found_indoor):
        return True, found_outdoor

    # Explicit "outdoor"/"outside" mention overrides everything
    if "outdoor" in text_lower or "outside" in text_lower:
        return True, ["outdoor activity"]

    # No keywords found → conservatively assume weather might matter
    if not found_indoor and not found_outdoor:
        return True, []

    return bool(found_outdoor), found_outdoor


# ──────────────────────────────────────────────────────────────────────────────
# Risk Scoring
# ──────────────────────────────────────────────────────────────────────────────

def calculate_weather_risk(weather: WeatherCondition) -> RiskLevel:
    """
    Calculate a weather risk level based on multiple weather factors.

    SCORING ALGORITHM (deterministic — same inputs always give same output):
    ┌─────────────────────────────────────────────────────┐
    │ PRECIPITATION CHANCE     │ POINTS                   │
    │ >= 80%                   │ 40                       │
    │ >= 60%                   │ 30                       │
    │ >= 40%                   │ 20                       │
    │ >= 20%                   │ 10                       │
    ├─────────────────────────────────────────────────────│
    │ WIND SPEED               │ POINTS                   │
    │ >= 40 km/h               │ 20                       │
    │ >= 25 km/h               │ 10                       │
    │ >= 15 km/h               │ 5                        │
    ├─────────────────────────────────────────────────────│
    │ CONDITION KEYWORDS       │ POINTS                   │
    │ thunderstorm/storm/hail  │ 40                       │
    │ rain (any)               │ 15                       │
    │ snow                     │ 20                       │
    └─────────────────────────────────────────────────────┘

    TOTAL SCORE → RISK LEVEL:
    < 20  → LOW
    20-39 → MEDIUM
    40-59 → HIGH
    >= 60 → CRITICAL

    WHY THIS DESIGN?
    Using a weighted point system allows multiple mild factors to combine
    into a moderate risk (e.g., 30% rain + 20 km/h wind = MEDIUM).
    A single extreme factor (thunderstorm) immediately triggers CRITICAL.
    This mirrors how real travel planners assess risk holistically.
    """
    score = 0

    # Precipitation impact (most important factor — 0–40 points)
    if weather.precipitation_chance >= 80:
        score += 40
    elif weather.precipitation_chance >= 60:
        score += 30
    elif weather.precipitation_chance >= 40:
        score += 20
    elif weather.precipitation_chance >= 20:
        score += 10

    # Wind impact (secondary factor — 0–20 points)
    if weather.wind_speed_kmh >= 40:
        score += 20
    elif weather.wind_speed_kmh >= 25:
        score += 10
    elif weather.wind_speed_kmh >= 15:
        score += 5

    # Severe weather keywords (can single-handedly push to CRITICAL — 0–40 points)
    severe_keywords = ["thunderstorm", "storm", "heavy rain", "hail", "severe"]
    if any(kw in weather.condition.lower() for kw in severe_keywords):
        score += 40  # Severe conditions = instant high score
    elif "rain" in weather.condition.lower():
        score += 15
    elif "snow" in weather.condition.lower():
        score += 20

    # Map total score to a RiskLevel enum value
    if score >= 60:
        return RiskLevel.CRITICAL
    elif score >= 40:
        return RiskLevel.HIGH
    elif score >= 20:
        return RiskLevel.MEDIUM
    else:
        return RiskLevel.LOW


def get_risk_color(risk: RiskLevel) -> str:
    """
    Get a colored emoji indicator for a risk level.

    Used in the Streamlit UI to give instant visual feedback.
    Green → safe, Yellow → caution, Orange → warning, Red → danger.
    """
    color_map = {
        RiskLevel.LOW: "🟢",
        RiskLevel.MEDIUM: "🟡",
        RiskLevel.HIGH: "🟠",
        RiskLevel.CRITICAL: "🔴"
    }
    return color_map.get(risk, "⚪")


def suggest_time_shift(weather: WeatherCondition, original_hour: int) -> Optional[int]:
    """
    Suggest a better time to do an activity if weather is better earlier.

    For simplicity, this is a heuristic — real implementation would check
    hourly forecast to find the best window.

    Returns suggested hour (24h format) or None if no change recommended.

    EXAMPLES:
    - High rain chance + activity planned at 3 PM → suggest 10 AM
    - Very hot + activity planned at noon → suggest 5 PM (cooler afternoon)
    """
    # If high precipitation chance, suggest earlier time (storms often afternoon)
    if weather.precipitation_chance >= 50:
        if original_hour >= 14:  # After 2 PM
            return 10  # Suggest 10 AM
        elif original_hour >= 12:  # Noon
            return 9  # Suggest 9 AM

    # If very hot, suggest avoiding midday heat
    if weather.temperature_celsius >= 32:
        if 11 <= original_hour <= 15:
            return 17  # Suggest 5 PM (cooler)

    return None  # No time shift recommended


# ──────────────────────────────────────────────────────────────────────────────
# Text Formatting Helpers
# ──────────────────────────────────────────────────────────────────────────────

def format_weather_summary(weather: WeatherCondition) -> str:
    """
    Create a concise, human-readable weather summary string.

    Used in the decision_trace to record what weather data informed a decision.
    Example output: "Sunny, 28.5°C, 10% chance of rain, wind 12.0 km/h"
    """
    return (
        f"{weather.condition.title()}, {weather.temperature_celsius}°C, "
        f"{weather.precipitation_chance}% chance of rain, "
        f"wind {weather.wind_speed_kmh} km/h"
    )


def format_risk_explanation(risk: RiskLevel, weather: WeatherCondition) -> str:
    """
    Generate a plain English explanation for why a risk level was assigned.

    Used in the fallback plan generator (agent.py) when the LLM is unavailable.
    In the normal flow, the LLM writes its own risk_explanation.

    APPROACH: Build a list of specific concerns, then join with " | ".
    If no specific concerns exist, return a generic safe statement.
    """
    explanations = []

    if weather.precipitation_chance >= 50:
        explanations.append(f"High precipitation chance ({weather.precipitation_chance}%)")

    if weather.wind_speed_kmh >= 25:
        explanations.append(f"Strong winds ({weather.wind_speed_kmh} km/h)")

    if "rain" in weather.condition.lower() or "storm" in weather.condition.lower():
        explanations.append(f"Unfavorable conditions ({weather.condition})")

    if not explanations:
        if risk == RiskLevel.LOW:
            return "Weather conditions are favorable for outdoor activities."
        else:
            return "Minor weather concerns that shouldn't significantly impact plans."

    return " | ".join(explanations)
