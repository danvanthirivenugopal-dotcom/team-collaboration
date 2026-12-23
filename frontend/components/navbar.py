"""
Responsive Navigation Bar & Collapsible Sidebar:
- Desktop/Laptop (> 960px): Exact handwritten horizontal navigation bar.
- Tablet/Mobile (<= 960px): Compact Brand + Hamburger Menu popover (no cramped multi-button wrapping!).
- Dashboard views: Also provides a collapsible sidebar for quick section/role switching.
"""
import streamlit as st
from frontend.utils.api_client import ApiError, api_post
from frontend.utils.theme import get_theme, toggle_theme


def _nav_items_for_session(user: dict | None) -> tuple[str, list[tuple[str, str]], bool]:
    if not user:
        return (
            "Attendance System",
            [
                ("Home", "Home"),
                ("Features", "Features"),
                ("Tech Stack", "Tech Stack"),
                ("Comments", "Comments"),
                ("Team", "Team"),
                ("Login", "Login"),
                ("Register", "Register"),
            ],
            False,
        )

    role = user.get("role")
    is_company_admin = role == "Company_Admin"
    is_admin = role == "Admin"
    if is_company_admin:
        # Handwritten Page 4: Comment converts to Dashboard after Company login
        return (
            user.get("company_name") or "Company Console",
            [
                ("Home", "Home"),
                ("Features", "Features"),
                ("Tech Stack", "Tech Stack"),
                ("Dashboard", "Dashboard"),
                ("Team", "Team"),
            ],
            True,
        )

    if is_admin:
        return (
            f"{user.get('full_name', '')} (Admin)",
            [
                ("Home", "Home"),
                ("Features", "Features"),
                ("Tech Stack", "Tech Stack"),
                ("Dashboard", "Dashboard"),
                ("Team", "Team"),
            ],
            True,
        )

    if role == "Guest":
        return (
            f"{user.get('full_name', '')} (Guest)",
            [
                ("Home", "Home"),
                ("Features", "Features"),
                ("Tech Stack", "Tech Stack"),
                ("Comments", "Comments"),
                ("Team", "Team"),
            ],
            True,
        )

    dash_label = "ID Card" if role == "Premium_User" else "Dashboard"
    return (
        f"{user.get('full_name', '')} ({(role or 'User').replace('_', ' ')})",
        [
            ("Home", "Home"),
            ("Features", "Features"),
            ("Tech Stack", "Tech Stack"),
            ("Comments", "Comments"),
            (dash_label, "UserDashboard"),
            ("Team", "Team"),
        ],
        True,
    )


def render_navbar() -> None:
    user = st.session_state.get("user")
    current_page = st.session_state.get("page", "Home")
    sub_label, nav_items, is_logged_in = _nav_items_for_session(user)

    brand_html = f"""
        <div class="nav-brand">
          <span class="nav-brand-dot">FA</span>
          <div>
            <div class="nav-brand-text">FACE AI</div>
            <div class="nav-brand-sub">{sub_label}</div>
          </div>
        </div>
    """

    # 1. Desktop / Laptop Full Horizontal Navbar (hidden <= 960px via CSS)
    with st.container(key="fa_nav_desktop"):
        col_count = len(nav_items) + (2 if is_logged_in else 1)
        weights = [2.4] + [0.88] * (col_count - 1)
        cols = st.columns(weights)
        with cols[0]:
            st.markdown(brand_html, unsafe_allow_html=True)
        for idx, (label, target) in enumerate(nav_items, start=1):
            with cols[idx]:
                btn_type = "primary" if current_page == target else "secondary"
                if st.button(label, key=f"nav_d_{target}_{idx}", type=btn_type, use_container_width=True):
                    st.session_state["page"] = target
                    st.rerun()
        if is_logged_in:
            with cols[-1]:
                if st.button("Logout", key="nav_d_logout", use_container_width=True):
                    _logout()

    # 2. Tablet / Mobile Compact Navbar with Hamburger Menu Popover (visible <= 960px via CSS)
    with st.container(key="fa_nav_mobile"):
        m_brand, m_menu = st.columns([2.2, 1.1])
        with m_brand:
            st.markdown(brand_html, unsafe_allow_html=True)
        with m_menu:
            with st.popover("☰ Menu", use_container_width=True):
                for idx, (label, target) in enumerate(nav_items):
                    btn_type = "primary" if current_page == target else "secondary"
                    if st.button(label, key=f"nav_m_{target}_{idx}", type=btn_type, use_container_width=True):
                        st.session_state["page"] = target
                        st.rerun()
                if is_logged_in:
                    if st.button("Logout", key="nav_m_logout", use_container_width=True):
                        _logout()
                st.markdown("---")
                t = get_theme()
                t_label = "☀️ Switch to Light Mode" if t["name"] == "dark" else "🌙 Switch to Dark Mode"
                if st.button(t_label, key="nav_m_theme", use_container_width=True):
                    toggle_theme()
                    st.rerun()

    # 3. Collapsible Dashboard Sidebar (for logged-in users / admins)
    if user:
        with st.sidebar:
            st.markdown(f"### {user.get('full_name', 'Account')}")
            st.caption(f"Role: **{user.get('role', '').replace('_', ' ')}**")
            if user.get("company_name"):
                st.caption(f"Company: **{user.get('company_name')}**")
            st.markdown("---")
            for idx, (label, target) in enumerate(nav_items):
                btn_type = "primary" if current_page == target else "secondary"
                if st.button(label, key=f"sb_nav_{target}_{idx}", type=btn_type, use_container_width=True):
                    st.session_state["page"] = target
                    st.rerun()
            st.markdown("---")
            t = get_theme()
            if st.button("☀️ Light Mode" if t["name"] == "dark" else "🌙 Dark Mode", key="sb_theme", use_container_width=True):
                toggle_theme()
                st.rerun()
            if st.button("Logout", key="sb_logout", use_container_width=True):
                _logout()


def _logout() -> None:
    token = st.session_state.get("token")
    if token:
        cur_sc_sid = st.session_state.get("scanner_session_id")
        if cur_sc_sid:
            try:
                api_post("/scanner/session/stop", {"scanner_session_id": cur_sc_sid, "reason": "logout"}, token=token, timeout=5)
            except ApiError:
                pass
        if st.session_state.get("dashboard_auth_token"):
            try:
                api_post("/dashboard/face-verify/revoke", {}, token=token, timeout=5)
            except ApiError:
                pass
        try:
            api_post("/auth/logout", {}, token=token, timeout=5)
        except ApiError:
            pass
    for k in (
        "token",
        "refresh_token",
        "user",
        "dashboard_auth_token",
        "dashboard_owner_id",
        "dashboard_session_ref",
        "admin_verify_nonce",
        "admin_verify_result",
        "admin_verify_scanner_active",
        "admin_verify_error",
        "scanner_active",
        "scanner_session_id",
        "pending_decision",
        "last_scan_result",
        "last_scan_error",
        "particip_filter",
        "act_page_num",
        "act_search_q",
        "act_dept_q",
        "act_role_q",
        "act_status_q",
        "reg_enrollment_token",
        "reg_enrollment_done",
        "reg_basic",
        "reg_completed_notice",
    ):
        st.session_state.pop(k, None)
    st.session_state["page"] = "Home"
    st.rerun()
