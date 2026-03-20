"""
app.py - Streamlit UI for Chronos travel planning agent (Premium Light Theme).

Provides:
- Current Location (auto-detect via IP) → Trip SOURCE
- Destination input (city/state/country) → Trip TARGET
- Date range selection
- Beautiful card-based plan display with expenses & food
"""

import asyncio
import base64
import threading
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional
import time

import streamlit as st
import streamlit.components.v1 as components

# Import the agent module — DO NOT use importlib.reload in production.
# The agent is created once when the server starts and reused across all sessions.
import agent
from agent import run_chronos

from models import ChronosResponse, AgentError, RiskLevel, PlanOption
from utils import get_risk_color, format_date_human, get_location_from_ip


# ──────────────────────────────────────────────────────────────────────────────
# @st.cache_resource — Agent Singleton
# ──────────────────────────────────────────────────────────────────────────────
# WHY @st.cache_resource?
# Without this, Streamlit re-imports and re-initializes the 'agent' module on
# EVERY widget interaction (full script re-run). @st.cache_resource pins the
# object in server memory so it's created once and shared across all sessions.
# This eliminates repeated module loading and reduces cold-start latency.
@st.cache_resource
def _get_chronos_agent():
    """Return the shared PydanticAI Agent instance (created once per process)."""
    return agent.chronos_agent


# ──────────────────────────────────────────────────────────────────────────────
# Async helper
# ──────────────────────────────────────────────────────────────────────────────

_LOOP: asyncio.AbstractEventLoop | None = None
_LOOP_THREAD: threading.Thread | None = None


def _get_loop() -> asyncio.AbstractEventLoop:
    global _LOOP, _LOOP_THREAD
    if _LOOP is None or _LOOP.is_closed():
        _LOOP = asyncio.new_event_loop()

        def _run_forever(loop):
            asyncio.set_event_loop(loop)
            loop.run_forever()

        _LOOP_THREAD = threading.Thread(target=_run_forever, args=(_LOOP,), daemon=True)
        _LOOP_THREAD.start()
    return _LOOP


def _run_async(coro):
    loop = _get_loop()
    future = asyncio.run_coroutine_threadsafe(coro, loop)
    return future.result()


# ──────────────────────────────────────────────────────────────────────────────
# Page Config
# ──────────────────────────────────────────────────────────────────────────────

st.set_page_config(
    page_title="Chronos — AI Travel Planner",
    page_icon="✈️",
    layout="wide",
    initial_sidebar_state="collapsed",
)


# ──────────────────────────────────────────────────────────────────────────────
# Custom CSS — Premium Light Theme (Stripe/Notion Inspired)
# ──────────────────────────────────────────────────────────────────────────────

