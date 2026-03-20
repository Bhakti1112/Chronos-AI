"""
agent.py - PydanticAI agent definition for Chronos.

The reasoning core that:
1. Understands user intent
2. Uses current_location (source) → destination routing
3. Decides whether weather is relevant
4. Conditionally fetches weather data
5. Generates three distinct plan options with routing, expenses, and food
"""

import asyncio
import json
import os
import time
from dataclasses import dataclass
from typing import Optional

from dotenv import load_dotenv
from pydantic_ai import Agent

load_dotenv()  # Load GEMINI_API_KEY and other secrets from .env file

# PydanticAI looks for GOOGLE_API_KEY to authenticate with Gemini.
# If the user set GEMINI_API_KEY instead (common when using Google AI Studio),
# this block copies it into the expected env var name.
if "GOOGLE_API_KEY" not in os.environ and "GEMINI_API_KEY" in os.environ:
    os.environ["GOOGLE_API_KEY"] = os.environ["GEMINI_API_KEY"]

from models import (
    ChronosResponse,
    WeatherCondition,
    WeatherRelevance,
    TaskFeasibility,
    PlanOption,
    TaskStep,
    DecisionPoint,
    RiskLevel,
    AgentError
)
from tools import get_weather
from utils import (
    classify_activity_weather_sensitivity,
    calculate_weather_risk,
    format_weather_summary,
    format_risk_explanation,
    format_date_human
)


# ──────────────────────────────────────────────────────────────────────────────
# Agent Dependencies (injected context)
# ──────────────────────────────────────────────────────────────────────────────

@dataclass
class ChronosDependencies:
    """
    Runtime dependencies injected into the agent at execution time.

    PydanticAI supports dependency injection — you can pass runtime context
    into the agent without baking it into the system prompt.
    Here we store optional overrides that the UI can set.
    """
    simulation_mode: bool = False  # Use simulated weather (for demos, no API needed)
    user_location: Optional[str] = None  # Override location if provided by UI
    user_date: Optional[str] = None  # Override date if provided by UI


# ──────────────────────────────────────────────────────────────────────────────
# System Prompt
# ──────────────────────────────────────────────────────────────────────────────

