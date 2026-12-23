"""Centralized Light & Dark theme tokens and state persistence controller."""
import streamlit as st

LIGHT_THEME = {
    "name": "light",
    "primary": "#2563EB",
    "primary_hover": "#1D4ED8",
    "light_blue": "#60A5FA",
    "success": "#10B981",
    "success_bg": "#ECFDF5",
    "success_border": "#A7F3D0",
    "error": "#EF4444",
    "error_bg": "#FEF2F2",
    "error_border": "#FECACA",
    "warning": "#F59E0B",
    "bg_main": "#FFFFFF",
    "bg_secondary": "#F8FAFC",
    "bg_card": "#FFFFFF",
    "bg_elevated": "#F1F5F9",
    "bg_badge": "#EFF6FF",
    "border_badge": "#BFDBFE",
    "text_primary": "#0F172A",
    "text_secondary": "#64748B",
    "text_muted": "#475569",
    "border": "#E2E8F0",
    "shadow": "0 4px 18px rgba(15, 23, 42, 0.06)",
    "shadow_hover": "0 10px 28px rgba(37, 99, 235, 0.10), 0 2px 8px rgba(15, 23, 42, 0.05)",
    "shadow_fab": "0 8px 24px rgba(15, 23, 42, 0.16)",
    "scanner_bg": "#0F172A",
    "scanner_text": "#F8FAFC",
    "decision_bg": "#EFF6FF",
    "hero_glow": "radial-gradient(circle at top right, rgba(96, 165, 250, 0.12), transparent 55%)",
}

DARK_THEME = {
    "name": "dark",
    "primary": "#60A5FA",
    "primary_hover": "#3B82F6",
    "light_blue": "#93C5FD",
    "success": "#34D399",
    "success_bg": "rgba(16, 185, 129, 0.14)",
    "success_border": "rgba(52, 211, 153, 0.35)",
    "error": "#F87171",
    "error_bg": "rgba(239, 68, 68, 0.14)",
    "error_border": "rgba(248, 113, 113, 0.35)",
    "warning": "#FBBF24",
    "bg_main": "#0B1120",
    "bg_secondary": "#111827",
    "bg_card": "#1E293B",
    "bg_elevated": "#0F172A",
    "bg_badge": "rgba(96, 165, 250, 0.16)",
    "border_badge": "rgba(147, 197, 253, 0.35)",
    "text_primary": "#F8FAFC",
    "text_secondary": "#CBD5E1",
    "text_muted": "#94A3B8",
    "border": "#334155",
    "shadow": "0 6px 24px rgba(0, 0, 0, 0.35)",
    "shadow_hover": "0 12px 32px rgba(0, 0, 0, 0.48), 0 0 0 1px rgba(96, 165, 250, 0.22)",
    "shadow_fab": "0 10px 28px rgba(0, 0, 0, 0.50)",
    "scanner_bg": "#0F172A",
    "scanner_text": "#F8FAFC",
    "decision_bg": "rgba(96, 165, 250, 0.14)",
    "hero_glow": "radial-gradient(circle at top right, rgba(96, 165, 250, 0.14), transparent 55%)",
}


def init_theme() -> str:
    """Initialize theme from query_params or session_state (defaults to Light Mode)."""
    qp_theme = st.query_params.get("theme")
    if qp_theme in ("light", "dark") and "theme" not in st.session_state:
        st.session_state["theme"] = qp_theme
    elif "theme" not in st.session_state:
        st.session_state["theme"] = "light"

    current = st.session_state["theme"]
    if st.query_params.get("theme") != current:
        st.query_params["theme"] = current
    return current


def toggle_theme() -> str:
    current = st.session_state.get("theme", "light")
    nxt = "dark" if current == "light" else "light"
    st.session_state["theme"] = nxt
    st.query_params["theme"] = nxt
    return nxt


def get_theme() -> dict:
    mode = st.session_state.get("theme", "light")
    return DARK_THEME if mode == "dark" else LIGHT_THEME