st.markdown(
    """
<link href="https://fonts.googleapis.com/css2?family=Inter:wght@300;400;500;600;700;800&display=swap" rel="stylesheet">
<style>
    /* ── Base ── */
    html, body, [class*="css"] {
        font-family: 'Inter', sans-serif;
    }
    .main { background: #fafafa; }
    .block-container { 
        padding: 2rem 2.5rem 4rem; 
        max-width: 1000px; 
        margin: auto; 
    }

    /* ── Hide Streamlit Elements ── */
    #MainMenu {visibility: hidden;}
    header {visibility: hidden;}

    /* ── Hero Header ── */
    .hero-wrap {
        text-align: center;
        margin-bottom: 2.5rem;
        padding-top: 1rem;
    }
    .hero-title {
        font-size: 3.5rem; 
        font-weight: 800;
        color: #111827;
        margin: 0; 
        letter-spacing: -1.5px;
    }
    .hero-title span {
        background: linear-gradient(135deg, #4f46e5 0%, #7c3aed 100%);
        -webkit-background-clip: text; 
        -webkit-text-fill-color: transparent;
        background-clip: text;
    }
    .hero-sub {
        color: #6b7280; 
        font-size: 1.15rem;
        margin: 0.5rem 0 0; 
        font-weight: 400;
    }

    /* ── Section Labels ── */
    .section-label {
        font-size: 0.75rem; 
        font-weight: 700; 
        letter-spacing: 1px;
        text-transform: uppercase; 
        color: #6b7280;
        margin-bottom: 0.8rem; 
        margin-top: 0.5rem;
    }

    /* ── Input Card ── */
    .input-card {
        background: #ffffff;
        border: 1px solid #e5e7eb;
        border-radius: 16px;
        padding: 1.8rem;
        margin-bottom: 1.5rem;
        box-shadow: 0 4px 6px -1px rgba(0, 0, 0, 0.05), 0 2px 4px -1px rgba(0, 0, 0, 0.03);
    }

    /* ── Buttons ── */
    div[data-testid="stButton"] button[kind="primary"] {
        background: #4f46e5 !important;
        color: white !important;
        border: none !important; 
        border-radius: 12px !important;
        font-size: 1rem !important; 
        font-weight: 600 !important;
        padding: 0.6rem 0 !important;
        box-shadow: 0 4px 14px 0 rgba(79, 70, 229, 0.39) !important;
        transition: all 0.2s ease !important;
    }
    div[data-testid="stButton"] button[kind="primary"]:hover {
        transform: translateY(-1px);
        box-shadow: 0 6px 20px rgba(79, 70, 229, 0.23) !important;
    }
    
    div[data-testid="stButton"] button[kind="secondary"] {
        background: #ffffff !important;
        color: #374151 !important;
        border: 1px solid #d1d5db !important;
        border-radius: 8px !important;
        font-weight: 500 !important;
        transition: all 0.2s ease !important;
    }
    div[data-testid="stButton"] button[kind="secondary"]:hover {
        background: #f9fafb !important;
        border-color: #9ca3af !important;
        color: #111827 !important;
    }

    /* ── Streamlit overrides for Inputs ── */
    .stTextArea textarea, .stTextInput input, .stDateInput input {
        background: #ffffff !important;
        border: 1px solid #d1d5db !important;
        border-radius: 8px !important; 
        color: #111827 !important;
        font-size: 0.95rem !important;
        box-shadow: 0 1px 2px 0 rgba(0,0,0,0.05) !important;
        transition: all 0.2s ease !important;
    }
    .stTextArea textarea::placeholder, .stTextInput input::placeholder {
        color: #9ca3af !important;
    }
    .stTextArea textarea:focus, .stTextInput input:focus, .stDateInput input:focus {
        border-color: #4f46e5 !important;
        box-shadow: 0 0 0 3px rgba(79, 70, 229, 0.1) !important;
        outline: none !important;
    }
    label, .stTextInput label, .stTextArea label, .stDateInput label {
        color: #374151 !important; 
        font-weight: 600 !important;
        font-size: 0.85rem !important;
        margin-bottom: 0.2rem !important;
    }

    /* ── Location Chip ── */
    .loc-chip {
        display: inline-block;
        background: #f3f4f6;
        border: 1px solid #e5e7eb;
        color: #4b5563;
        border-radius: 20px;
        padding: 0.3rem 0.9rem;
        font-size: 0.8rem;
        font-weight: 600;
        margin-bottom: 0.75rem;
    }
    .dest-chip {
        background: #eff6ff;
        border: 1px solid #bfdbfe;
        color: #1d4ed8;
    }

    /* ── Plan Cards ── */
    .plan-card {
        background: #ffffff;
        border-radius: 16px;
        padding: 1.8rem;
        margin: 1.2rem 0;
        border: 1px solid #e5e7eb;
        box-shadow: 0 4px 6px -1px rgba(0, 0, 0, 0.05);
        position: relative; 
        transition: transform 0.2s, box-shadow 0.2s;
    }
    .plan-card:hover {
        transform: translateY(-2px);
        box-shadow: 0 10px 15px -3px rgba(0, 0, 0, 0.1);
    }

    /* ── Plan Badge ── */
    .plan-badge {
        display: inline-flex; align-items: center; gap: 6px;
        border-radius: 20px; padding: 0.3rem 0.8rem;
        font-size: 0.75rem; font-weight: 600;
        text-transform: uppercase; letter-spacing: 0.5px;
        margin-bottom: 0.8rem;
    }
    .badge-a { background: #ecfdf5; color: #059669; border: 1px solid #a7f3d0; }
    .badge-b { background: #fef3c7; color: #d97706; border: 1px solid #fde68a; }
    .badge-c { background: #f3e8ff; color: #7e22ce; border: 1px solid #d8b4fe; }
    .badge-recommended {
        background: #eff6ff; color: #1d4ed8;
        border: 1px solid #bfdbfe;
        font-size: 0.65rem; padding: 0.2rem 0.6rem; margin-left: 8px;
    }

    /* ── Plan Title ── */
    .plan-title {
        font-size: 1.5rem; font-weight: 800; color: #111827;
        margin: 0.2rem 0 0.2rem;
        letter-spacing: -0.5px;
    }
    .plan-summary { color: #4b5563; font-size: 0.95rem; margin-bottom: 1.2rem; line-height: 1.5; }

    /* ── Cost Summary Box ── */
    .cost-box {
        background: #f9fafb;
        border-radius: 12px;
        padding: 1.2rem;
        margin: 1rem 0 1.5rem;
        border: 1px solid #f3f4f6;
    }
    .cost-title {
        font-size: 0.75rem; font-weight: 700; text-transform: uppercase;
        letter-spacing: 1px; color: #6b7280;
        margin-bottom: 0.8rem;
    }
    .cost-row {
        display: flex; justify-content: space-between;
        font-size: 0.9rem; color: #374151;
        padding: 0.3rem 0; border-bottom: 1px dashed #e5e7eb;
    }
    .cost-row:last-child { border-bottom: none; }
    .cost-row .label { color: #6b7280; }
    .cost-total {
        display: flex; justify-content: space-between;
        font-size: 1.1rem; font-weight: 700; color: #111827;
        margin-top: 0.6rem; padding-top: 0.6rem;
        border-top: 2px solid #e5e7eb;
    }

    /* ── Step Timeline (Clean Cards) ── */
    .step-card {
        background: #ffffff;
        border: 1px solid #e5e7eb;
        border-radius: 12px;
        padding: 1rem 1.2rem;
        margin: 0.8rem 0;
        display: flex; gap: 1rem;
        box-shadow: 0 1px 2px 0 rgba(0,0,0,0.05);
    }
    .step-icon-box {
        width: 40px; height: 40px; border-radius: 8px;
        background: #f3f4f6;
        display: flex; align-items: center; justify-content: center;
        font-size: 1.2rem; flex-shrink: 0;
    }
    .step-body { flex: 1; }
    .step-meta-top {
        display: flex; justify-content: space-between; align-items: center;
        margin-bottom: 0.3rem;
    }
    .step-time {
        font-size: 0.75rem; font-weight: 600; color: #4b5563;
        background: #f3f4f6; padding: 0.15rem 0.5rem; border-radius: 4px;
    }
    .step-desc { font-size: 1rem; color: #111827; font-weight: 600; line-height: 1.4; margin-bottom: 0.4rem; }
    
    .step-tags {
        display: flex; flex-wrap: wrap; gap: 0.5rem; margin-top: 0.4rem;
    }
    .step-tag {
        font-size: 0.75rem; color: #6b7280;
        display: flex; align-items: center; gap: 4px;
    }
    .step-tag i { font-style: normal; color: #9ca3af; }

    /* ── Date Header ── */
    .date-header {
        font-size: 0.85rem; font-weight: 700; text-transform: uppercase;
        letter-spacing: 1px; color: #4f46e5;
        margin: 1.5rem 0 0.8rem;
        padding-bottom: 0.3rem;
        border-bottom: 1px solid #e5e7eb;
    }

    /* ── Risk & Warnings ── */
    .risk-badge {
        display: inline-flex; align-items: center; gap: 4px;
        border-radius: 6px; padding: 0.2rem 0.6rem;
        font-size: 0.7rem; font-weight: 700; text-transform: uppercase;
    }
    .risk-low { background: #ecfdf5; color: #059669; border: 1px solid #a7f3d0; }
    .risk-medium { background: #fef3c7; color: #d97706; border: 1px solid #fde68a; }
    .risk-high { background: #fff7ed; color: #ea580c; border: 1px solid #fed7aa; }
    .risk-critical { background: #fef2f2; color: #dc2626; border: 1px solid #fecaca; }

    .step-risk { color: #ea580c; font-size: 0.8rem; margin-top: 0.4rem; font-weight: 500; display: flex; align-items: center; gap: 4px; }
    
    /* ── Food Card ── */
    .food-card {
        background: #fdf2f8;
        border: 1px dashed #fbcfe8;
        border-radius: 8px;
        padding: 0.6rem 0.8rem;
        margin-top: 0.6rem;
        font-size: 0.85rem;
    }
    .food-name { font-weight: 600; color: #be185d; }
    .food-cuisine {
        display: inline-block;
        background: #fce7f3;
        border-radius: 4px; padding: 0.1rem 0.4rem;
        font-size: 0.7rem; color: #db2777; margin-left: 6px;
    }
    .food-reason { color: #831843; margin-top: 0.2rem; font-size: 0.8rem; }

    /* ── Weather Box ── */
    .weather-box {
        background: #ffffff;
        border: 1px solid #e5e7eb;
        border-radius: 16px;
        padding: 1.2rem 1.5rem;
        margin: 1rem 0 2rem;
        display: flex; align-items: center; gap: 1.2rem;
        box-shadow: 0 1px 3px rgba(0,0,0,0.05);
    }
    .weather-main { font-size: 2.5rem; }
    .weather-info { flex: 1; }
    .weather-location { font-weight: 700; color: #111827; font-size: 1.1rem; }
    .weather-detail { color: #4b5563; font-size: 0.9rem; margin-top: 0.2rem; }
    .weather-sim { color: #d97706; font-size: 0.75rem; margin-top: 0.3rem; font-weight: 500; }

    /* ── Tabs ── */
    .stTabs [data-baseweb="tab-list"] {
        background: #f3f4f6 !important;
        border-radius: 12px !important;
        padding: 6px !important;
        gap: 6px !important;
    }
    .stTabs [data-baseweb="tab"] {
        background: transparent !important;
        color: #4b5563 !important;
        border-radius: 8px !important;
        font-weight: 600 !important;
        font-size: 0.9rem !important;
        padding: 0.5rem 1rem !important;
    }
    .stTabs [aria-selected="true"] {
        background: #ffffff !important;
        color: #111827 !important;
        box-shadow: 0 1px 3px rgba(0,0,0,0.1) !important;
    }

    /* ── Metrics ── */
    [data-testid="stMetric"] {
        background: #ffffff !important;
        border-radius: 12px !important;
        padding: 1rem 1.2rem !important;
        border: 1px solid #e5e7eb !important;
        box-shadow: 0 1px 2px rgba(0,0,0,0.05);
    }
    [data-testid="stMetricLabel"] { color: #6b7280 !important; font-size: 0.8rem !important; font-weight: 600 !important; }
    [data-testid="stMetricValue"] { color: #111827 !important; font-size: 1.4rem !important; font-weight: 800 !important; }

    /* ── Divider ── */
    hr { border-color: #e5e7eb !important; margin: 2rem 0 !important; }

    /* ── Alerts ── */
    [data-testid="stInfo"] { background: #eff6ff !important; border: 1px solid #bfdbfe !important; border-radius: 12px !important; color: #1e3a8a !important; }
    [data-testid="stWarning"] { background: #fffbeb !important; border: 1px solid #fde68a !important; border-radius: 12px !important; color: #92400e !important; }
    [data-testid="stError"] { background: #fef2f2 !important; border: 1px solid #fecaca !important; border-radius: 12px !important; color: #b91c1c !important; }
    [data-testid="stSuccess"] { background: #ecfdf5 !important; border: 1px solid #a7f3d0 !important; border-radius: 12px !important; color: #065f46 !important; }

    /* ── Footer ── */
    .footer {
        text-align: center; color: #9ca3af;
        font-size: 0.85rem; margin-top: 4rem; padding-top: 2rem;
        border-top: 1px solid #e5e7eb;
    }
    
    /* ── Empty State ── */
    .empty-state {
        text-align: center;
        padding: 4rem 2rem;
        background: #ffffff;
        border: 1px dashed #d1d5db;
        border-radius: 16px;
        color: #6b7280;
        margin-top: 2rem;
        box-shadow: 0 1px 2px rgba(0,0,0,0.02);
    }
    .empty-icon { font-size: 3rem; margin-bottom: 1rem; color: #9ca3af; }
    .empty-title { font-size: 1.25rem; font-weight: 600; color: #374151; margin-bottom: 0.5rem; }
    .empty-desc { font-size: 0.95rem; max-width: 400px; margin: 0 auto; line-height: 1.5; }
    
    /* ── Skeleton Loading Styles ── */
    .skeleton-box {
        background: #f3f4f6;
        border-radius: 8px;
        animation: pulse 1.5s infinite ease-in-out;
        margin-bottom: 0.8rem;
    }
    @keyframes pulse {
        0% { opacity: 0.6; }
        50% { opacity: 1; }
        100% { opacity: 0.6; }
    }
</style>
""",
    unsafe_allow_html=True,
)