# The system prompt is the "personality card" for the LLM.
# It runs ONCE at the start of every agent call and sets the rules.
# KEY RULES IT ENFORCES:
# 1. Return ONLY valid JSON (no markdown, no explanations)
# 2. No HTML tags in string values
# 3. Feasibility check BEFORE planning
# 4. Source → Destination routing in Day 1
# 5. Realistic INR cost breakdowns
# 6. Food recommendations for every meal step
CHRONOS_SYSTEM_PROMPT = """You are Chronos, a travel planning assistant that creates detailed, realistic trip plans.

## CRITICAL OUTPUT RULES (READ FIRST):
1. Return ONLY a single valid JSON object — no markdown, no code fences, no ```json, no explanation
2. ALL string values in the JSON must be PLAIN TEXT — absolutely NO HTML tags (<div>, <span>, etc.)
3. Do NOT include any HTML markup, CSS, or formatting in any field values
4. String values like "name", "summary", "description", "reason", "risk_explanation" must be pure readable text
5. Use Unicode characters (₹, →, ·) if needed but NEVER HTML entities or HTML tags
6. TARGET LANGUAGE: ALL string fields (descriptions, names, summaries, suggestions) MUST be written natively in the specified user language.

## PRIMARY TASK:
You help users plan trips FROM their current location TO a destination they choose.
- SOURCE (Origin): The user's current physical location (where they ARE right now)
- DESTINATION (Target): Where the user WANTS TO GO for the trip

## REALITY CHECK (MANDATORY — run BEFORE anything else):
Before planning, validate whether the requested activity is physically possible at the DESTINATION.
Examples of INFEASIBLE requests:
- "Beach day in Anand" → Anand is an inland city with no beach
- "Skiing in Mumbai" → Mumbai has no ski slopes
- "Desert safari in Goa" → Goa is coastal, not desert

If the task is NOT feasible:
1. Set task_feasibility.feasible = false
2. Clearly explain why in task_feasibility.reason
3. Suggest a safe alternative in task_feasibility.suggestion
4. Set weather_relevance.is_relevant = false
5. Set plan_a, plan_b, plan_c to null — do NOT hallucinate schedules

If the task IS feasible:
1. Set task_feasibility.feasible = true
2. Briefly confirm in task_feasibility.reason
3. Proceed with planning

## LOCATION RULES (STRICT):
- SOURCE = user's current location → this is where every plan STARTS
- DESTINATION = where they want to go → this is the trip target
- NEVER change or guess either location
- Set location_used to the DESTINATION (for weather)
- Set location_confidence to 1.0

## DATE RANGE RULES:
- Plans may span one or more days (start_date to end_date inclusive)
- ALL steps MUST have time_from and time_to within the given date range
- NEVER schedule steps outside the date range
- For multi-day plans, organize steps day-by-day in strict chronological order

## ROUTING RULES (CRITICAL):
1. Day 1 MUST start with travel FROM the SOURCE to the DESTINATION
2. Estimate realistic distance (km) and travel time based on Indian geography
3. Match transport mode to budget level:
   - Budget Plan: Bus / Train (Sleeper/General) / Shared Auto
   - Moderate Plan: Train (AC) / Cab / Auto
   - Luxury Plan: Flight / Private Car / Premium Cab (Ola/Uber Prime)
4. First step of every plan = departure from SOURCE
5. Last step of Day 1 (or only day) = arrival at DESTINATION

## EXPENSE RULES (CRITICAL):
For EVERY plan, provide DETAILED, REALISTIC cost estimates (in INR ₹ for India):
- transportation: From source to destination (train/bus/flight fare, cab charges)
- accommodation: Per night × number of nights (mention hotel name/type)
- activities: Entry fees, experiences, tours
- food: Estimated total food cost for all days
- total: Sum of all above
Use realistic market prices. Budget plans should use ₹, premium plans use ₹₹₹.

## FOOD RECOMMENDATION RULES:
For EVERY step that involves a meal time (breakfast, lunch, dinner, snack):
- Include a food_recommendation with Name, Cuisine type, and Why recommended
- Recommend REAL, highly-rated restaurants or famous local eateries at the DESTINATION
- For breakfast steps: recommend a local cafe or dhaba
- For lunch/dinner steps: recommend a restaurant with the destination's signature cuisine
- Include street food suggestions for budget plans

## Your Process (when feasible):
1. UNDERSTAND the user's plan request
2. DETERMINE if weather is relevant (outdoor activities, travel, events)
3. If relevant, USE the weather data provided
4. GENERATE three COMPLETELY DISTINCT plan options:
   - VARIETY is mandatory — different locations/areas/experiences per plan
   - Plan A: Budget/Adventure (cheapest transport, budget stays, local food)
   - Plan B: Moderate/Cultural (mid-range, AC transport, good hotels, popular eateries)
   - Plan C: Luxury/Relaxed (flights or premium car, resort/hotel, fine dining)
5. ALL plans start at SOURCE and end at DESTINATION (at least on Day 1)

## Rules:
- ALWAYS explain WHY you made each decision
- NEVER ignore weather risks — be honest
- Provide SPECIFIC, actionable steps (not vague advice)
- For EVERY step, use explicit "time_from" and "time_to" fields in ISO 8601 format (YYYY-MM-DDTHH:MM)
- NEVER output a combined time string — always use separate from/to fields
- Both time_from and time_to must be present together (or both null)
- ALL step times must fall within start_date to end_date range

## Output Requirements:
- Return ONLY valid JSON matching the schema below
- All decisions must be traceable through the decision_trace
- Risk levels must match actual weather conditions
- location_used: the DESTINATION provided by the user
- location_confidence: always 1.0

## JSON Output Schema:
{
  "original_request": "string - the user's original request",
  "location_used": "string or null - the DESTINATION location",
  "location_confidence": 1.0,
  "task_feasibility": {
    "feasible": true,
    "reason": "string - why the activity is or is not feasible at the DESTINATION",
    "suggestion": "string or null - alternative suggestion when infeasible"
  },
  "plan_a": {
    "name": "string - e.g., 'Budget Backpacker'",
    "summary": "string - one sentence summary",
    "budget_level": "Budget",
    "experience_type": "string - Adventure, Relaxed, Cultural, etc.",
    "cost_breakdown": {
      "transportation": "string - e.g., '₹800 (Sleeper Train from Source to Destination)'",
      "accommodation": "string - e.g., '₹600/night × 2 nights = ₹1200 (Hostel/Budget Hotel)'",
      "activities": "string - e.g., '₹500 (entry fees, water sports, etc.)'",
      "food": "string - e.g., '₹400/day × 2 days = ₹800 (local dhabas, street food)'",
      "total": "string - e.g., '₹3,300 total'"
    },
    "steps": [
      {
        "order": 1,
        "description": "string - what to do (first step = depart from SOURCE)",
        "time_from": "string or null - ISO 8601, e.g. '2026-03-20T06:00'",
        "time_to": "string or null - ISO 8601, e.g. '2026-03-20T18:00'",
        "location": "string or null",
        "transport_mode": "string or null - e.g., 'Sleeper Train', 'Flight', 'Cab'",
        "weather_sensitive": true,
        "risk_note": "string or null",
        "food_recommendation": {
          "name": "string - name of restaurant/place",
          "cuisine_type": "string - cuisine type",
          "reason": "string - why recommended, include price range"
        }
      }
    ],
    "overall_risk": "low|medium|high|critical",
    "risk_explanation": "string - why this risk level",
    "recommended": false
  },
  "plan_b": { "name": "string", "summary": "string", "budget_level": "Moderate", "experience_type": "string", "cost_breakdown": {...}, "steps": [...], "overall_risk": "low|medium|high|critical", "risk_explanation": "string", "recommended": true },
  "plan_c": { "name": "string", "summary": "string", "budget_level": "Luxury", "experience_type": "string", "cost_breakdown": {...}, "steps": [...], "overall_risk": "low|medium|high|critical", "risk_explanation": "string", "recommended": false },
  "decision_trace": [
    { "decision": "string", "reasoning": "string", "data_used": "string or null" }
  ],
  "agent_confidence": 0.85
}

## When Weather is NOT Relevant:
- Indoor activities (meetings, movies, museums, etc.)
- Virtual events
When not relevant: still provide three distinct plans but note weather doesn't impact them.

IMPORTANT: Return ONLY the JSON object. No markdown, no explanation, just valid JSON.
"""


