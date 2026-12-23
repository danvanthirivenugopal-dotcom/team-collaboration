"""
Login Page strictly matching handwritten Page 2 + 3-Step Face-Verified Password Recovery:
- Dropdown: None / User / Company
- User Login: Email ID, Password, CAPTCHA, Sign In, Forgot Password, Register
- Company Login: Email ID, Password, Company Name (authorized companies), CAPTCHA, Sign In
- Forgot Password: 3-step Registered Email -> Live Face + PAD + Liveness Verification -> Create New Password
"""
import re
import streamlit as st
from frontend.components.live_scanner_component import live_face_scanner
from frontend.components.ui_kit import render_breadcrumb, render_page_header
from frontend.utils.api_client import PUBLIC_API_BASE_URL, ApiError, api_get, api_post
from frontend.utils.theme import get_theme


_COMMON_WEAK = {
    "password", "password1", "password123", "pass@123", "passw0rd", "passw0rd!",
    "admin123", "admin@123", "welcome1", "welcome@1", "qwerty123", "qwerty@123",
    "letmein1!", "changeme1!", "12345678", "123456789", "faceai123", "test@123",
}


def _ensure_captcha() -> dict:
    if "login_captcha" not in st.session_state:
        try:
            st.session_state["login_captcha"] = api_get("/auth/captcha")
        except ApiError as exc:
            st.error(f"CAPTCHA service unavailable: {exc.message}")
            return {}
    return st.session_state["login_captcha"]


def _refresh_captcha() -> None:
    st.session_state.pop("login_captcha", None)


def _clear_recovery_state() -> None:
    for k in (
        "show_forgot",
        "rec_step",
        "rec_email",
        "rec_session_id",
        "rec_challenge",
        "rec_token",
        "rec_scan_nonce",
    ):
        st.session_state.pop(k, None)


def _password_strength_check(pw: str) -> tuple[int, str, list[str]]:
    score = 0
    issues: list[str] = []
    if len(pw) >= 8:
        score += 25
    else:
        issues.append("8+ characters")
    if re.search(r"[A-Z]", pw):
        score += 20
    else:
        issues.append("uppercase letter")
    if re.search(r"[a-z]", pw):
        score += 15
    else:
        issues.append("lowercase letter")
    if re.search(r"\d", pw):
        score += 20
    else:
        issues.append("digit")
    if re.search(r"[^A-Za-z0-9]", pw):
        score += 20
    else:
        issues.append("special character")

    low = pw.lower()
    if low in _COMMON_WEAK or re.sub(r"[^a-z0-9]", "", low) in _COMMON_WEAK:
        issues.append("avoid commonly compromised passwords")
        score = min(score, 35)
    if re.search(r"(.)\1{3,}", low):
        issues.append("avoid 4+ repeated characters")
        score = min(score, 45)
    label = "Weak" if score < 60 else ("Moderate" if score < 100 else "Strong")
    return score, label, issues