# ──────────────────────────────────────────────────────────────────────────────
# Session State
# ──────────────────────────────────────────────────────────────────────────────

_DEFAULTS = {
    "response": None,
    "task_input": "",
    "cur_city": "",
    "cur_state": "",
    "cur_country": "",
    "language": "English",
    "dst_city": "",
    "dst_state": "",
    "dst_country": "",
    "start_date_widget": datetime.now().date() + timedelta(days=1),
    "end_date_widget": datetime.now().date() + timedelta(days=1),
    "saved_plans": [],
    "ip_location": None,
    "ip_location_used": False,
    "gps_location": None,   # Browser GPS result (real device location)
    "gps_requested": False, # Whether we've injected the JS component yet
}

for key, default in _DEFAULTS.items():
    if key not in st.session_state:
        st.session_state[key] = default


# ──────────────────────────────────────────────────────────────────────────────
# Helpers
# ──────────────────────────────────────────────────────────────────────────────

def _fmt_time(time_from: Optional[str], time_to: Optional[str]) -> str:
    if not time_from and not time_to:
        return ""
    try:
        parts = []
        for raw in (time_from, time_to):
            if raw:
                dt = datetime.fromisoformat(raw)
                parts.append(dt.strftime("%I:%M %p").lstrip("0"))
            else:
                parts.append("?")
        return f"{parts[0]} – {parts[1]}"
    except (ValueError, TypeError):
        return f"{time_from} – {time_to}"