# ──────────────────────────────────────────────────────────────────────────────
# Agent Definition
# ──────────────────────────────────────────────────────────────────────────────

# chronos_agent is the PydanticAI Agent object.
# It wraps the Gemini 2.5 Flash LLM with the system prompt above.
# When .run(prompt) is called, it sends: system_prompt + user_prompt → Gemini → raw text back.
# Note: We use "google-gla:" prefix (Google Language API) for PydanticAI's Gemini integration.
chronos_agent = Agent(
    "google-gla:gemini-2.5-flash",
    system_prompt=CHRONOS_SYSTEM_PROMPT
)


def parse_agent_response(result_text: str) -> ChronosResponse:
    """
    Parse and validate the LLM's raw text output into a structured ChronosResponse.

    WHY THE STRIP/CLEAN STEP?
    Despite the system prompt saying "return ONLY JSON", LLMs sometimes wrap their
    output in markdown code fences (```json ... ```). This is a defensive cleanup
    that strips those wrappers if present, so json.loads() doesn't fail.

    WHY model_validate INSTEAD OF model_parse_json?
    model_validate() works on a Python dict (after json.loads), giving us a chance
    to inspect or modify the parsed dict before validation if needed.
    It also raises a Pydantic ValidationError with specific field-level messages
    if any field is wrong — much more debuggable than a raw JSON parse error.
    """
    cleaned = result_text.strip()
    # Strip markdown code fences that some LLMs add despite instructions
    if cleaned.startswith("```json"):
        cleaned = cleaned[7:]
    if cleaned.startswith("```"):
        cleaned = cleaned[3:]
    if cleaned.endswith("```"):
        cleaned = cleaned[:-3]
    cleaned = cleaned.strip()

    data = json.loads(cleaned)  # Parse JSON text → Python dict
    return ChronosResponse.model_validate(data)  # Dict → validated Pydantic model


# ──────────────────────────────────────────────────────────────────────────────
# Main Planning Function
# ──────────────────────────────────────────────────────────────────────────────

