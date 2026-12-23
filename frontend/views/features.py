"""Features page describing the real implemented platform capabilities."""
import streamlit as st
from frontend.components.ui_kit import render_breadcrumb, render_page_header


FEATURES = [
    ("Real-Time Face Recognition", "512-dimensional ArcFace embeddings matched via cosine similarity with configurable threshold and strict unknown-face rejection."),
    ("Mandatory Leave / Stay Workflow", "First scan marks Check-In with server timestamp. Second scan always prompts 'Are you leaving now?' with LEAVE and STAY actions."),
    ("5-Pose Biometric Enrollment", "Guided Front, Left, Right, Up, and Down live scanning with blur, lighting, multi-face, duplicate face detection, and explicit consent."),
    ("Encrypted Biometric Templates", "Embeddings are encrypted at rest using Fernet (AES + HMAC). Temporary enrollment frames are processed in memory and never saved permanently."),
    ("Company-Only Authorized Scanner", "Face scanner is strictly isolated to authenticated Company Admin and Admin sessions, verifying company membership before recording attendance."),
    ("Six-Role RBAC Hierarchy", "Supports Guest, User, Premium User, Developer, Admin, and Company Admin with strict multi-company tenant isolation."),
    ("Shifts & Midnight Support", "Configurable company shifts, grace periods, late arrivals, early departures, and midnight-crossing shift date resolution."),
    ("Leave Requests & Credit Points", "Employees submit leave requests via Dashboard; Company Admins and Admins approve or reject and optionally credit attendance points."),
    ("PDF & Excel Reporting", "Download daily, monthly, and company attendance reports in PDF (fpdf2) and Excel (.xlsx) formats directly from the dashboard."),
    ("Enterprise Security & Tamper-Evident Audits", "Argon2id password hashing, Company Admin face-verified dashboard guard, rotating refresh tokens, inactivity timeout, and HMAC-chained audit logs."),
]


def render_features_page() -> None:
    render_breadcrumb("Home", "Features")
    render_page_header(
        "System Features",
        "Capabilities implemented in the Face AI Attendance System, backed by FastAPI, MySQL, and real-time computer vision.",
        badge="PLATFORM CAPABILITIES",
    )

    cols = st.columns(2, gap="medium")
    for idx, (title, desc) in enumerate(FEATURES):
        with cols[idx % 2]:
            st.markdown(
                f"""
                <div class="fa-card" style="min-height:124px;">
                  <div class="fa-card-title fa-card-accent">{title}</div>
                  <p class="fa-card-text">{desc}</p>
                </div>
                """,
                unsafe_allow_html=True,
            )
