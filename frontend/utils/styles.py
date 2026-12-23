"""Centralized responsive SaaS CSS, typography, animations & Light/Dark theme system."""
import textwrap
import streamlit as st
from frontend.utils.theme import get_theme


def inject_global_css() -> None:
    t = get_theme()
    is_dark = t["name"] == "dark"
    btn_primary_fg = "#0B1120" if is_dark else "#FFFFFF"

    css_body = textwrap.dedent(
        f"""
        @import url('https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700&family=Plus+Jakarta+Sans:wght@600;700;800&display=swap');
        :root {{
            --fa-primary: {t['primary']};
            --fa-primary-hover: {t['primary_hover']};
            --fa-light-blue: {t['light_blue']};
            --fa-success: {t['success']};
            --fa-success-bg: {t['success_bg']};
            --fa-success-border: {t['success_border']};
            --fa-error: {t['error']};
            --fa-error-bg: {t['error_bg']};
            --fa-error-border: {t['error_border']};
            --fa-warning: {t['warning']};
            --fa-bg-main: {t['bg_main']};
            --fa-bg-secondary: {t['bg_secondary']};
            --fa-bg-card: {t['bg_card']};
            --fa-bg-elevated: {t['bg_elevated']};
            --fa-bg-badge: {t['bg_badge']};
            --fa-border-badge: {t['border_badge']};
            --fa-text-primary: {t['text_primary']};
            --fa-text-secondary: {t['text_secondary']};
            --fa-text-muted: {t['text_muted']};
            --fa-border: {t['border']};
            --fa-shadow: {t['shadow']};
            --fa-shadow-hover: {t.get('shadow_hover', t['shadow'])};
            --fa-shadow-fab: {t['shadow_fab']};
            --fa-scanner-bg: {t['scanner_bg']};
            --fa-scanner-text: {t['scanner_text']};
            --fa-decision_bg: {t['decision_bg']};
            --fa-decision-bg: {t['decision_bg']};
            --fa-hero-glow: {t.get('hero_glow', 'none')};
            --fa-font-heading: 'Plus Jakarta Sans', 'Inter', 'Segoe UI', system-ui, -apple-system, sans-serif;
            --fa-font-body: 'Inter', 'Segoe UI', system-ui, -apple-system, sans-serif;
        }}

        @keyframes faFadeUp {{
            from {{ opacity: 0; transform: translateY(8px); }}
            to {{ opacity: 1; transform: translateY(0); }}
        }}

        /* Global Reset & Smooth Theme Transitions */
        html, body, .stApp, [data-testid="stAppViewContainer"] {{
            background-color: var(--fa-bg-secondary) !important;
            color: var(--fa-text-primary) !important;
            font-family: var(--fa-font-body);
            line-height: 1.55;
            -webkit-font-smoothing: antialiased;
            transition: background-color 0.22s ease, color 0.22s ease;
            overflow-x: hidden;
        }}
        [data-testid="stHeader"] {{
            background: transparent !important;
            height: 0.5rem;
        }}
        #MainMenu, footer {{ visibility: hidden; }}

        .block-container {{
            max-width: 1280px;
            padding: 1rem 1.35rem 6.2rem 1.35rem !important;
        }}

        /* Sidebar theming */
        [data-testid="stSidebar"] {{
            background-color: var(--fa-bg-main) !important;
            border-right: 1px solid var(--fa-border) !important;
        }}
        [data-testid="stSidebar"] * {{
            color: var(--fa-text-primary);
            font-family: var(--fa-font-body);
        }}

        /* Typography Hierarchy */
        h1, h2, h3, h4, h5, h6 {{
            font-family: var(--fa-font-heading) !important;
            letter-spacing: -0.02em;
            line-height: 1.24;
            color: inherit;
        }}
        p, label, span, div, li {{
            color: inherit;
        }}
        .stMarkdown h1, .stMarkdown h2, .stMarkdown h3, .stMarkdown h4 {{
            color: var(--fa-text-primary) !important;
            font-family: var(--fa-font-heading) !important;
        }}
        .stMarkdown h2 {{ font-size: clamp(22px, 2.4vw, 28px); font-weight: 800; }}
        .stMarkdown h3 {{ font-size: clamp(18px, 1.9vw, 22px); font-weight: 700; }}
        .stMarkdown h4 {{ font-size: 16px; font-weight: 700; margin-top: 0.6rem; }}
        .stCaption, [data-testid="stCaptionContainer"] {{
            color: var(--fa-text-secondary) !important;
            font-size: 13px !important;
            line-height: 1.5 !important;
        }}

        /* Form Labels & Inputs */
        [data-testid="stWidgetLabel"] label,
        [data-testid="stWidgetLabel"] p {{
            font-size: 13.5px !important;
            font-weight: 600 !important;
            color: var(--fa-text-primary) !important;
        }}
        .stTextInput input,
        .stTextArea textarea,
        .stNumberInput input,
        .stDateInput input,
        .stTimeInput input {{
            background-color: var(--fa-bg-card) !important;
            color: var(--fa-text-primary) !important;
            border: 1px solid var(--fa-border) !important;
            border-radius: 10px !important;
            font-family: var(--fa-font-body) !important;
            font-size: 14px !important;
            transition: border-color 0.16s ease, box-shadow 0.16s ease;
        }}
        .stTextInput input:focus,
        .stTextArea textarea:focus,
        .stNumberInput input:focus {{
            border-color: var(--fa-primary) !important;
            box-shadow: 0 0 0 3px rgba(37, 99, 235, 0.14) !important;
        }}
        .stTextInput input::placeholder,
        .stTextArea textarea::placeholder {{
            color: var(--fa-text-muted) !important;
        }}
        [data-baseweb="select"] > div {{
            background-color: var(--fa-bg-card) !important;
            color: var(--fa-text-primary) !important;
            border: 1px solid var(--fa-border) !important;
            border-radius: 10px !important;
        }}
        [data-baseweb="popover"],
        [data-baseweb="menu"],
        ul[role="listbox"] {{
            background-color: var(--fa-bg-card) !important;
            color: var(--fa-text-primary) !important;
            border: 1px solid var(--fa-border) !important;
            border-radius: 12px !important;
            box-shadow: var(--fa-shadow-hover) !important;
        }}
        ul[role="listbox"] li:hover,
        [data-baseweb="menu"] li:hover {{
            background-color: var(--fa-bg-badge) !important;
        }}

        /* Radio, Checkbox & Alerts */
        [data-testid="stRadio"] label,
        [data-testid="stCheckbox"] label {{
            color: var(--fa-text-primary) !important;
        }}
        [data-testid="stAlert"] {{
            border-radius: 12px !important;
            border-width: 1px !important;
        }}

        /* Expanders, Tabs, Metrics, Tables, Forms */
        [data-testid="stExpander"] {{
            background-color: var(--fa-bg-card) !important;
            border: 1px solid var(--fa-border) !important;
            border-radius: 14px !important;
            box-shadow: var(--fa-shadow);
            transition: border-color 0.18s ease;
        }}
        [data-testid="stMetric"] {{
            background-color: var(--fa-bg-card) !important;
            border: 1px solid var(--fa-border) !important;
            border-radius: 14px !important;
            padding: 16px 18px !important;
            box-shadow: var(--fa-shadow);
            animation: faFadeUp 0.24s ease-out both;
            transition: transform 0.18s ease, box-shadow 0.18s ease, border-color 0.18s ease;
        }}
        [data-testid="stMetric"]:hover {{
            transform: translateY(-2px);
            box-shadow: var(--fa-shadow-hover);
            border-color: var(--fa-light-blue) !important;
        }}
        [data-testid="stMetricLabel"] {{
            color: var(--fa-text-secondary) !important;
            font-weight: 600 !important;
            font-size: 12.5px !important;
        }}
        [data-testid="stMetricValue"] {{
            color: var(--fa-text-primary) !important;
            font-family: var(--fa-font-heading) !important;
            font-variant-numeric: tabular-nums;
            font-weight: 800 !important;
        }}
        [data-baseweb="tab-list"] {{
            gap: 6px;
            border-bottom: 1px solid var(--fa-border) !important;
            flex-wrap: wrap;
            margin-bottom: 10px;
        }}
        [data-baseweb="tab"] {{
            color: var(--fa-text-secondary) !important;
            border-radius: 10px 10px 0 0 !important;
            padding: 9px 15px !important;
            font-weight: 600 !important;
            font-size: 13.5px !important;
            transition: color 0.15s ease, background-color 0.15s ease;
        }}
        [data-baseweb="tab"]:hover {{
            color: var(--fa-text-primary) !important;
            background-color: var(--fa-bg-elevated) !important;
        }}
        [data-baseweb="tab"][aria-selected="true"] {{
            color: var(--fa-primary) !important;
            border-bottom: 2px solid var(--fa-primary) !important;
            font-weight: 700 !important;
        }}
        [data-testid="stDataFrame"],
        [data-testid="stTable"] {{
            border: 1px solid var(--fa-border) !important;
            border-radius: 14px !important;
            overflow-x: auto !important;
            box-shadow: var(--fa-shadow);
        }}
        [data-testid="stForm"] {{
            background-color: var(--fa-bg-card) !important;
            border: 1px solid var(--fa-border) !important;
            border-radius: 16px !important;
            padding: 22px !important;
            box-shadow: var(--fa-shadow);
        }}

        /* Buttons */
        .stButton > button,
        .stDownloadButton > button,
        .stFormSubmitButton > button,
        [data-testid="stPopover"] > button {{
            border-radius: 10px !important;
            font-family: var(--fa-font-body) !important;
            font-weight: 600 !important;
            font-size: 13.5px !important;
            min-height: 42px;
            border: 1px solid var(--fa-border) !important;
            background-color: var(--fa-bg-card) !important;
            color: var(--fa-text-primary) !important;
            transition: background-color 0.16s ease, border-color 0.16s ease, transform 0.12s ease, box-shadow 0.16s ease;
        }}
        .stButton > button:hover,
        .stDownloadButton > button:hover,
        .stFormSubmitButton > button:hover,
        [data-testid="stPopover"] > button:hover {{
            border-color: var(--fa-primary) !important;
            color: var(--fa-primary) !important;
            transform: translateY(-1px);
            box-shadow: 0 4px 12px rgba(37, 99, 235, 0.12);
        }}
        .stButton > button[kind="primary"],
        .stFormSubmitButton > button[kind="primary"] {{
            background-color: var(--fa-primary) !important;
            border-color: var(--fa-primary) !important;
            color: {btn_primary_fg} !important;
            box-shadow: 0 2px 10px rgba(37, 99, 235, 0.24);
        }}
        .stButton > button[kind="primary"]:hover,
        .stFormSubmitButton > button[kind="primary"]:hover {{
            background-color: var(--fa-primary-hover) !important;
            border-color: var(--fa-primary-hover) !important;
            color: {btn_primary_fg} !important;
            box-shadow: 0 6px 16px rgba(37, 99, 235, 0.30);
        }}

        /* Accessible Keyboard Focus Rings */
        button:focus-visible,
        a:focus-visible,
        input:focus-visible,
        textarea:focus-visible,
        select:focus-visible {{
            outline: 3px solid var(--fa-primary) !important;
            outline-offset: 2px !important;
        }}

        /* Navbar (Real Streamlit st.container(key=...) targets) */
        div[class*="st-key-fa_nav_desktop"],
        div[class*="st-key-fa_nav_mobile"] {{
            background: var(--fa-bg-card);
            border: 1px solid var(--fa-border);
            border-radius: 14px;
            padding: 10px 16px;
            margin-bottom: 14px;
            box-shadow: var(--fa-shadow);
        }}
        div[class*="st-key-fa_nav_desktop"] {{ display: block; }}
        div[class*="st-key-fa_nav_mobile"] {{ display: none !important; }}
        @media (max-width: 960px) {{
            div[class*="st-key-fa_nav_desktop"] {{ display: none !important; }}
            div[class*="st-key-fa_nav_mobile"] {{ display: block !important; }}
        }}
        .nav-brand {{
            display: flex;
            align-items: center;
            gap: 10px;
            padding: 3px 0;
        }}
        .nav-brand-dot {{
            width: 36px;
            height: 36px;
            min-width: 36px;
            border-radius: 50%;
            background: linear-gradient(135deg, #2563EB, #60A5FA);
            color: #FFFFFF !important;
            font-family: var(--fa-font-heading);
            font-weight: 800;
            font-size: 13px;
            display: inline-flex;
            align-items: center;
            justify-content: center;
            box-shadow: 0 2px 8px rgba(37, 99, 235, 0.28);
        }}
        .nav-brand-text {{
            font-family: var(--fa-font-heading);
            font-size: 18px;
            font-weight: 800;
            color: var(--fa-text-primary);
            line-height: 1.1;
            letter-spacing: -0.02em;
        }}
        .nav-brand-sub {{
            font-size: 11px;
            color: var(--fa-text-secondary);
            font-weight: 500;
            letter-spacing: 0.2px;
            max-width: 210px;
            white-space: nowrap;
            overflow: hidden;
            text-overflow: ellipsis;
        }}

        /* Responsive Navbar Visibility via CSS Media Queries */
        .fa-nav-desktop {{ display: block; }}
        .fa-nav-mobile {{ display: none; }}
        @media (max-width: 960px) {{
            .fa-nav-desktop {{ display: none !important; }}
            .fa-nav-mobile {{ display: block !important; }}
        }}

        /* Breadcrumb & Page Header */
        .fa-breadcrumb {{
            display: flex;
            align-items: center;
            gap: 8px;
            flex-wrap: wrap;
            font-size: 12.5px;
            font-weight: 600;
            color: var(--fa-text-secondary);
            margin: 0 0 12px 2px;
        }}
        .fa-breadcrumb-sep {{ opacity: 0.55; }}
        .fa-breadcrumb-cur {{ color: var(--fa-primary); font-weight: 700; }}

        .fa-page-header {{
            background: var(--fa-bg-card);
            background-image: var(--fa-hero-glow);
            border: 1px solid var(--fa-border);
            border-radius: 18px;
            padding: 26px 28px;
            margin-bottom: 18px;
            text-align: center;
            box-shadow: var(--fa-shadow);
            animation: faFadeUp 0.26s ease-out both;
        }}
        .fa-page-header h2 {{
            margin: 0;
            font-family: var(--fa-font-heading);
            font-size: clamp(24px, 3vw, 30px);
            font-weight: 800;
            color: var(--fa-text-primary);
        }}
        .fa-page-header p {{
            margin: 8px auto 0 auto;
            max-width: 680px;
            font-size: 14.5px;
            color: var(--fa-text-secondary);
            line-height: 1.6;
        }}

        /* Hero Section (Home Page) */
        .hero-card {{
            background: var(--fa-bg-card);
            background-image: var(--fa-hero-glow);
            border: 1px solid var(--fa-border);
            border-radius: 20px;
            padding: 36px 40px;
            margin-bottom: 22px;
            display: flex;
            align-items: center;
            justify-content: space-between;
            gap: 28px;
            box-shadow: var(--fa-shadow);
            flex-wrap: wrap;
            animation: faFadeUp 0.28s ease-out both;
        }}
        .hero-title {{
            font-family: var(--fa-font-heading);
            font-size: clamp(26px, 3.6vw, 38px);
            font-weight: 800;
            color: var(--fa-text-primary);
            letter-spacing: -0.03em;
            margin: 0 0 12px 0;
            line-height: 1.15;
        }}
        .hero-desc {{
            font-size: clamp(15px, 1.6vw, 17px);
            color: var(--fa-text-secondary);
            line-height: 1.65;
            max-width: 580px;
            margin: 0;
        }}
        .hero-badge {{
            display: inline-block;
            background: var(--fa-bg-badge);
            color: var(--fa-primary);
            border: 1px solid var(--fa-border-badge);
            padding: 5px 12px;
            border-radius: 999px;
            font-size: 11.5px;
            font-weight: 700;
            margin-bottom: 14px;
            letter-spacing: 0.45px;
        }}
        .hero-logo-img {{
            width: clamp(110px, 15vw, 156px);
            height: clamp(110px, 15vw, 156px);
            border-radius: 50%;
            box-shadow: 0 10px 26px rgba(37, 99, 235, 0.22);
            transition: transform 0.22s ease;
        }}
        .hero-logo-img:hover {{
            transform: scale(1.03);
        }}

        /* Cards & Stat Cards */
        .fa-card {{
            background: var(--fa-bg-card);
            border: 1px solid var(--fa-border);
            border-radius: 16px;
            padding: 22px 24px;
            margin-bottom: 16px;
            box-shadow: var(--fa-shadow);
            animation: faFadeUp 0.26s ease-out both;
            transition: transform 0.18s ease, box-shadow 0.18s ease, border-color 0.18s ease;
        }}
        .fa-card:hover {{
            box-shadow: var(--fa-shadow-hover);
            border-color: var(--fa-border-badge);
        }}
        .fa-card-title {{
            font-family: var(--fa-font-heading);
            font-size: 17px;
            font-weight: 700;
            color: var(--fa-text-primary);
            margin-bottom: 8px;
        }}
        .fa-card-accent {{
            color: var(--fa-primary);
        }}
        .fa-card-text {{
            font-size: 14px;
            color: var(--fa-text-secondary);
            line-height: 1.65;
            margin: 0;
        }}
        .fa-divider {{
            border: none;
            border-top: 1px solid var(--fa-border);
            margin: 16px 0;
        }}

        .stat-card {{
            background: var(--fa-bg-card);
            border: 1px solid var(--fa-border);
            border-radius: 16px;
            padding: 20px 22px;
            text-align: left;
            margin-bottom: 14px;
            box-shadow: var(--fa-shadow);
            animation: faFadeUp 0.26s ease-out both;
            transition: transform 0.18s ease, box-shadow 0.18s ease;
        }}
        .stat-card:hover {{
            transform: translateY(-2px);
            box-shadow: var(--fa-shadow-hover);
        }}
        .stat-label {{
            font-size: 11.5px;
            font-weight: 700;
            color: var(--fa-text-secondary);
            text-transform: uppercase;
            letter-spacing: 0.6px;
            margin-bottom: 6px;
        }}
        .stat-value {{
            font-family: var(--fa-font-heading);
            font-variant-numeric: tabular-nums;
            font-size: clamp(24px, 3vw, 32px);
            font-weight: 800;
            color: var(--fa-text-primary);
            line-height: 1.15;
        }}
        .stat-sub {{
            font-size: 12.5px;
            color: var(--fa-text-secondary);
            margin-top: 6px;
        }}
        .stat-blue {{ border-left: 5px solid var(--fa-primary); }}
        .stat-light {{ border-left: 5px solid var(--fa-light-blue); }}
        .stat-green {{ border-left: 5px solid var(--fa-success); }}
        .stat-red {{ border-left: 5px solid var(--fa-error); }}

        /* Empty States & Mini Analytics Bars */
        .fa-empty {{
            background: var(--fa-bg-card);
            border: 1px dashed var(--fa-border);
            border-radius: 14px;
            padding: 24px 18px;
            text-align: center;
            color: var(--fa-text-secondary);
            margin: 8px 0 16px 0;
        }}
        .fa-empty-title {{
            font-family: var(--fa-font-heading);
            font-size: 15px;
            font-weight: 700;
            color: var(--fa-text-primary);
            margin-bottom: 4px;
        }}
        .fa-bar-row {{
            margin-bottom: 10px;
        }}
        .fa-bar-meta {{
            display: flex;
            justify-content: space-between;
            font-size: 12.5px;
            font-weight: 600;
            color: var(--fa-text-primary);
            margin-bottom: 4px;
        }}
        .fa-bar-track {{
            width: 100%;
            height: 8px;
            border-radius: 999px;
            background: var(--fa-bg-elevated);
            overflow: hidden;
            border: 1px solid var(--fa-border);
        }}
        .fa-bar-fill {{
            height: 100%;
            border-radius: 999px;
            transition: width 0.35s ease;
        }}

        /* Responsive Face Scanner Container */
        .scanner-box-stopped {{
            background: var(--fa-bg-card);
            border: 2px dashed var(--fa-border);
            border-radius: 16px;
            padding: 36px 20px;
            color: var(--fa-text-secondary);
            text-align: center;
            margin-bottom: 12px;
        }}

        /* Decision Dialog Card */
        .decision-card {{
            background: var(--fa-decision-bg);
            border: 2px solid var(--fa-primary);
            border-radius: 16px;
            padding: 20px 24px;
            margin: 14px 0;
            box-shadow: var(--fa-shadow-hover);
            animation: faFadeUp 0.22s ease-out both;
        }}
        .decision-title {{
            font-family: var(--fa-font-heading);
            font-size: 18px;
            font-weight: 800;
            color: var(--fa-text-primary);
        }}
        .decision-sub {{
            font-size: 14px;
            color: var(--fa-text-secondary);
            margin-top: 6px;
        }}

        /* Status Pills */
        .pill {{
            display: inline-block;
            padding: 3px 10px;
            border-radius: 999px;
            font-size: 12px;
            font-weight: 600;
        }}
        .pill-green {{ background: var(--fa-success-bg); color: var(--fa-success); border: 1px solid var(--fa-success-border); }}
        .pill-blue {{ background: var(--fa-bg-badge); color: var(--fa-primary); border: 1px solid var(--fa-border-badge); }}
        .pill-red {{ background: var(--fa-error-bg); color: var(--fa-error); border: 1px solid var(--fa-error-border); }}
        .pill-grey {{ background: var(--fa-bg-elevated); color: var(--fa-text-secondary); border: 1px solid var(--fa-border); }}

        /* Digital ID Card */
        .id-card {{
            background: linear-gradient(135deg, #0F172A 0%, #1E3A8A 65%, #2563EB 100%);
            color: #FFFFFF !important;
            border-radius: 18px;
            padding: 24px 26px;
            box-shadow: 0 10px 26px rgba(15, 23, 42, 0.24);
            margin-bottom: 18px;
            animation: faFadeUp 0.26s ease-out both;
        }}
        .id-card * {{ color: #FFFFFF; }}
        .id-avatar {{
            width: 68px;
            height: 68px;
            min-width: 68px;
            border-radius: 50%;
            background: rgba(255,255,255,0.18);
            border: 2px solid rgba(255,255,255,0.75);
            display: flex;
            align-items: center;
            justify-content: center;
            font-family: var(--fa-font-heading);
            font-size: 26px;
            font-weight: 800;
        }}
        .id-avatar-img {{
            width: 68px;
            height: 68px;
            min-width: 68px;
            border-radius: 50%;
            object-fit: cover;
            object-position: center;
            background: rgba(255,255,255,0.18);
            border: 2px solid rgba(255,255,255,0.85);
            display: block;
        }}

        /* Company-Authenticated Team Role Cards (Right-Aligned Member Photos) */
        .team-role-body {{
            display: flex;
            justify-content: space-between;
            align-items: flex-start;
            gap: 16px;
            flex-wrap: wrap;
        }}
        .team-role-info {{
            flex: 1 1 220px;
            min-width: 0;
        }}
        .team-role-members {{
            flex: 0 1 240px;
            display: flex;
            flex-direction: column;
            gap: 8px;
            align-items: flex-end;
        }}
        .team-member-chip {{
            display: flex;
            align-items: center;
            gap: 10px;
            background: var(--fa-bg-elevated);
            border: 1px solid var(--fa-border);
            border-radius: 12px;
            padding: 6px 10px;
            max-width: 100%;
            width: 100%;
            box-sizing: border-box;
        }}
        .team-member-photo {{
            width: 44px;
            height: 44px;
            min-width: 44px;
            border-radius: 50%;
            object-fit: cover;
            object-position: center;
            border: 2px solid var(--fa-primary);
            display: block;
            background: var(--fa-bg-badge);
        }}
        .team-member-initials {{
            width: 44px;
            height: 44px;
            min-width: 44px;
            border-radius: 50%;
            background: var(--fa-bg-badge);
            color: var(--fa-primary);
            border: 2px solid var(--fa-border-badge);
            display: inline-flex;
            align-items: center;
            justify-content: center;
            font-family: var(--fa-font-heading);
            font-weight: 800;
            font-size: 14px;
        }}
        .team-member-meta {{
            min-width: 0;
            flex: 1 1 auto;
        }}
        .team-member-name {{
            font-size: 13px;
            font-weight: 700;
            color: var(--fa-text-primary);
            white-space: nowrap;
            overflow: hidden;
            text-overflow: ellipsis;
        }}
        .team-member-sub {{
            font-size: 11px;
            color: var(--fa-text-secondary);
            white-space: nowrap;
            overflow: hidden;
            text-overflow: ellipsis;
        }}
        .team-member-placeholder {{
            font-size: 11.5px;
            color: var(--fa-text-secondary);
            border: 1px dashed var(--fa-border);
            border-radius: 10px;
            padding: 8px 12px;
            text-align: center;
            background: var(--fa-bg-elevated);
        }}
        @media (max-width: 640px) {{
            .team-role-members {{
                flex: 1 1 100%;
                align-items: stretch;
            }}
        }}

        /* Footer */
        .fa-footer {{
            text-align: center;
            color: var(--fa-text-secondary);
            font-size: 12px;
            margin-top: 36px;
            padding: 18px 12px 52px 12px;
            border-top: 1px solid var(--fa-border);
        }}

        /* Hidden Streamlit Theme Bridge Button (triggered by Floating Theme FAB) */
        div[class*="st-key-fa_hidden_theme_trigger"] {{
            position: fixed !important;
            left: -9999px !important;
            width: 1px !important;
            height: 1px !important;
            overflow: hidden !important;
            opacity: 0 !important;
            pointer-events: none !important;
        }}

        /* ==================== RESPONSIVE BREAKPOINTS ==================== */
        @media (min-width: 1441px) {{
            .block-container {{ max-width: 1360px; }}
        }}
        @media (max-width: 1440px) and (min-width: 1025px) {{
            .block-container {{ max-width: 1200px; }}
        }}
        @media (max-width: 1024px) {{
            .block-container {{ padding: 0.9rem 1rem 6.2rem 1rem !important; }}
            .hero-card {{ padding: 26px 28px; }}
        }}
        @media (max-width: 767px) {{
            .block-container {{ padding: 0.75rem 0.85rem 6.6rem 0.85rem !important; }}
            .hero-card {{ padding: 22px 18px; justify-content: center; text-align: center; }}
            .fa-card, .stat-card {{ padding: 16px 18px; }}
            .fa-page-header {{ padding: 20px 16px; }}
            .stButton > button {{ min-height: 46px; }}
            input, textarea, select {{ font-size: 16px !important; }}
        }}
        @media (max-width: 480px) {{
            .block-container {{ padding: 0.6rem 0.65rem 6.8rem 0.65rem !important; }}
            .nav-wrapper {{ padding: 6px 10px; }}
            .hero-card {{ padding: 18px 14px; border-radius: 16px; }}
            .decision-card {{ padding: 16px; }}
        }}

        /* Reduced Motion Accessibility */
        @media (prefers-reduced-motion: reduce) {{
            *, *::before, *::after {{
                transition: none !important;
                animation: none !important;
                scroll-behavior: auto !important;
            }}
        }}
        """
    )
    compact_css = "\n".join(line.strip() for line in css_body.splitlines() if line.strip())
    st.markdown(f"<style>\n{compact_css}\n</style>", unsafe_allow_html=True)