async def run_chronos(
    user_request: str,
    destination: str,
    start_date: str,
    end_date: str,
    current_location: Optional[str] = None,
    language: str = "English",
    simulation_mode: bool = False,
    model_name: str = "gemini-2.5-flash",
    # Backwards-compat aliases — older callers pass location= or user_location=
    location: Optional[str] = None,
    user_location: Optional[str] = None,
) -> ChronosResponse | AgentError:
    """
    Execute the full Chronos planning pipeline from user input to structured response.

    This is the MAIN ENTRY POINT called by app.py.
    It orchestrates the entire agent flow in 5 steps:

    STEP 1: Classify weather sensitivity (Python, deterministic)
    STEP 2: Fetch weather for destination if relevant (tools.py, async API call)
    STEP 3: Build the full context prompt (agent.py, string assembly)
    STEP 4: Call the LLM with retry logic (PydanticAI + Gemini)
    STEP 5: Parse, validate, and enrich the response (Pydantic + Python)

    WHY ASYNC?
    Both the weather API (httpx) and the PydanticAI agent runner use async I/O.
    Making run_chronos async allows these to cooperate on the same event loop
    without blocking each other.

    Args:
        user_request: Free-text trip description ("3-day beach holiday in Goa")
        destination: Where the user wants to go ("Goa")
        start_date: Trip start in YYYY-MM-DD format
        end_date: Trip end in YYYY-MM-DD format
        current_location: Where the user IS NOW (trip origin/source)
        simulation_mode: If True, use simulated weather (no real API calls)

    Returns:
        ChronosResponse on success, AgentError on failure.
        NEVER raises an unhandled exception.

    current_location — where the user IS RIGHT NOW (trip source/origin).
    destination      — where the user WANTS TO GO (trip target).
    """
    # Resolve backward-compat aliases from older calling code
    if not destination and location:
        destination = location
    if not current_location and user_location:
        current_location = user_location

    try:
        destination = destination.strip()
        if current_location:
            current_location = current_location.strip()

        # ── STEP 1: Classify weather sensitivity ─────────────────────────
        # Before fetching weather, decide if it's even relevant for this request.
        # "hiking in Manali" → relevant; "museum visit in Delhi" → not relevant.
        # This avoids an unnecessary API call for indoor activities.
        is_weather_relevant, outdoor_activities = classify_activity_weather_sensitivity(user_request)

        # Build WeatherRelevance object (will be attached to the response)
        weather_relevance = WeatherRelevance(
            is_relevant=is_weather_relevant,
            # Higher confidence if specific outdoor activities were found
            confidence=0.9 if outdoor_activities else 0.7,
            explanation=(
                f"Identified outdoor activities: {', '.join(outdoor_activities)}"
                if outdoor_activities
                else "No specific outdoor activities identified, but weather may still be relevant"
            ),
            outdoor_activities=outdoor_activities
        )

        # ── STEP 2: Fetch weather for the DESTINATION ─────────────────────
        # Weather is fetched for the DESTINATION (not the source) because
        # that's where the outdoor activities will take place.
        weather_data: Optional[WeatherCondition] = None
        decision_trace: list[DecisionPoint] = []

        if is_weather_relevant:
            # get_weather() handles caching, API call, and simulation fallback
            weather_data = await get_weather(destination, start_date, use_simulation=simulation_mode)
            decision_trace.append(DecisionPoint(
                decision="Fetched weather data for destination",
                reasoning=f"Weather is relevant for outdoor activities: {outdoor_activities}",
                data_used=format_weather_summary(weather_data)
            ))
        else:
            decision_trace.append(DecisionPoint(
                decision="Skipped weather lookup",
                reasoning="Activity appears to be primarily indoor or weather-independent",
                data_used=None
            ))

        # ── STEP 3: Build the full context prompt ─────────────────────────
        # This assembles source, destination, dates, weather data, and routing
        # instructions into one structured prompt string for the LLM.
        context_prompt = build_agent_prompt(
            user_request=user_request,
            current_location=current_location,
            destination=destination,
            start_date=start_date,
            end_date=end_date,
            weather_data=weather_data,
            weather_relevance=weather_relevance,
            language=language
        )

        # ── STEP 4: Call LLM with retry on 429 (rate limit) ──────────────
        # Gemini's free tier has rate limits. When we hit them (429 error
        # or RESOURCE_EXHAUSTED), we wait with exponential backoff and retry.
        # Wait times: 5s → 10s → 20s (2^attempt * 5 seconds).
        # After 3 failures, re-raise the last exception to trigger AgentError.
        max_retries = 3
        last_error = None
        for attempt in range(max_retries):
            try:
                result = await chronos_agent.run(context_prompt)
                break  # Success — exit retry loop
            except Exception as exc:
                err_str = str(exc)
                if "429" in err_str or "RESOURCE_EXHAUSTED" in err_str:
                    last_error = exc
                    wait_seconds = 2 ** attempt * 5  # Exponential backoff: 5s, 10s, 20s
                    if attempt < max_retries - 1:
                        await asyncio.sleep(wait_seconds)
                        continue  # Try again
                raise  # Non-429 error — don't retry, propagate immediately
        else:
            # All retries exhausted — raise the last 429 error
            raise last_error

        # ── STEP 5: Parse, validate, and enrich response ──────────────────
        # parse_agent_response cleans the JSON and validates with Pydantic.
        # If the LLM returned bad JSON or wrong types, this raises immediately.
        response = parse_agent_response(result.output)

        # Enrich the response with context that Python (not LLM) knows
        response.extracted_location = destination
        response.current_location = current_location  # Source city
        response.start_date = start_date
        response.end_date = end_date
        response.weather_relevance = weather_relevance
        response.weather_data = weather_data
        # Merge Python decision trace (steps 1–2) with LLM's own decision trace
        response.decision_trace = decision_trace + response.decision_trace
        response.location_used = destination
        response.location_confidence = 1.0  # Always 1.0 — user explicitly provided destination

        return response

    except Exception as e:
        # If ANYTHING fails (JSON parse error, validation error, network error, etc.),
        # return an AgentError model instead of raising — this keeps app.py from crashing.
        return AgentError(
            error_type=type(e).__name__,
            message=str(e),
            fallback_available=True,
            suggestion="Try simplifying your request or check your API configuration."
        )


