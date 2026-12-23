"""Main Streamlit application entry point for Face AI Attendance System."""
import sys
from pathlib import Path

# Ensure project root is importable when launched via `streamlit run frontend/app.py`
ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

import streamlit as st

from frontend.components.floating_controls import render_floating_controls
from frontend.components.navbar import render_navbar
from frontend.utils.styles import inject_global_css
from frontend.utils.theme import init_theme
from frontend.views.admin_dashboard import render_admin_dashboard
from frontend.views.comments import render_comments_page
from frontend.views.features import render_features_page
from frontend.views.home import render_home_page
from frontend.views.login import render_login_page
from frontend.views.register import render_register_page
from frontend.views.team import render_team_page
from frontend.views.tech_stack import render_tech_stack_page
from frontend.views.user_dashboard import render_user_dashboard

st.set_page_config(
    page_title="Face AI Attendance System",
    page_icon="🎯",
    layout="wide",
    initial_sidebar_state="collapsed",
)

init_theme()
inject_global_css()

if "page" not in st.session_state:
    st.session_state["page"] = "Home"

render_navbar()

page = st.session_state.get("page", "Home")
if page == "Home":
    render_home_page()
elif page == "Features":
    render_features_page()
elif page == "Tech Stack":
    render_tech_stack_page()
elif page == "Comments":
    render_comments_page()
elif page == "Team":
    render_team_page()
elif page == "Login":
    render_login_page()
elif page == "Register":
    render_register_page()
elif page == "Dashboard":
    render_admin_dashboard()
elif page == "UserDashboard":
    render_user_dashboard()
else:
    render_home_page()

st.markdown(
    """
    <div class="fa-footer">
      Face AI Attendance System • Secure, Contactless Biometric Attendance Tracking
    </div>
    """,
    unsafe_allow_html=True,
)
scanner_open = bool(
    st.session_state.get("scanner_active")
    or st.session_state.get("pending_decision")
    or (
        page == "Dashboard"
        and (st.session_state.get("user") or {}).get("role") == "Company_Admin"
        and not st.session_state.get("dashboard_auth_token")
        and st.session_state.get("admin_verify_scanner_active")
    )
    or (page == "Register" and st.session_state.get("reg_step") == 2 and st.session_state.get("reg_bio_consent"))
)
render_floating_controls(scanner_open=scanner_open)