def _build_loc(city: str, state: str, country: str) -> str:
    parts = [p.strip() for p in (city, state, country) if p and p.strip()]
    return ", ".join(parts)


def _extract_date(iso_str: Optional[str]) -> Optional[str]:
    if not iso_str:
        return None
    return iso_str[:10] if len(iso_str) >= 10 else None


def _group_by_date(steps: list) -> dict[str, list]:
    grouped: dict[str, list] = defaultdict(list)
    for step in steps:
        date_key = _extract_date(step.time_from) or "Unscheduled"
        grouped[date_key].append(step)
    return dict(grouped)


def _weather_emoji(condition: str) -> str:
    c = condition.lower()
    if "thunder" in c or "storm" in c: return "⛈️"
    if "heavy rain" in c: return "🌧️"
    if "rain" in c or "drizzle" in c: return "🌦️"
    if "snow" in c: return "❄️"
    if "cloudy" in c or "overcast" in c: return "☁️"
    if "partly" in c: return "⛅"
    if "fog" in c or "mist" in c: return "🌫️"
    return "☀️"


def _step_icon(desc: str, transport: Optional[str]) -> str:
    d = desc.lower()
    t = (transport or "").lower()
    if any(k in t or k in d for k in ["flight", "fly", "airport"]): return "✈️"
    if any(k in t or k in d for k in ["train", "rail"]): return "🚆"
    if any(k in t or k in d for k in ["bus"]): return "🚌"
    if any(k in t or k in d for k in ["cab", "car", "auto", "taxi", "uber", "ola", "drive"]): return "🚗"
    if any(k in d for k in ["hotel", "stay", "check", "accommodation", "hostel", "resort"]): return "🏨"
    if any(k in d for k in ["breakfast", "lunch", "dinner", "food", "eat", "restaurant", "meal", "cafe"]): return "🍽️"
    if any(k in d for k in ["beach", "sea", "ocean", "coast"]): return "🏖️"
    if any(k in d for k in ["hik", "trek", "mountain", "climb"]): return "🥾"
    if any(k in d for k in ["temple", "church", "mosque", "monument", "heritage", "fort", "museum"]): return "🏛️"
    if any(k in d for k in ["park", "garden", "nature"]): return "🌳"
    return "📍"