def render_login_page() -> None:
    if st.session_state.get("show_forgot"):
        _render_face_recovery_flow()
        return

    render_breadcrumb("Home", "Login")
    render_page_header(
        "Sign In",
        "Authenticate with your Individual or Company account to access your Face AI workspace.",
        badge="SECURE ACCESS",
    )

    _, center, _ = st.columns([0.6, 1.8, 0.6])
    with center:
        if st.session_state.get("recovery_success_banner"):
            st.success(st.session_state.pop("recovery_success_banner"))

        mode = st.selectbox(
            "Select Account Type",
            options=["None", "User", "Company"],
            index=0,
            key="login_account_type_select",
        )

        if mode == "None":
            st.info("Please choose **User** or **Company** from the dropdown above to sign in.")
            c1, c2 = st.columns(2)
            with c1:
                if st.button("Create an Account (Register)", use_container_width=True):
                    st.session_state["page"] = "Register"
                    st.rerun()
            with c2:
                if st.button("Forgot Password?", key="forgot_btn_none", use_container_width=True):
                    _clear_recovery_state()
                    st.session_state["show_forgot"] = True
                    st.session_state["rec_step"] = 1
                    st.rerun()
            return

        captcha = _ensure_captcha()
        company_id = None

        email_label = "Registered Personal Email ID" if mode == "Company" else "Email ID"
        email = st.text_input(email_label, key=f"login_email_{mode}", placeholder="name@example.com")
        password = st.text_input("Password", type="password", key=f"login_password_{mode}")

        if mode == "Company":
            st.caption("Sign in with your personal Company Admin email ID and password. Your company workspace is resolved securely from the database.")

        # CAPTCHA row
        cap_c1, cap_c2 = st.columns([2, 1])
        with cap_c1:
            captcha_answer = st.text_input(
                f"CAPTCHA Verification: **{captcha.get('question', 'Loading...')}**",
                key=f"login_cap_ans_{mode}",
                placeholder="Enter the answer",
            )
        with cap_c2:
            st.markdown("<div style='height:27px;'></div>", unsafe_allow_html=True)
            if st.button("Refresh", key=f"login_cap_ref_{mode}", use_container_width=True):
                _refresh_captcha()
                st.rerun()

        if st.button("Sign In", key=f"btn_sign_in_{mode}", type="primary", use_container_width=True):
            if not email or not password or not captcha_answer:
                st.error("Please fill in Email ID, Password, and CAPTCHA verification.")
            elif not captcha.get("captcha_key"):
                st.error("CAPTCHA not ready. Click Refresh.")
            else:
                payload = {
                    "account_type": "Company" if mode == "Company" else "Individual",
                    "email": email.strip(),
                    "password": password,
                    "company_id": None,
                    "captcha_key": captcha["captcha_key"],
                    "captcha_answer": captcha_answer.strip(),
                }
                try:
                    res = api_post("/auth/login", payload)
                    st.session_state["token"] = res["access_token"]
                    st.session_state["refresh_token"] = res.get("refresh_token")
                    st.session_state["user"] = res["user"]
                    st.session_state.pop("dashboard_auth_token", None)
                    st.session_state.pop("admin_verify_result", None)
                    _refresh_captcha()
                    role = res["user"]["role"]
                    if mode == "Company" and role == "Company_Admin":
                        st.session_state["page"] = "Dashboard"
                    elif role == "Admin":
                        st.session_state["page"] = "Dashboard"
                    elif role == "Guest":
                        st.session_state["page"] = "Home"
                    else:
                        st.session_state["page"] = "UserDashboard"
                    st.rerun()
                except ApiError as exc:
                    _refresh_captcha()
                    st.error(exc.message)

        b1, b2 = st.columns(2)
        with b1:
            if st.button("Forgot Password?", key=f"forgot_btn_{mode}", use_container_width=True):
                _clear_recovery_state()
                st.session_state["show_forgot"] = True
                st.session_state["rec_step"] = 1
                st.rerun()
        with b2:
            if st.button("Register New Account", key=f"reg_btn_{mode}", use_container_width=True):
                st.session_state["page"] = "Register"
                st.rerun()


