"""
tools.py - External world interface for Chronos agent.

IMPROVEMENTS OVER ORIGINAL:
1. SQLite-based persistent cache (survives server restarts)
2. Open-Meteo API as primary source (free, no key, 16-DAY forecast)
3. wttr.in as secondary source (3-day fallback)
4. Simulation as final fallback (always works)
"""

import json
import random
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional

import httpx

from models import WeatherCondition


# ──────────────────────────────────────────────────────────────────────────────
# SQLite Persistent Cache
# ──────────────────────────────────────────────────────────────────────────────

# Store the database next to this file so it persists across restarts.
# In a multi-instance deployment, use a shared path (NFS, Redis, etc.) instead.
CACHE_DB_PATH = Path(__file__).parent / "weather_cache.db"
CACHE_TTL_MINUTES = 30


def _get_db() -> sqlite3.Connection:
    """
    Open (or create) the SQLite cache database and ensure the table exists.

    WHY SQLite OVER THE OLD DICT CACHE?
    The dict cache was wiped every time the server restarted — any user who
    opened the app after a restart would always hit the weather API.
    SQLite writes to disk, so cached entries survive process restarts.
    It also doesn't require any extra installation (sqlite3 is in Python's stdlib).
    """
    conn = sqlite3.connect(str(CACHE_DB_PATH), check_same_thread=False)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS weather_cache (
            location TEXT NOT NULL,
            date     TEXT NOT NULL,
            data     TEXT NOT NULL,   -- JSON-serialized WeatherCondition
            cached_at TEXT NOT NULL,  -- ISO timestamp of when we stored it
            PRIMARY KEY (location, date)
        )
    """)
    conn.commit()
    return conn


def _get_cached_weather(location: str, date: str) -> Optional[WeatherCondition]:
    """
    Retrieve a fresh cache entry from SQLite.

    Keys are always stored in lowercase so "Mumbai" and "mumbai" map to the
    same row. If the entry is older than CACHE_TTL_MINUTES it is deleted and
    None is returned — the caller will re-fetch from the API.
    """
    try:
        conn = _get_db()
        row = conn.execute(
            "SELECT data, cached_at FROM weather_cache WHERE location = ? AND date = ?",
            (location.lower(), date)
        ).fetchone()
        conn.close()

        if not row:
            return None

        data_json, cached_at_str = row
        cached_at = datetime.fromisoformat(cached_at_str)

        # Delete and return None if the entry has expired
        if datetime.now() - cached_at > timedelta(minutes=CACHE_TTL_MINUTES):
            _delete_cached_weather(location, date)
            return None

        return WeatherCondition.model_validate_json(data_json)

    except Exception as e:
        print(f"[Cache Read Error] {type(e).__name__}: {e}")
        return None


def _store_cached_weather(location: str, date: str, weather: WeatherCondition) -> None:
    """
    Persist a WeatherCondition to SQLite using INSERT OR REPLACE.

    model_dump_json() converts the Pydantic object to a JSON string.
    The next read will deserialize it back via model_validate_json().
    """
    try:
        conn = _get_db()
        conn.execute(
            """
            INSERT OR REPLACE INTO weather_cache (location, date, data, cached_at)
            VALUES (?, ?, ?, ?)
            """,
            (location.lower(), date, weather.model_dump_json(), datetime.now().isoformat())
        )
        conn.commit()
        conn.close()
    except Exception as e:
        print(f"[Cache Write Error] {type(e).__name__}: {e}")


def _delete_cached_weather(location: str, date: str) -> None:
    """Remove a specific expired entry from the cache table."""
    try:
        conn = _get_db()
        conn.execute(
            "DELETE FROM weather_cache WHERE location = ? AND date = ?",
            (location.lower(), date)
        )
        conn.commit()
        conn.close()
    except Exception:
        pass


def clear_weather_cache() -> None:
    """
    Delete ALL rows from the cache table.
    Used in tests to start with a clean slate.
    """
    try:
        conn = _get_db()
        conn.execute("DELETE FROM weather_cache")
        conn.commit()
        conn.close()
    except Exception:
        pass


# ──────────────────────────────────────────────────────────────────────────────
# Simulation Fallback (unchanged)
# ──────────────────────────────────────────────────────────────────────────────

def generate_simulated_weather(location: str, date: str) -> WeatherCondition:
    """
    Generate realistic simulated weather for demos and far-future dates.

    Uses hash(location + date) as a seed so the same inputs always produce
    the same simulated weather, making demos reproducible.
    """
    seed_value = hash(f"{location.lower()}_{date}") % 10000
    random.seed(seed_value)

    conditions = ["sunny", "partly cloudy", "cloudy", "light rain", "rainy", "thunderstorms"]
    weights = [0.25, 0.25, 0.2, 0.15, 0.1, 0.05]

    condition = random.choices(conditions, weights=weights)[0]

    base_temp = random.uniform(15, 28)
    if "rain" in condition or condition == "thunderstorms":
        base_temp -= random.uniform(3, 8)

    precip_map = {
        "sunny": random.randint(0, 10),
        "partly cloudy": random.randint(5, 25),
        "cloudy": random.randint(15, 40),
        "light rain": random.randint(50, 70),
        "rainy": random.randint(70, 90),
        "thunderstorms": random.randint(80, 100)
    }

    return WeatherCondition(
        temperature_celsius=round(base_temp, 1),
        condition=condition,
        precipitation_chance=precip_map[condition],
        wind_speed_kmh=round(random.uniform(5, 25), 1),
        humidity_percent=random.randint(40, 85),
        forecast_date=date,
        location=location,
        is_simulated=True
    )


# ──────────────────────────────────────────────────────────────────────────────
# Open-Meteo — PRIMARY source (FREE, no key, 16-day forecast)
# ──────────────────────────────────────────────────────────────────────────────

async def _geocode_location(location: str) -> Optional[tuple[float, float]]:
    """
    Convert a city name to (latitude, longitude) using Open-Meteo's geocoding API.

    WHY NEEDED?
    Open-Meteo's forecast endpoint requires lat/lon, not a city name.
    This geocoding step is what unlocks the 16-day forecast window —
    wttr.in accepts city names directly but is limited to 3 days.

    IMPORTANT: The geocoding API is also free and requires no key.
    It is rate-limited to ~600 calls/minute, which is more than sufficient.
    Results could be cached long-term (city → lat/lon never changes).
    """
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.get(
                "https://geocoding-api.open-meteo.com/v1/search",
                params={"name": location, "count": 1, "language": "en", "format": "json"}
            )
            resp.raise_for_status()
            results = resp.json().get("results", [])
            if results:
                r = results[0]
                return r["latitude"], r["longitude"]
    except Exception as e:
        print(f"[Geocoding Error] {type(e).__name__}: {e}")
    return None


# WMO weather code → human-readable condition string
# Reference: https://open-meteo.com/en/docs#weathervariables
WMO_CODES = {
    0: "sunny", 1: "mainly clear", 2: "partly cloudy", 3: "overcast",
    45: "foggy", 48: "icy fog",
    51: "light drizzle", 53: "drizzle", 55: "heavy drizzle",
    61: "light rain", 63: "rainy", 65: "heavy rain",
    71: "light snow", 73: "snow", 75: "heavy snow",
    77: "snow grains",
    80: "light showers", 81: "showers", 82: "heavy showers",
    85: "light snow showers", 86: "heavy snow showers",
    95: "thunderstorms", 96: "thunderstorm with hail", 99: "severe thunderstorm",
}


async def fetch_weather_open_meteo(location: str, date: str) -> Optional[WeatherCondition]:
    """
    Fetch up to 16-day weather forecast from Open-Meteo (free, no API key).

    PRIORITY: This is called FIRST in get_weather(). It supports dates up to
    16 days ahead, completely solving the 3-day limitation of wttr.in.

    HOW IT WORKS:
    1. Geocode location name → lat/lon (Open-Meteo geocoding API)
    2. Fetch daily forecast for that lat/lon (Open-Meteo forecast API)
    3. Find the row matching the requested date
    4. Return a WeatherCondition with the correct daily data

    VARIABLES FETCHED (daily aggregates — more stable than hourly):
    - temperature_2m_max / min → average for the day
    - precipitation_probability_max → chance of rain that day
    - windspeed_10m_max → peak wind that day
    - weathercode → WMO integer code mapped to a string description
    """
    coords = await _geocode_location(location)
    if not coords:
        return None  # Can't fetch without coordinates

    lat, lon = coords
    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.get(
                "https://api.open-meteo.com/v1/forecast",
                params={
                    "latitude": lat,
                    "longitude": lon,
                    "daily": [
                        "temperature_2m_max",
                        "temperature_2m_min",
                        "precipitation_probability_max",
                        "windspeed_10m_max",
                        "weathercode",
                        "relative_humidity_2m_max",
                    ],
                    "timezone": "auto",  # Use the forecast location's local timezone
                    "forecast_days": 16, # Up to 16 days ahead
                }
            )
            resp.raise_for_status()
            data = resp.json()

        daily = data.get("daily", {})
        dates = daily.get("time", [])

        # Find the index of the requested date in the response
        if date not in dates:
            print(f"[Open-Meteo] Date {date} not in 16-day window — skipping")
            return None

        idx = dates.index(date)

        temp_max = daily["temperature_2m_max"][idx] or 25.0
        temp_min = daily["temperature_2m_min"][idx] or 18.0
        avg_temp = (temp_max + temp_min) / 2

        precip_chance = daily["precipitation_probability_max"][idx] or 0
        wind_speed = daily["windspeed_10m_max"][idx] or 10.0
        humidity = daily["relative_humidity_2m_max"][idx] or 65
        wmo_code = daily["weathercode"][idx] or 0
        condition = WMO_CODES.get(int(wmo_code), "partly cloudy")

        return WeatherCondition(
            temperature_celsius=round(avg_temp, 1),
            condition=condition,
            precipitation_chance=int(precip_chance),
            wind_speed_kmh=round(float(wind_speed), 1),
            humidity_percent=int(humidity),
            forecast_date=date,
            location=location.title(),  # Normalize to Title Case for display
            is_simulated=False
        )

    except Exception as e:
        print(f"[Open-Meteo Error] {type(e).__name__}: {e}")
        return None


# ──────────────────────────────────────────────────────────────────────────────
# wttr.in — SECONDARY source (3-day; kept as fallback for Open-Meteo failures)
# ──────────────────────────────────────────────────────────────────────────────

async def fetch_weather_from_api(location: str, date: str) -> Optional[WeatherCondition]:
    """
    Fetch weather from wttr.in API (free, no key required, 3-day window).

    Now used only as a FALLBACK if Open-Meteo is unreachable.
    For dates beyond 3 days, this will return None and simulation kicks in.
    """
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            url = f"https://wttr.in/{location}?format=j1"
            resp = await client.get(url, headers={"User-Agent": "Chronos-Agent/1.0"})
            resp.raise_for_status()
            data = resp.json()

            weather_list = data.get("weather", [])

            forecast = None
            for w in weather_list:
                if w.get("date") == date:
                    forecast = w
                    break

            if not forecast:
                print(f"[wttr.in] Date {date} not in 3-day window — skipping")
                return None

            temp_max = float(forecast.get("maxtempC", 20))
            temp_min = float(forecast.get("mintempC", 15))
            avg_temp = (temp_max + temp_min) / 2

            hourly = forecast.get("hourly", [])
            midday = hourly[4] if len(hourly) > 4 else hourly[0] if hourly else {}

            condition = (
                midday.get("weatherDesc", [{}])[0].get("value", "")
                if midday else ""
            )
            if not condition and hourly:
                condition = hourly[0].get("weatherDesc", [{}])[0].get("value", "partly cloudy")
            condition = condition.lower() if condition else "partly cloudy"

            precip_chance = int(midday.get("chanceofrain", 0))
            wind_speed = float(midday.get("windspeedKmph", 10))
            humidity = int(midday.get("humidity", 65))

            nearest_area = data.get("nearest_area", [{}])[0]
            resolved_name = nearest_area.get("areaName", [{}])[0].get("value", location)

            return WeatherCondition(
                temperature_celsius=round(avg_temp, 1),
                condition=condition,
                precipitation_chance=precip_chance,
                wind_speed_kmh=round(wind_speed, 1),
                humidity_percent=humidity,
                forecast_date=date,
                location=resolved_name,
                is_simulated=False
            )

    except Exception as e:
        print(f"[wttr.in Error] {type(e).__name__}: {e}")
        return None


# ──────────────────────────────────────────────────────────────────────────────
# Main Entry Point — 4-level priority chain
# ──────────────────────────────────────────────────────────────────────────────

async def get_weather(
    location: str,
    date: str,
    use_simulation: bool = False
) -> WeatherCondition:
    """
    Primary weather access function with persistent caching and full fallback.

    Priority chain:
    1. SQLite cache (persistent across restarts, 30-min TTL)
    2. Simulation mode (skip to simulation if requested)
    3. Open-Meteo API (free, no key, up to 16-DAY forecast)  ← NEW
    4. wttr.in API (free, 3-day forecast)                    ← was primary
    5. Simulation (deterministic, always returns data)

    NEVER raises exceptions — always returns a valid WeatherCondition.
    """
    # Step 1: Persistent cache check
    cached = _get_cached_weather(location, date)
    if cached:
        print(f"[Cache HIT] {location} / {date}")
        return cached

    weather: WeatherCondition

    if use_simulation:
        # Explicit simulation mode (demo/testing)
        weather = generate_simulated_weather(location, date)
    else:
        # Step 3: Try Open-Meteo (16-day, primary)
        weather_result = await fetch_weather_open_meteo(location, date)
        if weather_result:
            weather = weather_result
            print(f"[Open-Meteo] Fetched forecast for {location} / {date}")
        else:
            # Step 4: Fall back to wttr.in (3-day)
            weather_result = await fetch_weather_from_api(location, date)
            if weather_result:
                weather = weather_result
                print(f"[wttr.in] Fetched forecast for {location} / {date}")
            else:
                # Step 5: Final fallback — simulation
                weather = generate_simulated_weather(location, date)
                weather.is_simulated = True
                print(f"[Simulation] Using simulated weather for {location} / {date}")

    # Persist to SQLite cache (survives restarts)
    _store_cached_weather(location, date, weather)
    return weather


# ──────────────────────────────────────────────────────────────────────────────
# PydanticAI Tool Interface (unchanged)
# ──────────────────────────────────────────────────────────────────────────────

async def weather_tool(location: str, date: str, simulation_mode: bool = False) -> dict:
    """PydanticAI-compatible tool for weather lookup."""
    weather = await get_weather(location, date, use_simulation=simulation_mode)
    return weather.model_dump()