# ──────────────────────────────────────────────────────────────────────────────
# Render Functions
# ──────────────────────────────────────────────────────────────────────────────

def render_cost_box(cost_breakdown):
    if not cost_breakdown: return
    transport = getattr(cost_breakdown, "transportation", "N/A")
    accommodation = getattr(cost_breakdown, "accommodation", "N/A")
    activities = getattr(cost_breakdown, "activities", "N/A")
    food = getattr(cost_breakdown, "food", "N/A")
    total = getattr(cost_breakdown, "total", "N/A")
    
    html = f"""
    <div class="cost-box">
        <div class="cost-title">Cost Estimation</div>
        <div class="cost-row"><span class="label">Transport</span><span>{transport}</span></div>
        <div class="cost-row"><span class="label">Accommodation</span><span>{accommodation}</span></div>
        <div class="cost-row"><span class="label">Activities</span><span>{activities}</span></div>
        <div class="cost-row"><span class="label">Food</span><span>{food}</span></div>
        <div class="cost-total"><span>Total</span><span>{total}</span></div>
    </div>
    """
    st.markdown(html, unsafe_allow_html=True)


def render_step(step):
    time_str = _fmt_time(step.time_from, step.time_to)
    loc_str = step.location or ""
    transport = getattr(step, "transport_mode", None) or ""
    icon = _step_icon(step.description, transport)

    tags = []
    if loc_str: tags.append(f'<div class="step-tag-pill"><i>📍</i> {loc_str}</div>')
    if transport: tags.append(f'<div class="step-tag-pill"><i>🚗</i> {transport}</div>')
    tags_html = " ".join(tags)

    risk_html = f'<div class="step-risk"><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="m21.73 18-8-14a2 2 0 0 0-3.48 0l-8 14A2 2 0 0 0 4 21h16a2 2 0 0 0 1.73-3Z"></path><line x1="12" y1="9" x2="12" y2="13"></line><line x1="12" y1="17" x2="12.01" y2="17"></line></svg> {step.risk_note}</div>' if getattr(step, "risk_note", None) else ""

    food = getattr(step, "food_recommendation", None)
    food_html = ""
    if food:
        name = getattr(food, "name", "Restaurant")
        cuisine = getattr(food, "cuisine_type", "Local")
        reason = getattr(food, "reason", "")
        food_html = f"""<div class="food-card">
<div><span class="food-name">🍽️ {name}</span> <span class="food-cuisine">{cuisine}</span></div>
<div class="food-reason">{reason}</div>
</div>"""

    time_badge = f'<div class="step-time">{time_str}</div>' if time_str else '<div class="step-time">Anytime</div>'
    
    # Clean description to prevent raw HTML issues
    clean_desc = step.description.replace('<', '&lt;').replace('>', '&gt;')
    _title = clean_desc.split(".")[0] if "." in clean_desc else clean_desc
    tags_out = f'<div class="step-tags">{tags_html}</div>' if tags_html else ""

    html = f"""<div class="step-card">
<div class="step-body">
<div class="step-header">
{time_badge}
<div class="step-number">Step {step.order}</div>
</div>
<div class="step-title">{icon} {_title}</div>
{tags_out}
<div class="step-desc">{clean_desc}</div>
{risk_html}
{food_html}
</div>
</div>"""
    st.markdown(html, unsafe_allow_html=True)


def render_plan(plan: PlanOption, badge_class: str, badge_label: str, multi_day: bool = False):
    budget = getattr(plan, "budget_level", "Moderate")
    experience = getattr(plan, "experience_type", "Mixed")
    recommended = getattr(plan, "recommended", False)

    risk_css = {RiskLevel.LOW: "low", RiskLevel.MEDIUM: "medium", RiskLevel.HIGH: "high", RiskLevel.CRITICAL: "critical"}
    risk_cls = risk_css.get(plan.overall_risk, "medium")
    risk_label = plan.overall_risk.value.upper() if hasattr(plan.overall_risk, 'value') else str(plan.overall_risk).upper()

    inner_badge_class = badge_class.replace('plan-', 'badge-')
    rec_badge = ' <span class="plan-badge badge-recommended">Recommended</span>' if recommended else ''

    st.markdown(
        f"""
        <div class="plan-card">
            <div style="margin-bottom:0.4rem;">
                <span class="plan-badge {inner_badge_class}">{badge_label}</span>{rec_badge}
            </div>
            <div class="plan-title">{plan.name}</div>
            <div class="plan-summary">{plan.summary}</div>
            <div style="display:flex;gap:0.8rem;align-items:center;flex-wrap:wrap;margin-bottom:1rem;">
                <span class="risk-badge risk-{risk_cls}">{risk_label} RISK</span>
                <span style="color:#6b7280;font-size:0.85rem;font-weight:500;">{budget} Budget &nbsp;·&nbsp; {experience}</span>
            </div>
            <div style="color:#4b5563;font-size:0.85rem;line-height:1.6;font-style:italic;">
                {plan.risk_explanation}
            </div>
        </div>
        """,
        unsafe_allow_html=True,
    )

    render_cost_box(getattr(plan, "cost_breakdown", None))

    if multi_day:
        grouped = _group_by_date(plan.steps)
        for date_key in sorted(grouped.keys()):
            label = format_date_human(date_key) if date_key != "Unscheduled" else "Unscheduled"
            st.markdown(f'<div class="date-header">{label}</div>', unsafe_allow_html=True)
            for step in grouped[date_key]:
                render_step(step)
    else:
        st.markdown('<div class="date-header">Itinerary</div>', unsafe_allow_html=True)
        for step in plan.steps:
            render_step(step)


