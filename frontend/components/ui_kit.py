"""Reusable SaaS UI primitives: breadcrumbs, page headers, empty states, and analytics bars."""
import html
from pathlib import Path
from typing import Iterable, Optional
import base64
import streamlit as st


def logo_data_uri() -> str:
    """Return base64 data URI for the shared Face AI SVG logo."""
    logo_path = Path(__file__).resolve().parent.parent / "assets" / "logo.svg"
    if logo_path.exists():
        encoded = base64.b64encode(logo_path.read_bytes()).decode("ascii")
        return f"data:image/svg+xml;base64,{encoded}"
    return ""


def render_hero_banner(
    title: str = "SMART ATTENDANCE",
    description: str = "Real-time face recognition for accurate, secure and contactless attendance tracking.",
    subtitle_badge: str = "REAL-TIME BIOMETRIC ATTENDANCE",
) -> None:
    """Render the shared Face AI hero banner with right-side project logo."""
    uri = logo_data_uri()
    logo_html = f'<img src="{uri}" alt="Face AI Logo" class="hero-logo-img" />' if uri else ""
    st.markdown(
        f"""
        <div class="hero-card">
          <div style="flex:1;min-width:260px;">
            <span class="hero-badge">{html.escape(subtitle_badge)}</span>
            <h1 class="hero-title">{html.escape(title)}</h1>
            <p class="hero-desc">
              {html.escape(description)}
            </p>
          </div>
          <div style="display:flex;align-items:center;justify-content:center;">
            {logo_html}
          </div>
        </div>
        """,
        unsafe_allow_html=True,
    )


def render_scanner_stopped_box(instruction_html: str) -> None:
    """Render the shared stopped-scanner placeholder card."""
    st.markdown(
        f"""
        <div class="scanner-box-stopped">
          <div style="font-size:16px;font-weight:700;color:var(--fa-text-primary);">Scanner Stopped</div>
          <div style="font-size:13px;margin-top:6px;">{instruction_html}</div>
        </div>
        """,
        unsafe_allow_html=True,
    )


def render_stat_card(label: str, value: str, sub: str, variant: str = "stat-blue") -> None:
    """Render a shared bottom summary metric card."""
    st.markdown(
        f"""
        <div class="stat-card {html.escape(variant)}">
          <div class="stat-label">{html.escape(label)}</div>
          <div class="stat-value" style="font-size:24px;">{html.escape(str(value))}</div>
          <div class="stat-sub">{html.escape(sub)}</div>
        </div>
        """,
        unsafe_allow_html=True,
    )


def render_breadcrumb(*parts: str) -> None:
    """Render accessible breadcrumb trail (used on inner/dashboard pages)."""
    if not parts:
        return
    crumbs = []
    for idx, part in enumerate(parts):
        safe = html.escape(part)
        if idx == len(parts) - 1:
            crumbs.append(f'<span class="fa-breadcrumb-cur">{safe}</span>')
        else:
            crumbs.append(f'<span>{safe}</span><span class="fa-breadcrumb-sep" aria-hidden="true">›</span>')
    st.markdown(
        f'<nav class="fa-breadcrumb" aria-label="Breadcrumb">{"".join(crumbs)}</nav>',
        unsafe_allow_html=True,
    )


def render_page_header(title: str, subtitle: str, badge: Optional[str] = None) -> None:
    """Render a consistent SaaS page header banner."""
    badge_html = f'<span class="hero-badge">{html.escape(badge)}</span><br/>' if badge else ""
    st.markdown(
        f'<div class="fa-page-header">{badge_html}<h2>{html.escape(title)}</h2><p>{html.escape(subtitle)}</p></div>',
        unsafe_allow_html=True,
    )


def render_empty_state(title: str, subtitle: str) -> None:
    """Render a clean empty-state container when no records exist."""
    st.markdown(
        f'<div class="fa-empty"><div class="fa-empty-title">{html.escape(title)}</div><div style="font-size:13px;">{html.escape(subtitle)}</div></div>',
        unsafe_allow_html=True,
    )


def render_analytics_bars(title: str, rows: Iterable[tuple[str, float, float, str, str]]) -> None:
    """
    Render compact themed distribution bars inside an fa-card.
    Each row: (label, value, total, display_value, css_color)
    """
    items_html = []
    for label, val, total, disp, color in rows:
        pct = max(0.0, min(100.0, (float(val) / float(total) * 100.0) if total > 0 else 0.0))
        items_html.append(
            f'<div class="fa-bar-row">'
            f'<div class="fa-bar-meta"><span>{html.escape(label)}</span>'
            f'<span style="color:var(--fa-text-secondary);font-variant-numeric:tabular-nums;">{html.escape(disp)}</span></div>'
            f'<div class="fa-bar-track"><div class="fa-bar-fill" style="width:{pct:.1f}%;background:{color};"></div></div>'
            f'</div>'
        )
    st.markdown(
        f'<div class="fa-card"><div class="fa-card-title">{html.escape(title)}</div>{"".join(items_html)}</div>',
        unsafe_allow_html=True,
    )