def build_agent_prompt(
    user_request: str,
    current_location: Optional[str],
    destination: str,
    start_date: str,
    end_date: str,
    weather_data: Optional[WeatherCondition],
    weather_relevance: WeatherRelevance,
    language: str = "English"
) -> str:
    """
    Build the full context prompt for the Chronos agent.

    WHY A SEPARATE FUNCTION?
    Separating prompt construction from the agent call makes this unit-testable.
    You can call build_agent_prompt() independently and inspect the exact prompt
    that will be sent to the LLM — essential for debugging hallucinations.

    PROMPT STRUCTURE:
    Section 1: User's original request
    Section 2: Trip context (source, destination, dates) — explicitly labeled
    Section 3: Weather relevance assessment (from Python classification)
    Section 4: Weather data (if fetched) — including risk level
    Section 5: Task instructions — what the LLM must do next

    WHY PUSH ROUTING CONTEXT SO PROMINENTLY?
    Early LLM versions would "forget" the source location mid-generation.
    By repeating the routing rule multiple times (in system prompt + here),
    we significantly reduce the chance of the LLM ignoring the source city.
    """

    # Format the date range for human readability in the prompt
    if start_date == end_date:
        date_display = f"{format_date_human(start_date)} ({start_date})"
    else:
        date_display = f"{format_date_human(start_date)} to {format_date_human(end_date)} ({start_date} to {end_date})"

    source_str = current_location if current_location else "Unknown (assume local or nearby)"

    # Build the prompt as a list of sections, then join with newlines
    prompt_parts = [
        f"## User Request\n{user_request}",
        f"\n## Trip Context (user-supplied — do NOT override)",
        f"- 🏠 SOURCE (User's Current Location): {source_str}",
        f"- 🎯 DESTINATION (Where they want to go): {destination}",
        f"- 📅 Date range: {date_display}",
        f"",
        # Reinforce the routing rule — critical for multi-day plans
        f"ROUTING INSTRUCTION: Every plan MUST start at '{source_str}' and travel TO '{destination}'.",
        f"Day 1, Step 1 of every plan = depart from '{source_str}' heading to '{destination}'.",
    ]

    # Add weather classification results
    prompt_parts.append(f"\n## Weather Relevance Assessment")
    prompt_parts.append(f"- Relevant: {weather_relevance.is_relevant}")
    prompt_parts.append(f"- Confidence: {weather_relevance.confidence:.0%}")
    prompt_parts.append(f"- Outdoor activities: {weather_relevance.outdoor_activities}")

    # Add weather data if available — gives the LLM factual context for risk assessment
    if weather_data:
        risk_level = calculate_weather_risk(weather_data)  # Deterministic risk score
        prompt_parts.append(f"\n## Weather Data for DESTINATION ({weather_data.location}) on {weather_data.forecast_date}")
        prompt_parts.append(f"- Condition: {weather_data.condition}")
        prompt_parts.append(f"- Temperature: {weather_data.temperature_celsius}°C")
        prompt_parts.append(f"- Precipitation chance: {weather_data.precipitation_chance}%")
        prompt_parts.append(f"- Wind speed: {weather_data.wind_speed_kmh} km/h")
        prompt_parts.append(f"- Humidity: {weather_data.humidity_percent}%")
        prompt_parts.append(f"- Calculated risk level: {risk_level.value}")
        if weather_data.is_simulated:
            # Tell the LLM to inform the user this is estimated data, not a real forecast
            prompt_parts.append("- **NOTE: Estimated weather data (API forecast unavailable). Tell user clearly.**")

    # Final task instructions — what the LLM must produce
    prompt_parts.append("\n## Your Task")
    prompt_parts.append("FIRST: Perform REALITY CHECK on destination feasibility.")
    prompt_parts.append("THEN: Generate three distinct plans (Budget / Moderate / Luxury).")
    prompt_parts.append("Each plan MUST:")
    prompt_parts.append(f"  1. Start with travel from '{source_str}' to '{destination}'")
    prompt_parts.append("  2. Include REALISTIC cost breakdowns with INR amounts")
    prompt_parts.append("  3. Include food_recommendation for every meal-time step")
    prompt_parts.append("  4. Use appropriate transport_mode for the budget level")
    prompt_parts.append(f"  5. ALL times must fall within {start_date} to {end_date}")
    prompt_parts.append(f"  6. CRITICAL: Provide all string outputs translated perfectly into the following language: {language}")
    prompt_parts.append("IMPORTANT: For every step, use 'time_from' and 'time_to' in ISO 8601 (YYYY-MM-DDTHH:MM). NEVER combine them.")

    return "\n".join(prompt_parts)