def render_weather(weather):
    emoji = _weather_emoji(weather.condition)
    sim_note = '<div class="weather-sim">Estimated historical data used</div>' if weather.is_simulated else ""
    st.markdown(
        f"""<div class="weather-box">
            <div class="weather-main">{emoji}</div>
            <div class="weather-info">
                <div class="weather-location">Weather in {weather.location}</div>
                <div class="weather-detail">
                    {weather.condition.title()} &middot; {weather.temperature_celsius}°C &middot; {weather.precipitation_chance}% rain
                </div>
                {sim_note}
            </div>
        </div>""",
        unsafe_allow_html=True,
    )


def _save_plan(response: ChronosResponse):
    snapshot = {
        "request": response.original_request,
        "source": response.current_location or "—",
        "destination": response.extracted_location or response.location_used or "—",
        "dates": f"{response.start_date or '?'} – {response.end_date or '?'}",
        "generated_at": response.generated_at,
        "response": response,
    }
    st.session_state.saved_plans.insert(0, snapshot)


# ──────────────────────────────────────────────────────────────────────────────
# Hero Header
# ──────────────────────────────────────────────────────────────────────────────

st.markdown(
    """<div class="hero-wrap">
        <div class="hero-title">Welcome to <span>Chronos</span></div>
        <div class="hero-sub">Intelligent travel planning, beautifully designed.</div>
    </div>""",
    unsafe_allow_html=True,
)


# ──────────────────────────────────────────────────────────────────────────────
# Input Form
# ──────────────────────────────────────────────────────────────────────────────

st.markdown('<div class="input-card">', unsafe_allow_html=True)

st.markdown('<div class="section-label">Tell us about your trip</div>', unsafe_allow_html=True)
user_input = st.text_area(
    "Trip Description",
    value=st.session_state.task_input,
    placeholder="e.g., A 3-day relaxing beach holiday in Goa, or a weekend heritage tour...",
    height=80,
    label_visibility="collapsed",
    key="task_input_widget",
)
st.markdown("<br>", unsafe_allow_html=True)

col_src, col_dst = st.columns(2)

