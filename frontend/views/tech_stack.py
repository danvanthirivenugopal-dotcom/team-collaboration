"""Tech Stack page displaying the ACTUAL installed technologies from backend API."""
import streamlit as st
from frontend.components.ui_kit import render_breadcrumb, render_empty_state, render_page_header
from frontend.utils.api_client import ApiError, api_get


def render_tech_stack_page() -> None:
    render_breadcrumb("Home", "Technical Stack")
    render_page_header(
        "Technical Stack",
        "Live runtime inventory of computer vision models, API frameworks, and database engines active in this deployment.",
        badge="VERIFIED ARCHITECTURE",
    )

    try:
        data = api_get("/public/tech-stack")
        items = data.get("items", [])
    except ApiError as exc:
        st.error(f"Could not fetch runtime stack info: {exc.message}")
        return

    if not items:
        render_empty_state("No Stack Components Reported", "Start the FastAPI backend to inspect active runtime technologies.")
        return

    cols = st.columns(3, gap="medium")
    for idx, item in enumerate(items):
        active = item.get("active", False)
        pill_cls = "pill-green" if active else "pill-red"
        pill_txt = "Active" if active else "Not Installed / Missing Model"
        version_txt = item.get("version") or "—"
        with cols[idx % 3]:
            st.markdown(
                f"""
                <div class="fa-card" style="min-height:128px;">
                  <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:10px;gap:6px;">
                    <span style="font-size:11px;color:var(--fa-text-secondary);font-weight:700;text-transform:uppercase;letter-spacing:0.5px;">{item.get('category')}</span>
                    <span class="pill {pill_cls}">{pill_txt}</span>
                  </div>
                  <div class="fa-card-title">{item.get('name')}</div>
                  <p class="fa-card-text" style="font-size:12.5px;">{version_txt}</p>
                </div>
                """,
                unsafe_allow_html=True,
            )