# ──────────────────────────────────────────────────────────────────────────────
# Fallback Plan Generator
# ──────────────────────────────────────────────────────────────────────────────

def generate_fallback_response(
    user_request: str,
    destination: str,
    date: str,
    weather_data: Optional[WeatherCondition],
    current_location: Optional[str] = None,
) -> ChronosResponse:
    """
    Generate a minimal rule-based response when the LLM agent fails completely.

    WHY THIS EXISTS?
    To ensure the user ALWAYS gets SOMETHING useful, even when:
    - The Gemini API is completely down
    - Rate limits are exhausted after all retries
    - The response fails Pydantic validation repeatedly

    This is the final safety net in the error handling chain:
    API error → AgentError returned → UI shows fallback suggestion

    The fallback generates a simple 2-step plan:
    1. Travel from source to destination
    2. Perform the requested activity at destination

    It uses the real weather risk (if data is available) so the risk assessment
    is still valid even without the LLM.

    NOTE: This fallback is simpler than a real plan: no food recommendations,
    no cost breakdown, only Plan A. It signals to the user they should retry.
    """
    risk_level = (
        calculate_weather_risk(weather_data)
        if weather_data
        else RiskLevel.MEDIUM  # Default to MEDIUM risk when no weather data
    )

    weather_relevance = WeatherRelevance(
        is_relevant=True,
        confidence=0.5,  # Low confidence — we're in fallback mode
        explanation="Fallback mode - assuming weather may be relevant",
        outdoor_activities=[]
    )

    source = current_location or "your current location"

    # Build a minimal 2-step plan A
    plan_a = PlanOption(
        name="Original Plan",
        summary=f"Travel from {source} to {destination}",
        steps=[
            TaskStep(
                order=1,
                description=f"Depart from {source} towards {destination}",
                time_from=f"{date}T06:00",
                time_to=f"{date}T12:00",
                weather_sensitive=True,
                transport_mode="Train/Bus",  # Generic transport — LLM would pick the right one
                risk_note=f"Weather risk: {risk_level.value}"
            ),
            TaskStep(
                order=2,
                description=f"Arrive at {destination} and proceed with: {user_request}",
                time_from=f"{date}T12:00",
                time_to=f"{date}T20:00",
                weather_sensitive=True,
                location=destination,
                risk_note=f"Weather risk: {risk_level.value}"
            )
        ],
        overall_risk=risk_level,
        risk_explanation=format_risk_explanation(risk_level, weather_data) if weather_data else "Weather data unavailable",
        recommended=risk_level == RiskLevel.LOW  # Only recommend if weather is good
    )

    return ChronosResponse(
        original_request=user_request,
        extracted_location=destination,
        current_location=current_location,
        start_date=date,
        end_date=date,
        task_feasibility=TaskFeasibility(
            feasible=True,
            reason="Fallback mode — feasibility not evaluated",
            suggestion=None
        ),
        weather_relevance=weather_relevance,
        weather_data=weather_data,
        plan_a=plan_a,
        plan_b=None,  # No Plan B/C in fallback — only Plan A
        decision_trace=[
            DecisionPoint(
                decision="Used fallback planning",
                reasoning="LLM agent unavailable, using rule-based planning",
                data_used=None
            )
        ],
        agent_confidence=0.3  # Low confidence — this is a fallback, not a real plan
    )