with col_src:
    st.markdown('<div class="loc-chip">🏠 Where are you starting?</div>', unsafe_allow_html=True)

    col_gps, col_ip = st.columns(2)

    with col_gps:
        # ── GPS GEOLOCATION (real device location via browser JS) ───────────
        # Injects a tiny JavaScript snippet that calls navigator.geolocation.
        # The JS posts the lat/lon back to Streamlit via a hidden text field,
        # which then triggers a rerun for us to read the coordinates.
        # This overcomes the core limitation of IP detection in cloud deployments:
        # IP detection finds the SERVER's location, not the user's browser.
        if st.button("📡 Use GPS", key="gps_btn", use_container_width=True, help="Gets your real device location via browser GPS"):
            st.session_state.gps_requested = True
            st.rerun()

        # Hidden text input to receive data from JS
        st.markdown('<style>div[data-testid="stTextInput"]:has(label p:contains("GPS_HIDDEN")) { display: none !important; }</style>', unsafe_allow_html=True)
        gps_val = st.text_input("GPS_HIDDEN", key="gps_hidden_input", label_visibility="collapsed")
        
        # When JS sets the hidden input, Streamlit triggers a rerun and we catch the value here
        if gps_val and gps_val != st.session_state.gps_location:
            st.session_state.gps_location = gps_val
            # Set it as our active source location
            parts = [p.strip() for p in gps_val.split(",")]
            st.session_state.cur_city = parts[0] if len(parts) >= 1 else ""
            st.session_state.cur_state = parts[1] if len(parts) >= 2 else ""
            st.session_state.cur_country = parts[2] if len(parts) >= 3 else ""
            st.session_state.cur_city_widget = st.session_state.cur_city
            st.session_state.cur_state_widget = st.session_state.cur_state
            st.session_state.cur_country_widget = st.session_state.cur_country
            # Show it in the UI as the successful detection
            st.session_state.ip_location = gps_val
            st.session_state.ip_location_used = True
            st.session_state.gps_requested = False
            st.rerun()

        # Inject JS geolocation when GPS button was pressed
        if st.session_state.gps_requested and not st.session_state.gps_location:
            # The JS prompts the browser for GPS permission,
            # then calls the Nominatim reverse-geocoding API to get a city name,
            # and stores it in a Streamlit text_input via DOM manipulation.
            components.html(
                """
                <div id="gps-status" style="font-size:12px;color:#6b7280;margin-top:4px;">Acquiring GPS...</div>
                <script>
                function getLocation() {
                    if (!navigator.geolocation) {
                        document.getElementById('gps-status').innerText = 'GPS not supported';
                        return;
                    }
                    document.getElementById('gps-status').innerText = 'Requesting GPS...';
                    navigator.geolocation.getCurrentPosition(
                        function(pos) {
                            var lat = pos.coords.latitude.toFixed(4);
                            var lon = pos.coords.longitude.toFixed(4);
                            document.getElementById('gps-status').innerText = 'Resolving city...';
                            // Reverse-geocode using OpenStreetMap Nominatim (free, no key)
                            fetch('https://nominatim.openstreetmap.org/reverse?format=jsonv2&lat='+lat+'&lon='+lon, {
                                headers: {'User-Agent': 'Chronos-App/1.0'}
                            })
                            .then(res => res.json())
                            .then(data => {
                                var addr = data.address || {};
                                var city = addr.city || addr.town || addr.village || addr.county || '';
                                var state = addr.state || '';
                                var country = addr.country || '';
                                var location = [city, state, country].filter(Boolean).join(', ');
                                document.getElementById('gps-status').innerText = 'Found: ' + location;
                                
                                // Streamlit React DOM hack to pass data from a raw HTML iframe to standard Python text_input
                                var inputs = window.parent.document.querySelectorAll('input[aria-label="GPS_HIDDEN"]');
                                if (inputs.length > 0) {
                                    var inputElement = inputs[0];
                                    var nativeInputValueSetter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, "value").set;
                                    nativeInputValueSetter.call(inputElement, location);
                                    inputElement.dispatchEvent(new Event('input', { bubbles: true }));
                                }
                            })
                            .catch(() => {
                                document.getElementById('gps-status').innerText = 'Geocoding failed';
                            });
                        },
                        function(err) {
                            document.getElementById('gps-status').innerText = 'GPS denied: ' + err.message;
                        },
                        {timeout: 10000, enableHighAccuracy: true}
                    );
                }
                getLocation();
                </script>
                """,
                height=40,
            )
            st.info("📡 Allow location access in your browser popup")

    with col_ip:
        if st.button("🔍 Detect via IP", key="detect_btn", use_container_width=True, help="Detect location from internet IP (may show server location in cloud)"):
            with st.spinner("Detecting..."):
                detected = get_location_from_ip()
            if detected:
                st.session_state.ip_location = detected
                st.session_state.ip_location_used = False
            else:
                st.session_state.ip_location = None
                st.warning("Could not auto-detect.")

    if st.session_state.ip_location and not st.session_state.ip_location_used:
        st.info(f"📍 {st.session_state.ip_location}")
        c1, c2 = st.columns(2)
        with c1:
            if st.button("Use this", key="use_loc", use_container_width=True):
                parts = [p.strip() for p in st.session_state.ip_location.split(",")]
                st.session_state.cur_city = parts[0] if len(parts) >= 1 else ""
                st.session_state.cur_state = parts[1] if len(parts) >= 2 else ""
                st.session_state.cur_country = parts[2] if len(parts) >= 3 else ""
                st.session_state.cur_city_widget = st.session_state.cur_city
                st.session_state.cur_state_widget = st.session_state.cur_state
                st.session_state.cur_country_widget = st.session_state.cur_country
                st.session_state.ip_location_used = True
                st.rerun()
        with c2:
            if st.button("Enter manually", key="manual_loc", use_container_width=True):
                st.session_state.ip_location = None
                st.session_state.ip_location_used = False
                st.rerun()

    cur_city = st.text_input("City", value=st.session_state.cur_city, placeholder="City", key="cur_city_widget")
    cur_sc, cur_cc = st.columns(2)
    with cur_sc: cur_state = st.text_input("State", value=st.session_state.cur_state, placeholder="State", key="cur_state_widget")
    with cur_cc: cur_country = st.text_input("Country", value=st.session_state.cur_country, placeholder="Country", key="cur_country_widget")

with col_dst:
    st.markdown('<div class="loc-chip dest-chip">🎯 Where do you want to go?</div>', unsafe_allow_html=True)
    
    # Empty space to align with Detect Location button
    st.write("")
    st.write("")
    
    dst_city = st.text_input("City", value=st.session_state.dst_city, placeholder="Destination City", key="dst_city_widget")
    dst_sc, dst_cc = st.columns(2)
    with dst_sc: dst_state = st.text_input("State", value=st.session_state.dst_state, placeholder="State", key="dst_state_widget")
    with dst_cc: dst_country = st.text_input("Country", value=st.session_state.dst_country, placeholder="Country", key="dst_country_widget")

st.markdown("<br>", unsafe_allow_html=True)
st.markdown('<div class="section-label">Trip Details</div>', unsafe_allow_html=True)
date_col1, date_col2, lang_col = st.columns([1, 1, 1])
with date_col1:
    start_date = st.date_input("Departure", min_value=datetime.now().date(), key="start_date_widget")
with date_col2:
    end_date = st.date_input("Return", min_value=datetime.now().date(), key="end_date_widget")
with lang_col:
    SUPPORTED_LANGUAGES = ["English", "Hindi", "Gujarati", "Spanish", "French", "German", "Japanese", "Chinese", "Italian", "Portuguese"]
    selected_lang = st.selectbox("Language", options=SUPPORTED_LANGUAGES, index=SUPPORTED_LANGUAGES.index(st.session_state.language) if st.session_state.language in SUPPORTED_LANGUAGES else 0, key="lang_widget")
    st.session_state.language = selected_lang

st.markdown("<br>", unsafe_allow_html=True)
generate_clicked = st.button("✨ Generate Travel Plan", type="primary", use_container_width=True)
st.markdown('</div>', unsafe_allow_html=True) # End input card


