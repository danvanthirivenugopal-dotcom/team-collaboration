"""Team & System Roles page (Public Mode preserved; Company-Authenticated Mode shows right-aligned employee photos)."""
import html
import streamlit as st
from frontend.components.ui_kit import render_breadcrumb, render_empty_state, render_page_header
from frontend.utils.api_client import (
    ApiError,
    api_get,
    fetch_authenticated_image_data_uri,
    invalidate_profile_image_cache,
)

_ROLE_DEFINITIONS = [
    ("Guest", "Guest", "Newly registered or unknown-face enrollment associated with a company. Awaiting Admin or Company Admin role assignment; no dashboard or attendance access."),
    ("User", "User", "Regular employee of a registered company. Views personal Digital ID card, daily attendance history, check-in/out logs, and submits leave requests."),
    ("Premium_User", "Premium User", "Former, retired employee, or intern retaining Digital Employee ID Card access only (no attendance, leave, or administrative operations)."),
    ("Developer", "Developer", "Company employee with identical employee-level attendance, ID card, and leave permissions as User (no system/DB admin privileges)."),
    ("Admin", "Admin", "Operational company administrator: manages assigned employees, attendance, corrections, leave approvals, reports, scanner, and Guest -> User/Developer promotions."),
    ("Company_Admin", "Company Admin", "Highest authority within their own company: manages all 6 roles, Admin/Company Admin accounts, shifts, rules, scanners, security, and company settings."),
]


def _render_public_roles() -> None:
    cols = st.columns(2, gap="medium")
    for idx, (_key, role_label, desc) in enumerate(_ROLE_DEFINITIONS):
        with cols[idx % 2]:
            st.markdown(
                f"""
                <div class="fa-card" style="min-height:116px;">
                  <span class="pill pill-blue" style="margin-bottom:10px;">{role_label}</span>
                  <p class="fa-card-text">{desc}</p>
                </div>
                """,
                unsafe_allow_html=True,
            )


def _member_chip_html(member: dict, token: str) -> str:
    name = str(member.get("full_name") or "Member")
    initials = "".join(p[0].upper() for p in name.split()[:2]) or "U"
    dept = member.get("department") or ""
    desig = member.get("designation") or (member.get("role") or "").replace("_", " ")
    sub_parts = [p for p in (dept, desig) if p]
    sub_text = " • ".join(sub_parts) if sub_parts else "Active Member"

    img_uri = None
    if member.get("has_profile_image") and member.get("profile_image_url"):
        img_uri = fetch_authenticated_image_data_uri(
            member["profile_image_url"],
            token,
            version=int(member.get("profile_image_version") or 1),
        )

    avatar_html = (
        f'<img class="team-member-photo" src="{img_uri}" alt="{html.escape(name)}" />'
        if img_uri
        else f'<div class="team-member-initials" aria-label="{html.escape(name)}">{html.escape(initials)}</div>'
    )
    return (
        f'<div class="team-member-chip">'
        f'  {avatar_html}'
        f'  <div class="team-member-meta">'
        f'    <div class="team-member-name" title="{html.escape(name)}">{html.escape(name)}</div>'
        f'    <div class="team-member-sub" title="{html.escape(sub_text)}">{html.escape(sub_text)}</div>'
        f'  </div>'
        f'</div>'
    )


def render_team_page() -> None:
    render_breadcrumb("Home", "Team & Roles")
    render_page_header(
        "Project Team & Role Structure",
        "Access hierarchy and role-based permissions enforced across the Face AI Attendance System.",
        badge="ROLE ARCHITECTURE",
    )

    user = st.session_state.get("user")
    token = st.session_state.get("token")
    has_company_session = bool(
        user
        and token
        and user.get("company_id")
    )

    if not has_company_session:
        _render_public_roles()
        return

    top_l, top_r = st.columns([4, 1])
    with top_l:
        comp_label = html.escape(str(user.get("company_name") or "Authenticated Company"))
        st.caption(f"Showing approved active team members for **{comp_label}**")
    with top_r:
        if st.button("Refresh Team", key="btn_refresh_company_team", use_container_width=True):
            invalidate_profile_image_cache()
            st.rerun()

    try:
        team_data = api_get("/dashboard/team", token=token)
    except ApiError as exc:
        st.warning(f"Could not load company team members ({exc.message}). Displaying role structure.")
        _render_public_roles()
        return

    members = team_data.get("members") or []
    if not members:
        render_empty_state(
            "No Active Company Members Yet",
            "Approved employees and administrators for this company will appear inside their corresponding role cards.",
        )

    grouped: dict[str, list[dict]] = {}
    for m in members:
        grouped.setdefault(str(m.get("role") or "User"), []).append(m)

    cols = st.columns(2, gap="medium")
    for idx, (role_key, role_label, desc) in enumerate(_ROLE_DEFINITIONS):
        role_members = grouped.get(role_key, [])
        if role_members:
            chips_html = "".join(_member_chip_html(m, token) for m in role_members)
            right_html = f'<div class="team-role-members" style="max-height:220px;overflow-y:auto;">{chips_html}</div>'
            count_pill = f' <span class="pill pill-grey" style="margin-bottom:10px;margin-left:6px;">{len(role_members)}</span>'
        else:
            placeholder_text = "No active members assigned"
            right_html = f'<div class="team-role-members"><div class="team-member-placeholder">{placeholder_text}</div></div>'
            count_pill = ""

        with cols[idx % 2]:
            st.markdown(
                f"""
                <div class="fa-card" style="min-height:132px;">
                  <div class="team-role-body">
                    <div class="team-role-info">
                      <div>
                        <span class="pill pill-blue" style="margin-bottom:10px;">{role_label}</span>{count_pill}
                      </div>
                      <p class="fa-card-text">{desc}</p>
                    </div>
                    {right_html}
                  </div>
                </div>
                """,
                unsafe_allow_html=True,
            )