def _render_face_recovery_flow() -> None:
    render_breadcrumb("Home", "Login", "Forgot Password")
    render_page_header(
        "Forgot Password",
        "Enter your registered email address to recover your account.",
        badge="FACE-VERIFIED RECOVERY",
    )

    _, center, _ = st.columns([0.45, 2.1, 0.45])
    with center:
        step = int(st.session_state.get("rec_step", 1))
        step_titles = {
            1: "Step 1 of 3 — Registered Email Verification",
            2: "Step 2 of 3 — Live Face & Liveness Verification",
            3: "Step 3 of 3 — Create New Password",
        }
        st.progress(step / 3.0, text=step_titles.get(step, "Step 1 of 3"))

        # ==================== STEP 1: REGISTERED EMAIL ====================
        if step == 1:
            st.markdown("### Forgot Password")
            st.caption("Enter your registered email address to recover your account.")
            rec_email = st.text_input(
                "Registered Email Address",
                value=st.session_state.get("rec_email", ""),
                key="rec_email_input",
                placeholder="name@example.com",
            )
            c1, c2 = st.columns(2)
            with c1:
                if st.button("← Back to Sign In", key="rec_back_login_1", use_container_width=True):
                    _clear_recovery_state()
                    st.rerun()
            with c2:
                if st.button("Continue", key="rec_step1_continue", type="primary", use_container_width=True):
                    clean_email = rec_email.strip().lower()
                    if not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", clean_email):
                        st.error("Please enter a valid registered email address.")
                    else:
                        try:
                            res = api_post("/auth/recovery/init", {"email": clean_email})
                            st.session_state["rec_email"] = clean_email
                            st.session_state["rec_session_id"] = res["recovery_session_id"]
                            st.session_state["rec_challenge"] = {
                                "challenge_id": res["challenge_id"],
                                "challenge_type": res["challenge_type"],
                                "axis": res["axis"],
                                "instruction": res["instruction"],
                                "required_frames": res["required_frames"],
                            }
                            st.session_state["rec_scan_nonce"] = st.session_state.get("rec_scan_nonce", 0) + 1
                            st.session_state["rec_step"] = 2
                            st.rerun()
                        except ApiError as exc:
                            st.error(exc.message)

        # ==================== STEP 2: LIVE FACE VERIFICATION ====================
        elif step == 2:
            st.markdown("### Live Face Verification")
            st.caption(
                "Complete the randomized liveness movement in front of your camera to verify that you are the account owner. "
                "No temporary camera frames are permanently saved."
            )

            rec_sid = st.session_state.get("rec_session_id")
            if not rec_sid:
                st.error("Recovery session missing. Please start from Step 1.")
                st.session_state["rec_step"] = 1
                st.rerun()
                return

            comp_val = live_face_scanner(
                mode="recovery",
                api_base_url=PUBLIC_API_BASE_URL,
                theme=get_theme(),
                recovery_session_id=rec_sid,
                initial_challenge=st.session_state.get("rec_challenge"),
                scan_nonce=st.session_state.get("rec_scan_nonce", 1),
                key="recovery_live_face_scanner",
            )
            if isinstance(comp_val, dict) and comp_val.get("event") == "recovery_verified":
                st.session_state["rec_token"] = comp_val.get("recovery_token")
                st.session_state["rec_step"] = 3
                st.rerun()

            with st.expander("Camera Unavailable or Changed Appearance? (Alternative Recovery)"):
                st.caption(
                    "If your camera is unavailable, permission was denied, or your appearance changed significantly, "
                    "submit an administrator-assisted recovery alert. Verification is never weakened or bypassed automatically."
                )
                assist_reason = st.selectbox(
                    "Reason",
                    ["Camera unavailable", "Changed appearance", "Hardware / permission issue"],
                    key="rec_assist_reason",
                )
                if st.button("Request Administrator-Assisted Recovery", key="btn_rec_assist", use_container_width=True):
                    try:
                        ares = api_post(
                            "/auth/recovery/request-assist",
                            {"email": st.session_state.get("rec_email", ""), "reason": assist_reason},
                        )
                        st.success(ares.get("message"))
                    except ApiError as exc:
                        st.error(exc.message)

            b1, b2 = st.columns(2)
            with b1:
                if st.button("← Back to Step 1", key="rec_back_step1", use_container_width=True):
                    st.session_state["rec_step"] = 1
                    st.rerun()
            with b2:
                if st.button("Cancel Recovery", key="rec_cancel_2", use_container_width=True):
                    _clear_recovery_state()
                    st.rerun()

        # ==================== STEP 3: CREATE NEW PASSWORD ====================
        elif step == 3:
            st.markdown("### Create New Password")
            st.caption("Face identity verified. Set a strong new password for your account.")

            show_pw = st.checkbox("Show passwords", value=False, key="rec_show_pw")
            pw_type = "default" if show_pw else "password"
            new_pw = st.text_input("New Password", type=pw_type, key="rec_new_pw")
            conf_pw = st.text_input("Confirm New Password", type=pw_type, key="rec_conf_pw")

            if new_pw:
                score, label, issues = _password_strength_check(new_pw)
                st.progress(score / 100.0, text=f"Password Strength: {label} ({score}%)")
                if issues:
                    st.caption("Requirements remaining: " + ", ".join(issues))

            c1, c2 = st.columns(2)
            with c1:
                if st.button("Cancel", key="rec_cancel_3", use_container_width=True):
                    _clear_recovery_state()
                    st.rerun()
            with c2:
                if st.button("Reset Password", key="rec_submit_pw", type="primary", use_container_width=True):
                    if not new_pw or new_pw != conf_pw:
                        st.error("New Password and Confirm New Password must match.")
                    else:
                        ok_score, _, issues = _password_strength_check(new_pw)
                        if issues:
                            st.error("Weak password: " + ", ".join(issues) + ".")
                        else:
                            try:
                                res = api_post(
                                    "/auth/recovery/reset-password",
                                    {
                                        "recovery_session_id": st.session_state.get("rec_session_id", ""),
                                        "recovery_token": st.session_state.get("rec_token", ""),
                                        "new_password": new_pw,
                                        "confirm_password": conf_pw,
                                    },
                                )
                                _clear_recovery_state()
                                st.session_state["recovery_success_banner"] = res.get(
                                    "message", "Your password has been reset successfully."
                                )
                                st.session_state["page"] = "Login"
                                st.rerun()
                            except ApiError as exc:
                                st.error(exc.message)