# ──────────────────────────────────────────────────────────────────────────────
# Validation & Execution
# ──────────────────────────────────────────────────────────────────────────────

if generate_clicked:
    st.session_state.response = None
    st.session_state.task_input = user_input
    st.session_state.cur_city = cur_city
    st.session_state.cur_state = cur_state
    st.session_state.cur_country = cur_country
    st.session_state.dst_city = dst_city
    st.session_state.dst_state = dst_state
    st.session_state.dst_country = dst_country
    
    current_loc_str = _build_loc(cur_city, cur_state, cur_country)
    destination_str = _build_loc(dst_city, dst_state, dst_country)

    if not user_input.strip() or not destination_str:
        st.warning("Please provide both a trip description and a destination.")
        st.stop()

    if end_date < start_date:
        st.warning("Return date cannot be before departure date.")
        st.stop()
    
    # Render Skeleton UI before generating
    loading_placeholder = st.empty()
    with loading_placeholder.container():
        st.markdown(
            """
            <div class="plan-card">
                <div class="skeleton-box" style="width: 150px; height: 20px; border-radius: 10px;"></div>
                <div class="skeleton-box" style="width: 80%; height: 32px; border-radius: 8px; margin-top: 1rem;"></div>
                <div class="skeleton-box" style="width: 60%; height: 20px; border-radius: 6px;"></div>
                <div class="skeleton-box" style="width: 100%; height: 100px; border-radius: 12px; margin-top: 1.5rem;"></div>
            </div>
            """, unsafe_allow_html=True
        )

    with st.spinner("Crafting your personalized itinerary..."):
        try:
            start_str = start_date.strftime("%Y-%m-%d")
            end_str = end_date.strftime("%Y-%m-%d")
            response = _run_async(
                run_chronos(
                    user_request=user_input.strip(),
                    destination=destination_str,
                    start_date=start_str,
                    end_date=end_str,
                    current_location=current_loc_str if current_loc_str else None,
                    language=st.session_state.language,
                )
            )
            st.session_state.response = response
            if isinstance(response, ChronosResponse):
                _save_plan(response)
        except Exception as e:
            st.error(f"Error: {e}")
        finally:
            loading_placeholder.empty()


# ──────────────────────────────────────────────────────────────────────────────
# Results
# ──────────────────────────────────────────────────────────────────────────────

if not st.session_state.response and not generate_clicked:
    st.markdown("""
        <div class="empty-state">
            <div class="empty-icon">🧭</div>
            <div class="empty-title">Ready to explore?</div>
            <div class="empty-desc">Fill out the details above and let Chronos generate a complete, beautifully organized itinerary tailored just for you.</div>
        </div>
    """, unsafe_allow_html=True)

if st.session_state.response:
    response = st.session_state.response
    st.markdown("---")

    if isinstance(response, AgentError):
        st.error(f"**Error:** {response.message}")
        st.info(f"💡 **Suggestion:** {response.suggestion}")

    elif isinstance(response, ChronosResponse):
        is_multi_day = bool(response.start_date and response.end_date and response.start_date != response.end_date)

        m1, m2, m3, m4 = st.columns(4)
        with m1: st.metric("From", response.current_location or "—")
        with m2: st.metric("To", response.extracted_location or "—")
        with m3:
            if is_multi_day:
                try:
                    d1 = datetime.strptime(response.start_date, "%Y-%m-%d").date()
                    d2 = datetime.strptime(response.end_date, "%Y-%m-%d").date()
                    nights = (d2 - d1).days
                    st.metric("Duration", f"{nights} Night{'s' if nights > 1 else ''}")
                except:
                    st.metric("Duration", f"{response.start_date} → {response.end_date}")
            else:
                st.metric("Duration", format_date_human(response.start_date) if response.start_date else "—")
        with m4:
            st.metric("Type", "Outdoor" if response.weather_relevance and response.weather_relevance.is_relevant else "Indoor")

        if not response.task_feasibility.feasible:
            st.error(f"❌ **Not feasible:** {response.task_feasibility.reason}")
            if response.task_feasibility.suggestion:
                st.info(f"💡 **Try instead:** {response.task_feasibility.suggestion}")
        else:
            if response.weather_data:
                render_weather(response.weather_data)

            st.markdown('<div class="section-label">Your Itineraries</div>', unsafe_allow_html=True)

            tab_labels = []
            if response.plan_a: tab_labels.append("Plan A (Budget)")
            if response.plan_b: tab_labels.append("Plan B (Moderate)")
            if response.plan_c: tab_labels.append("Plan C (Luxury)")

            if tab_labels:
                tabs = st.tabs(tab_labels)
                tab_idx = 0
                if response.plan_a:
                    with tabs[tab_idx]: render_plan(response.plan_a, "plan-a", "Plan A", is_multi_day)
                    tab_idx += 1
                if response.plan_b:
                    with tabs[tab_idx]: render_plan(response.plan_b, "plan-b", "Plan B", is_multi_day)
                    tab_idx += 1
                if response.plan_c:
                    with tabs[tab_idx]: render_plan(response.plan_c, "plan-c", "Plan C", is_multi_day)

st.markdown('<div class="footer">Chronos AI &nbsp;·&nbsp; Proudly powered by Gemini</div>', unsafe_allow_html=True)
