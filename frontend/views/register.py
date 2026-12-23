"""
Registration Module — Company Registration & User Registration:
- Common selection page: Company Registration | User Registration
- Company Registration:
  Step 1: Company Information (name, address, official email, contact number)
  Step 2: First Company Admin Information (full name, personal email, phone number)
  Step 3: Live 5-Pose Face Enrollment (front, left, right, up, down)
  Step 4: Password Setup & Submit Pending Company Registration
  Step 5: Company & Applicant Verification -> Activate Company & Assign Company_Admin
- User Registration:
  Step 1: Search & select existing active/verified company (company_id required)
  Step 2: Personal Information
  Step 3: Live 5-Pose Face Enrollment
  Step 4: Password Setup & Submit Pending Approval -> Approved as Guest
"""
import re
import streamlit as st
from frontend.components.live_scanner_component import live_face_scanner
from frontend.components.ui_kit import render_breadcrumb, render_page_header
from frontend.utils.api_client import PUBLIC_API_BASE_URL, ApiError, api_get, api_post
from frontend.utils.theme import get_theme


def _password_strength(pw: str) -> tuple[int, str, list[str]]:
    score = 0
    issues = []
    if len(pw) >= 8:
        score += 25
    else:
        issues.append("8+ chars")
    if re.search(r"[A-Z]", pw):
        score += 20
    else:
        issues.append("uppercase")
    if re.search(r"[a-z]", pw):
        score += 15
    else:
        issues.append("lowercase")
    if re.search(r"\d", pw):
        score += 20
    else:
        issues.append("digit")
    if re.search(r"[^A-Za-z0-9]", pw):
        score += 20
    else:
        issues.append("symbol")
    label = "Weak" if score < 60 else ("Moderate" if score < 100 else "Strong")
    return score, label, issues


def _render_face_enrollment_step(back_step: int, next_step: int) -> None:
    st.markdown("### Live 5-Pose Face Enrollment")
    st.caption(
        "Follow the five guided head positions automatically (Front, Left, Right, Up, Down). "
        "Temporary frames stay in memory only; encrypted 512-D embeddings are generated after quality & duplicate checks."
    )

    consent = st.checkbox(
        "I explicitly consent to biometric face processing for attendance and identity verification.",
        value=st.session_state.get("reg_bio_consent", False),
        key="reg_bio_consent",
    )
    st.checkbox(
        "Also save my front-facing scan as my initial profile photo (Digital ID Card & Company Team page; editable anytime).",
        value=st.session_state.get("reg_profile_photo_consent", True),
        key="reg_profile_photo_consent",
    )

    if not consent:
        st.info("Confirm biometric consent above to begin live 5-pose face enrollment.")
    else:
        if not st.session_state.get("reg_enrollment_token"):
            try:
                init_res = api_post("/auth/enrollment/init", {})
                st.session_state["reg_enrollment_token"] = init_res["enrollment_token"]
                st.session_state["reg_enroll_nonce"] = st.session_state.get("reg_enroll_nonce", 0) + 1
            except ApiError as exc:
                st.error(f"Could not start live face enrollment: {exc.message}")

        if st.session_state.get("reg_enrollment_done"):
            st.success("Face enrollment completed successfully.")
            if st.button("Re-scan 5 Face Positions", key="btn_rescan_enroll"):
                st.session_state.pop("reg_enrollment_token", None)
                st.session_state.pop("reg_enrollment_done", None)
                st.rerun()
        elif st.session_state.get("reg_enrollment_token"):
            comp_val = live_face_scanner(
                mode="enroll",
                api_base_url=PUBLIC_API_BASE_URL,
                theme=get_theme(),
                enrollment_token=st.session_state["reg_enrollment_token"],
                scan_nonce=st.session_state.get("reg_enroll_nonce", 1),
                key="reg_live_scanner",
            )
            if isinstance(comp_val, dict) and comp_val.get("event") == "enroll_complete":
                st.session_state["reg_enrollment_done"] = True
                st.rerun()

    b1, b2 = st.columns(2)
    with b1:
        if st.button("← Back Step", key="btn_enroll_back", use_container_width=True):
            st.session_state["reg_step"] = back_step
            st.rerun()
    with b2:
        if st.button("Next Step →", key="btn_enroll_next", type="primary", use_container_width=True):
            if not consent:
                st.error("Please confirm biometric consent.")
            elif not st.session_state.get("reg_enrollment_done") or not st.session_state.get("reg_enrollment_token"):
                st.error("Incomplete enrollment. Complete all 5 face poses first.")
            else:
                st.session_state["reg_step"] = next_step
                st.rerun()


