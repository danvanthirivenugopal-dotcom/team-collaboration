"""UI & Theme automated verification using Streamlit AppTest + theme state tests."""
import sys
from pathlib import Path
import pytest
from streamlit.testing.v1 import AppTest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from frontend.utils.theme import DARK_THEME, LIGHT_THEME


def test_theme_tokens_match_specification():
    assert LIGHT_THEME["primary"] == "#2563EB"
    assert LIGHT_THEME["light_blue"] == "#60A5FA"
    assert LIGHT_THEME["success"] == "#10B981"
    assert LIGHT_THEME["error"] == "#EF4444"
    assert LIGHT_THEME["bg_main"] == "#FFFFFF"
    assert LIGHT_THEME["bg_secondary"] == "#F8FAFC"
    assert LIGHT_THEME["bg_card"] == "#FFFFFF"
    assert LIGHT_THEME["text_primary"] == "#0F172A"
    assert LIGHT_THEME["text_secondary"] == "#64748B"
    assert LIGHT_THEME["border"] == "#E2E8F0"

    assert DARK_THEME["primary"] == "#60A5FA"
    assert DARK_THEME["light_blue"] == "#93C5FD"
    assert DARK_THEME["success"] == "#34D399"
    assert DARK_THEME["error"] == "#F87171"
    assert DARK_THEME["bg_main"] == "#0B1120"
    assert DARK_THEME["bg_secondary"] == "#111827"
    assert DARK_THEME["bg_card"] == "#1E293B"
    assert DARK_THEME["text_primary"] == "#F8FAFC"
    assert DARK_THEME["text_secondary"] == "#CBD5E1"
    assert DARK_THEME["border"] == "#334155"


def test_app_renders_light_and_dark_and_persists_across_pages():
    at = AppTest.from_file(str(ROOT / "frontend" / "app.py"), default_timeout=15)
    at.run()
    assert not at.exception
    assert at.session_state["theme"] == "light"
    assert at.query_params["theme"] == "light"

    # Toggle theme via the hidden bridge button used by the Floating Theme FAB
    toggle_btn = next(b for b in at.button if b.key == "fa_hidden_theme_trigger")
    toggle_btn.click().run()
    assert not at.exception
    assert at.session_state["theme"] == "dark"
    assert at.query_params["theme"] == "dark"

    # Navigate across public pages and confirm Dark Mode persists without resetting
    for page_name in ("Features", "Tech Stack", "Comments", "Team", "Login", "Register", "Home"):
        at.session_state["page"] = page_name
        at.run()
        assert not at.exception, f"Exception on page {page_name}: {at.exception}"
        assert at.session_state["theme"] == "dark"
        assert at.query_params["theme"] == "dark"


def test_app_restores_dark_mode_from_query_param_on_fresh_load():
    at = AppTest.from_file(str(ROOT / "frontend" / "app.py"), default_timeout=15)
    at.query_params["theme"] = "dark"
    at.run()
    assert not at.exception
    assert at.session_state["theme"] == "dark"