def render_register_page() -> None:
    render_breadcrumb("Home", "Register")
    render_page_header(
        "Registration Center",
        "Select Company Registration or User Registration with 5-pose biometric enrollment and verification.",
        badge="BIOMETRIC ONBOARDING",
    )

    _, center, _ = st.columns([0.4, 2.2, 0.4])
    with center:
        scanner_guest = bool(st.session_state.get("guest_reg_from_scanner"))
        if scanner_guest:
            sc_cname = st.session_state.get("guest_reg_company_name") or "Authorized Company"
            note_msg = st.session_state.get("guest_reg_notification") or (
                f"Unknown Person detected at **{sc_cname}** attendance scanner. "
                "Complete registration below to associate your enrollment with this company for Admin approval."
            )
            st.warning(f"**Unknown Person Notification:** {note_msg}")
            if st.button("← Return to Attendance Scanner", key="btn_guest_back_scanner"):
                st.session_state.pop("guest_reg_from_scanner", None)
                st.session_state.pop("guest_reg_company_id", None)
                st.session_state.pop("guest_reg_company_name", None)
                st.session_state.pop("guest_reg_notification", None)
                st.session_state["page"] = "Home"
                st.rerun()
            mode = "User"
        else:
            mode_choice = st.selectbox(
                "Registration Type",
                options=["Select Registration Option", "Company Registration", "User Registration"],
                index=0,
                key="reg_mode_select",
            )
            if mode_choice == "Select Registration Option":
                c1, c2 = st.columns(2)
                with c1:
                    st.info("**Company Registration**\nRegister your organization, enroll the first administrator's 5 face poses, and verify to activate Company Admin access.")
                with c2:
                    st.info("**User Registration**\nSelect a verified active company, complete 5-pose enrollment, and await Admin approval as a Guest before promotion.")
                return
            mode = "Company" if mode_choice == "Company Registration" else "User"

        if st.session_state.get("reg_last_mode") != mode:
            st.session_state["reg_last_mode"] = mode
            st.session_state["reg_step"] = 1
            st.session_state["reg_basic"] = {}
            st.session_state.pop("reg_enrollment_token", None)
            st.session_state.pop("reg_enrollment_done", None)
            st.session_state.pop("pending_company_activation", None)

        # ==================== COMPANY REGISTRATION (5-STEP + VERIFICATION) ====================
        if mode == "Company":
            step = st.session_state.get("reg_step", 1)
            st.progress(min(step / 5.0, 1.0), text=f"Company Registration — Step {min(step, 5)} of 5")
            basic = st.session_state.get("reg_basic", {})

            if step == 1:
                st.markdown("### Step 1 — Company Information")
                company_name = st.text_input("Company Name *", value=basic.get("company_name", ""), key="reg_c_name")
                company_address = st.text_input("Company Address *", value=basic.get("company_address", ""), key="reg_c_addr")
                company_email = st.text_input("Official Company Email *", value=basic.get("company_email", ""), key="reg_c_off_email")
                cc1, cc2 = st.columns([1, 2.2])
                with cc1:
                    comp_cc = st.selectbox("Code", ["+91", "+1", "+44", "+61", "+971", "+65"], key="reg_c_comp_cc")
                with cc2:
                    company_phone = st.text_input("Company Contact Number *", value=basic.get("company_phone", ""), key="reg_c_comp_phone")

                if st.button("Next Step: Administrator Info →", type="primary", use_container_width=True, key="btn_comp_step1_next"):
                    if not company_name.strip() or len(company_address.strip()) < 3 or "@" not in company_email or len(company_phone.strip()) < 6:
                        st.error("Please enter valid Company Name, Address, Official Email, and Contact Number.")
                    else:
                        st.session_state["reg_basic"] = {
                            **basic,
                            "company_name": company_name.strip(),
                            "company_address": company_address.strip(),
                            "company_email": company_email.strip().lower(),
                            "company_phone": f"{comp_cc} {company_phone.strip()}".strip(),
                        }
                        st.session_state["reg_step"] = 2
                        st.rerun()

            elif step == 2:
                st.markdown("### Step 2 — First Company Administrator Information")
                st.caption("Use your personal email ID below. This personal email ID and password will authenticate your Company Admin login.")
                contact_name = st.text_input("Administrator Full Name *", value=basic.get("contact_person_name", ""), key="reg_c_person")
                admin_email = st.text_input("Personal Email ID (Login Credential) *", value=basic.get("email", ""), key="reg_c_email")
                pc1, pc2 = st.columns([1, 2.2])
                with pc1:
                    country_code = st.selectbox("Code", ["+91", "+1", "+44", "+61", "+971", "+65"], key="reg_c_cc")
                with pc2:
                    phone = st.text_input("Personal Phone Number *", value=basic.get("phone_number", ""), key="reg_c_phone")

                b1, b2 = st.columns(2)
                if b1.button("← Back Step", key="btn_comp_step2_back", use_container_width=True):
                    st.session_state["reg_step"] = 1
                    st.rerun()
                if b2.button("Next Step: Face Enrollment →", key="btn_comp_step2_next", type="primary", use_container_width=True):
                    if not contact_name.strip() or "@" not in admin_email or len(phone.strip()) < 6:
                        st.error("Please enter Full Name, valid Personal Email ID, and Phone Number.")
                    else:
                        st.session_state["reg_basic"] = {
                            **basic,
                            "contact_person_name": contact_name.strip(),
                            "email": admin_email.strip().lower(),
                            "country_code": country_code,
                            "phone_number": phone.strip(),
                        }
                        st.session_state["reg_step"] = 3
                        st.rerun()

            elif step == 3:
                _render_face_enrollment_step(back_step=2, next_step=4)

            elif step == 4:
                st.markdown("### Step 4 — Password Setup & Submit Pending Registration")
                pw = st.text_input("Password (12+ chars) *", type="password", key="reg_pw")
                cpw = st.text_input("Confirm Password *", type="password", key="reg_cpw")
                if pw:
                    score, label, issues = _password_strength(pw)
                    st.progress(score / 100.0, text=f"Password Strength: {label} ({score}%)")
                    if issues:
                        st.caption("Missing: " + ", ".join(issues))
                terms = st.checkbox("I agree to the Terms & Conditions", key="reg_terms")

                b1, b2 = st.columns(2)
                if b1.button("← Back Step", key="btn_comp_step4_back", use_container_width=True):
                    st.session_state["reg_step"] = 3
                    st.rerun()
                if b2.button("Submit Company Registration", key="btn_comp_submit", type="primary", use_container_width=True):
                    if not pw or pw != cpw:
                        st.error("Password and Confirm Password must match.")
                    elif not terms:
                        st.error("Please agree to the Terms & Conditions.")
                    elif not st.session_state.get("reg_enrollment_token"):
                        st.error("Face enrollment session missing. Return to Step 3 and scan again.")
                    else:
                        payload = {
                            **basic,
                            "password": pw,
                            "confirm_password": cpw,
                            "terms_accepted": terms,
                            "biometric_consent": st.session_state.get("reg_bio_consent", True),
                            "profile_photo_consent": bool(st.session_state.get("reg_profile_photo_consent", True)),
                            "enrollment_token": st.session_state["reg_enrollment_token"],
                            "registration_source": "self",
                        }
                        with st.spinner("Submitting pending company registration..."):
                            try:
                                res = api_post("/auth/register/company", payload, timeout=45)
                                st.session_state["pending_company_activation"] = {
                                    "company_id": res["company_id"],
                                    "company_code": res["company_code"],
                                    "email": basic["email"],
                                    "dev_token": res.get("verification_token") or "",
                                }
                                st.session_state["reg_basic"] = {}
                                st.session_state.pop("reg_enrollment_token", None)
                                st.session_state.pop("reg_enrollment_done", None)
                                st.session_state["reg_step"] = 5
                                st.rerun()
                            except ApiError as exc:
                                st.error(exc.message)

            elif step == 5:
                st.markdown("### Step 5 — Verify Company & Activate Company Admin")
                pending = st.session_state.get("pending_company_activation") or {}
                if not pending:
                    st.success("Company verification and activation completed!")
                    if st.button("Open Company Login →", key="btn_comp_go_login", type="primary"):
                        st.session_state["page"] = "Login"
                        st.rerun()
                    return

                st.info(
                    f"Company Registration **{pending.get('company_code')}** saved as **Pending Verification**. "
                    "Enter the verification token sent to your company/personal email and confirm your password to activate the company and assign your Company Admin role."
                )
                if pending.get("dev_token"):
                    st.caption(f"Local Verification Token (SMTP disabled): `{pending['dev_token']}`")

                v_tok = st.text_input("Verification Token *", value=pending.get("dev_token", ""), key="comp_act_tok")
                v_pw = st.text_input("Confirm Personal Password *", type="password", key="comp_act_pw")
                ac1, ac2 = st.columns(2)
                if ac1.button("Verify & Activate Company", key="btn_comp_verify_activate", type="primary", use_container_width=True):
                    try:
                        act_res = api_post(
                            "/auth/company-registration/verify-activate",
                            {
                                "company_id": int(pending["company_id"]),
                                "email": pending["email"],
                                "verification_token": v_tok.strip(),
                                "password": v_pw,
                            },
                        )
                        st.success(act_res.get("message", "Company activated and Company Admin role assigned!"))
                        st.session_state.pop("pending_company_activation", None)
                        st.session_state["reg_completed_notice"] = True
                    except ApiError as exc:
                        st.error(exc.message)
                if ac2.button("Resend Verification Token", key="btn_comp_resend_tok", use_container_width=True):
                    try:
                        rr = api_post(
                            "/auth/company-registration/resend-token",
                            {"company_id": int(pending["company_id"]), "email": pending["email"]},
                        )
                        if rr.get("verification_token"):
                            pending["dev_token"] = rr["verification_token"]
                            st.session_state["pending_company_activation"] = pending
                        st.info(rr.get("message", "Verification token sent."))
                    except ApiError as exc:
                        st.error(exc.message)

                if st.session_state.get("reg_completed_notice"):
                    if st.button("Sign In to Company Dashboard →", key="btn_comp_done_login", type="primary"):
                        st.session_state.pop("reg_completed_notice", None)
                        st.session_state["page"] = "Login"
                        st.rerun()
            return

        # ==================== USER REGISTRATION (4-STEP) ====================
        step = st.session_state.get("reg_step", 1)
        st.progress(min(step / 4.0, 1.0), text=f"User Registration — Step {min(step, 4)} of 4")
        basic = st.session_state.get("reg_basic", {})

        if step == 1:
            st.markdown("### Step 1 — Select Company & Enter Personal Information")
            if scanner_guest and st.session_state.get("guest_reg_company_id"):
                locked_cid = int(st.session_state["guest_reg_company_id"])
                locked_cname = st.session_state.get("guest_reg_company_name") or f"Company #{locked_cid}"
                st.text_input("Selected Company (Locked by Scanner)", value=locked_cname, disabled=True, key="reg_guest_locked_comp")
                selected_comp_id = locked_cid
            else:
                comp_search = st.text_input("Search Verified Active Companies *", key="reg_comp_search", placeholder="Type company name...")
                try:
                    companies = api_get("/public/companies", params={"search": comp_search} if comp_search else None)
                except ApiError:
                    companies = []
                if not companies:
                    st.warning("No active & verified companies match your search.")
                    selected_comp_id = None
                else:
                    comp_options = {f"{c['company_name']} ({c['company_code']})": c["id"] for c in companies}
                    selected_label = st.selectbox("Select Company *", options=list(comp_options.keys()), key="reg_u_comp")
                    selected_comp_id = comp_options[selected_label]

            full_name = st.text_input("Full Name *", value=basic.get("full_name", ""), key="reg_u_name")
            cc_col, ph_col = st.columns([1, 2.2])
            with cc_col:
                country_code = st.selectbox("Code", ["+91", "+1", "+44", "+61", "+971", "+65"], key="reg_u_cc")
            with ph_col:
                phone = st.text_input("Phone Number *", value=basic.get("phone_number", ""), key="reg_u_phone")
            email = st.text_input("Personal Email ID *", value=basic.get("email", ""), key="reg_u_email")

            if st.button("Next Step: Face Enrollment →", key="btn_usr_step1_next", type="primary", use_container_width=True):
                if not selected_comp_id:
                    st.error("You must select an active, verified company to register.")
                elif not full_name.strip() or len(phone.strip()) < 6 or "@" not in email:
                    st.error("Please enter valid Full Name, Phone Number, and Email ID.")
                else:
                    st.session_state["reg_basic"] = {
                        "full_name": full_name.strip(),
                        "country_code": country_code,
                        "phone_number": phone.strip(),
                        "company_id": int(selected_comp_id),
                        "email": email.strip().lower(),
                        "registration_source": "scanner_guest" if scanner_guest else "self",
                    }
                    st.session_state["reg_step"] = 2
                    st.rerun()

        elif step == 2:
            _render_face_enrollment_step(back_step=1, next_step=3)

        elif step == 3:
            st.markdown("### Step 3 — Password Setup & Submit Pending Approval")
            pw = st.text_input("Password (12+ chars) *", type="password", key="reg_u_pw")
            cpw = st.text_input("Confirm Password *", type="password", key="reg_u_cpw")
            if pw:
                score, label, issues = _password_strength(pw)
                st.progress(score / 100.0, text=f"Password Strength: {label} ({score}%)")
                if issues:
                    st.caption("Missing: " + ", ".join(issues))
            terms = st.checkbox("I agree to the Terms & Conditions", key="reg_u_terms")

            b1, b2 = st.columns(2)
            if b1.button("← Back Step", key="btn_usr_step3_back", use_container_width=True):
                st.session_state["reg_step"] = 2
                st.rerun()
            if b2.button("Submit User Registration", key="btn_usr_submit", type="primary", use_container_width=True):
                if not pw or pw != cpw:
                    st.error("Password and Confirm Password must match.")
                elif not terms:
                    st.error("Please agree to the Terms & Conditions.")
                elif not st.session_state.get("reg_enrollment_token"):
                    st.error("Enrollment session missing. Return to Step 2 and scan again.")
                else:
                    endpoint = "/auth/register/guest" if scanner_guest else "/auth/register/individual"
                    payload = {
                        **basic,
                        "password": pw,
                        "confirm_password": cpw,
                        "terms_accepted": terms,
                        "biometric_consent": st.session_state.get("reg_bio_consent", True),
                        "profile_photo_consent": bool(st.session_state.get("reg_profile_photo_consent", True)),
                        "enrollment_token": st.session_state["reg_enrollment_token"],
                    }
                    with st.spinner("Submitting Pending Approval registration..."):
                        try:
                            res = api_post(endpoint, payload, timeout=45)
                            st.success(res.get("message", "Registration submitted for company approval!"))
                            st.session_state["reg_basic"] = {}
                            st.session_state.pop("reg_enrollment_token", None)
                            st.session_state.pop("reg_enrollment_done", None)
                            st.session_state.pop("guest_reg_from_scanner", None)
                            st.session_state.pop("guest_reg_company_id", None)
                            st.session_state.pop("guest_reg_company_name", None)
                            st.session_state.pop("guest_reg_notification", None)
                            st.session_state["reg_completed_notice"] = True
                        except ApiError as exc:
                            st.error(exc.message)

            if st.session_state.get("reg_completed_notice"):
                if st.button("Go to Login →", key="btn_usr_done_login", type="primary"):
                    st.session_state.pop("reg_completed_notice", None)
                    st.session_state["page"] = "Login"
                    st.rerun()
