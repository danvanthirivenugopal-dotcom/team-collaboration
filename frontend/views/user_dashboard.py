"""Employee (User / Developer) & Premium User (ID Card Only) Views."""
from datetime import date
import pandas as pd
import streamlit as st

from frontend.components.id_card import render_id_card, render_profile_photo_updater
from frontend.components.live_scanner_component import live_face_scanner
from frontend.components.ui_kit import render_analytics_bars, render_breadcrumb, render_empty_state
from frontend.utils.api_client import PUBLIC_API_BASE_URL, ApiError, api_delete, api_get, api_post, api_put
from frontend.utils.theme import get_theme


def render_user_dashboard() -> None:
    user = st.session_state.get("user")
    token = st.session_state.get("token")
    if not user or not token:
        st.warning("Please sign in to view your dashboard.")
        return

    role = user.get("role", "User")
    if role == "Guest":
        render_breadcrumb("Home", "Guest Access Restricted")
        st.error(
            "Guest accounts cannot access employee dashboards, attendance history, or administrative features. "
            "Please wait for an Admin or Company Admin to approve and promote your account."
        )
        return

    try:
        fresh_me = api_get("/auth/me", token=token)
        user = {**user, **fresh_me}
        st.session_state["user"] = user
    except ApiError:
        pass

    if role == "Premium_User":
        render_breadcrumb("Home", "Employee ID Card")
        st.info("Premium User Account — Employee Digital ID Card access only.")
        render_id_card(user, today_status="ID Card Active", token=token)
        return

    render_breadcrumb("Home", f"{role.replace('_', ' ')} Dashboard")
    try:
        att = api_get("/dashboard/my-attendance", token=token)
    except ApiError as exc:
        st.error(exc.message)
        return

    today_info = att.get("today", {})
    summary = att.get("monthly_summary", {})
    try:
        my_anns = api_get("/dashboard/my-announcements", token=token)
        if my_anns:
            with st.expander(f"Company Announcements ({len(my_anns)})", expanded=True):
                for a in my_anns[:5]:
                    st.info(f"**{a['title']}** — {a['message']} ({(a.get('published_at') or '')[:10]})")
    except ApiError:
        pass
    render_id_card(user, today_status=today_info.get("status", "Not Marked"), token=token)
    render_profile_photo_updater(user, token=token, key_prefix="emp_dash")

    tab_names = ["Today & History", "Leave Requests (Messages)", "Account Settings"]

    tabs = st.tabs(tab_names)

    with tabs[0]:
        c1, c2, c3, c4 = st.columns(4)
        c1.metric("Today Status", today_info.get("status", "Not Marked").replace("_", " "))
        c2.metric("Check-In", (today_info.get("check_in_time") or "—")[11:16] if today_info.get("check_in_time") else "—")
        c3.metric("Check-Out", (today_info.get("check_out_time") or "—")[11:16] if today_info.get("check_out_time") else "—")
        c4.metric("Working Hours", f"{today_info['working_hours']:.2f} h" if today_info.get("working_hours") is not None else "—")

        st.markdown("#### Monthly Summary")
        m1, m2, m3, m4 = st.columns(4)
        m1.metric("Days Present", summary.get("days_present", 0))
        m2.metric("Late Days", summary.get("days_late", 0))
        m3.metric("Total Hours", f"{summary.get('total_working_hours', 0):.2f} h")
        m4.metric("Attendance Points", f"{summary.get('attendance_points', 0):.1f}")

        dp = int(summary.get("days_present", 0) or 0)
        dl = int(summary.get("days_late", 0) or 0)
        tot_d = max(dp + dl, 1)
        if dp or dl:
            render_analytics_bars(
                "Monthly Punctuality Overview",
                [
                    ("On-Time / Present Days", max(dp - dl, 0), tot_d, f"{max(dp - dl, 0)} days", "var(--fa-success)"),
                    ("Late Check-Ins", dl, tot_d, f"{dl} days", "var(--fa-warning)"),
                ],
            )

        st.markdown("#### Attendance History")
        hist = att.get("history", [])
        if hist:
            df = pd.DataFrame(hist)
            st.dataframe(df, use_container_width=True, hide_index=True)
        else:
            render_empty_state("No Attendance Records Yet", "Your check-in and check-out history will appear here after scanning.")

        with st.expander("Request Attendance Correction"):
            with st.form("my_att_corr_form", clear_on_submit=True):
                cc1, cc2 = st.columns(2)
                c_date = cc1.date_input("Attendance Date", value=date.today(), key="my_corr_date")
                c_status = cc2.selectbox("Requested Status", ["Checked_In", "Checked_Out", "Late", "Early_Departure", "Half_Day", "On_Leave"], key="my_corr_status")
                c_reason = st.text_area("Reason for Correction *")
                if st.form_submit_button("Submit Correction Request", type="primary"):
                    try:
                        cres = api_post(
                            "/dashboard/my-attendance/corrections",
                            {"attendance_date": str(c_date), "requested_status": c_status, "reason": c_reason},
                            token=token,
                        )
                        st.success(cres.get("message"))
                        st.rerun()
                    except ApiError as exc:
                        st.error(exc.message)
            try:
                my_corrs = api_get("/dashboard/my-attendance/corrections", token=token)
                if my_corrs:
                    st.dataframe(pd.DataFrame(my_corrs), use_container_width=True, hide_index=True)
            except ApiError:
                pass

    with tabs[1]:
        balances = []
        try:
            bal_res = api_get("/dashboard/my-leave-balance", token=token)
            balances = bal_res.get("balances", [])
            if balances:
                st.markdown(f"#### Leave Balance ({bal_res.get('year', date.today().year)})")
                b_cols = st.columns(min(len(balances), 4))
                for idx, b in enumerate(balances):
                    b_cols[idx % len(b_cols)].metric(
                        b["leave_type_name"],
                        f"{b['remaining_days']:.1f} left",
                        f"Used {b['used_days']:.1f} / {b['annual_allowance']:.1f}",
                    )
        except ApiError:
            balances = []

        st.markdown("#### Send Leave Request")
        with st.form("user_leave_form", clear_on_submit=True):
            if balances:
                policy_map = {f"{b['leave_type_name']} ({b['remaining_days']:.1f}d left)": b for b in balances}
                chosen_pol = st.selectbox("Leave Type", list(policy_map.keys()))
                lt = policy_map[chosen_pol]["mapped_category"]
                custom_lt = policy_map[chosen_pol]["leave_type_name"]
            else:
                lt = st.selectbox("Leave Type", ["Casual", "Sick", "Emergency", "Academic", "Permission", "Other"])
                custom_lt = None
            dc1, dc2 = st.columns(2)
            with dc1:
                sd = st.date_input("Start Date", value=date.today())
            with dc2:
                ed = st.date_input("End Date", value=date.today())
            reason = st.text_area("Reason *", placeholder="Explain your leave request...")
            if st.form_submit_button("Submit Leave Request", type="primary"):
                try:
                    res = api_post(
                        "/dashboard/my-leaves",
                        {"leave_type": lt, "custom_leave_type": custom_lt, "start_date": str(sd), "end_date": str(ed), "reason": reason},
                        token=token,
                    )
                    st.success(res.get("message"))
                    st.rerun()
                except ApiError as exc:
                    st.error(exc.message)

        st.markdown("#### My Leave History")
        try:
            leaves = api_get("/dashboard/my-leaves", token=token)
            if leaves:
                st.dataframe(pd.DataFrame(leaves), use_container_width=True, hide_index=True)
            else:
                render_empty_state("No Leave Requests", "Submit a leave request above when you need time off or permission.")
        except ApiError as exc:
            st.error(exc.message)

    with tabs[2]:
        st.markdown("#### Employment Profile & Account Settings")
        st.caption(
            f"Designation: **{user.get('designation') or 'Not assigned'}** | "
            f"Department: **{user.get('department') or 'Unassigned'}** | "
            f"Status: **{user.get('employment_status', 'Active')}**"
        )
        with st.form("profile_upd_form"):
            fn = st.text_input("Full Name", value=user.get("full_name", ""))
            ph = st.text_input("Phone Number", value=user.get("phone_number", ""))
            dp = st.text_input("Department", value=user.get("department") or "")
            if st.form_submit_button("Save Profile", type="primary"):
                try:
                    res = api_put("/auth/me", {"full_name": fn, "phone_number": ph, "department": dp}, token=token)
                    user["full_name"] = fn
                    user["phone_number"] = ph
                    user["department"] = dp
                    st.session_state["user"] = user
                    st.success(res.get("message"))
                except ApiError as exc:
                    st.error(exc.message)

        st.markdown("#### Change Password")
        with st.form("chg_pw_form", clear_on_submit=True):
            cp = st.text_input("Current Password", type="password")
            npw = st.text_input("New Password", type="password")
            cnpw = st.text_input("Confirm New Password", type="password")
            if st.form_submit_button("Change Password"):
                try:
                    res = api_post("/auth/change-password", {"current_password": cp, "new_password": npw, "confirm_password": cnpw}, token=token)
                    st.success(res.get("message"))
                except ApiError as exc:
                    st.error(exc.message)

        st.markdown("#### Personal Verification PIN (Twin / Similar-Face Protection)")
        st.caption(
            f"Additional Scanner Verification: **{'Enabled' if user.get('require_secondary_verification') else 'Standard'}** • "
            f"Personal PIN: **{'Configured' if user.get('has_secondary_pin') else 'Not Set'}**"
        )
        with st.form("secondary_pin_form", clear_on_submit=True):
            pin_pw = st.text_input("Current Account Password *", type="password")
            new_pin = st.text_input("New Personal PIN (4–10 letters/digits) *", type="password")
            conf_pin = st.text_input("Confirm Personal PIN *", type="password")
            if st.form_submit_button("Save Personal Verification PIN"):
                try:
                    pres = api_put(
                        "/auth/me/secondary-pin",
                        {"current_password": pin_pw, "new_pin": new_pin, "confirm_pin": conf_pin},
                        token=token,
                    )
                    user["has_secondary_pin"] = True
                    st.session_state["user"] = user
                    st.success(pres.get("message"))
                except ApiError as exc:
                    st.error(exc.message)

        st.markdown("#### Biometric Enrollment & Privacy")
        try:
            bio_stat = api_get("/auth/enrollment/status", token=token)
            st.caption(
                f"Enrolled: **{'Yes' if bio_stat.get('face_enrolled') else 'No'}** • "
                f"Templates stored: **{len(bio_stat.get('templates', []))}** • "
                f"Last update: **{(bio_stat.get('last_face_update') or '—')[:19].replace('T', ' ')}**"
            )
            if bio_stat.get("templates"):
                st.dataframe(pd.DataFrame(bio_stat["templates"]), use_container_width=True, hide_index=True)
                bio_pw = st.text_input("Confirm Current Password to Delete Biometric Templates", type="password", key="bio_del_pw")
                if st.button("Withdraw Consent & Delete My Biometric Templates", key="btn_del_biometrics"):
                    try:
                        del_res = api_delete("/auth/enrollment", token=token, extra_headers={"X-Confirm-Password": bio_pw})
                        user["face_enrolled"] = False
                        st.session_state["user"] = user
                        st.success(del_res.get("message"))
                        st.rerun()
                    except ApiError as exc:
                        st.error(exc.message)

            with st.expander("Re-Enroll Biometrics (Live 5-Pose Scan)"):
                reenroll_pw = st.text_input("Confirm Current Password to Re-Enroll *", type="password", key="reenroll_pw")
                reenroll_consent = st.checkbox("I consent to updating my 512-D facial biometric templates.", key="reenroll_consent")
                if st.button("Start Live Re-Enrollment", key="btn_start_reenroll", type="primary"):
                    if not reenroll_pw or not reenroll_consent:
                        st.error("Enter your password and confirm consent first.")
                    else:
                        try:
                            init_r = api_post("/auth/enrollment/init", {})
                            st.session_state["reenroll_token"] = init_r["enrollment_token"]
                            st.session_state["reenroll_nonce"] = st.session_state.get("reenroll_nonce", 0) + 1
                            st.session_state["reenroll_pw_cached"] = reenroll_pw
                        except ApiError as exc:
                            st.error(exc.message)

                if st.session_state.get("reenroll_token"):
                    r_val = live_face_scanner(
                        mode="enroll",
                        api_base_url=PUBLIC_API_BASE_URL,
                        theme=get_theme(),
                        enrollment_token=st.session_state["reenroll_token"],
                        scan_nonce=st.session_state.get("reenroll_nonce", 1),
                        key="user_reenroll_scanner",
                    )
                    if isinstance(r_val, dict) and r_val.get("event") == "enroll_complete":
                        try:
                            rr = api_post(
                                "/auth/enrollment/re-enroll",
                                {"enrollment_token": st.session_state["reenroll_token"], "biometric_consent": True},
                                token=token,
                                extra_headers={"X-Confirm-Password": st.session_state.get("reenroll_pw_cached", "")},
                            )
                            user["face_enrolled"] = True
                            st.session_state["user"] = user
                            st.session_state.pop("reenroll_token", None)
                            st.session_state.pop("reenroll_pw_cached", None)
                            st.success(rr.get("message"))
                            st.rerun()
                        except ApiError as exc:
                            st.error(exc.message)
        except ApiError as exc:
            st.error(exc.message)

        st.markdown("#### Security Alerts & Notification Centre")
        try:
            nf1, nf2 = st.columns([1.2, 1])
            notif_cat = nf1.selectbox("Category", ["ALL", "ATTENDANCE", "LEAVE", "INFO", "SECURITY", "SYSTEM", "APPROVAL"], key="notif_cat_f")
            notif_unread_only = nf2.checkbox("Unread Only", value=False, key="notif_unread_f")
            notifs = api_get(
                "/auth/notifications",
                token=token,
                params={"category": notif_cat, "unread_only": str(notif_unread_only).lower()},
            )
            unread = [n for n in notifs if not n["is_read"]]
            if unread:
                st.warning(f"You have **{len(unread)}** unread notification(s).")
                if st.button("Mark All Read", key="btn_mark_notifs_read"):
                    api_post("/auth/notifications/read-all", {}, token=token)
                    st.rerun()
            if notifs:
                for n in notifs[:20]:
                    nc1, nc2 = st.columns([4.2, 0.8])
                    badge = "UNREAD" if not n["is_read"] else "READ"
                    nc1.markdown(f"`[{badge} • {n['notification_type']}]` **{n['title']}** — {n['message']}")
                    nc1.caption((n.get("created_at") or "")[:19].replace("T", " "))
                    if not n["is_read"]:
                        if nc2.button("Mark Read", key=f"mark_one_{n['id']}"):
                            api_post(f"/auth/notifications/{n['id']}/read", {}, token=token)
                            st.rerun()
            else:
                st.caption("No security alerts or notifications match your filters.")
        except ApiError as exc:
            st.error(exc.message)

        st.markdown("#### Two-Factor Authentication & Active Sessions")
        if not user.get("mfa_enabled"):
            mfa_pw = st.text_input("Confirm Current Password to Setup 2FA", type="password", key="mfa_setup_pw")
            if st.button("Setup Two-Factor Authentication (TOTP)", key="btn_mfa_setup"):
                try:
                    mfa_data = api_post("/auth/mfa/setup", {}, token=token, extra_headers={"X-Confirm-Password": mfa_pw})
                    st.session_state["mfa_setup_data"] = mfa_data
                except ApiError as exc:
                    st.error(exc.message)
            if st.session_state.get("mfa_setup_data"):
                sd = st.session_state["mfa_setup_data"]
                st.info(f"Add this secret key to your Authenticator app: `{sd['secret']}`")
                mfa_verify = st.text_input("Enter 6-digit code to enable 2FA", key="mfa_enable_code")
                if st.button("Enable 2FA", key="btn_mfa_enable", type="primary"):
                    try:
                        er = api_post("/auth/mfa/enable", {"code": mfa_verify}, token=token)
                        user["mfa_enabled"] = True
                        st.session_state["user"] = user
                        st.session_state.pop("mfa_setup_data", None)
                        st.success(er.get("message"))
                    except ApiError as exc:
                        st.error(exc.message)
        else:
            st.success("Two-Factor Authentication (TOTP) is enabled on your account.")

        try:
            sessions = api_get("/auth/sessions", token=token)
            if sessions:
                st.markdown("##### Active Devices & Sessions")
                st.dataframe(pd.DataFrame(sessions), use_container_width=True, hide_index=True)
                other_sessions = {f"Session #{s['id']} — {s['ip_address']} ({(s.get('user_agent') or '')[:35]})": s["id"] for s in sessions if not s["is_current"]}
                if other_sessions:
                    sel_sess = st.selectbox("Select Unknown/Other Session to Revoke", list(other_sessions.keys()), key="sel_rev_sess")
                    if st.button("Revoke Selected Session", key="btn_rev_single_sess"):
                        api_delete(f"/auth/sessions/{other_sessions[sel_sess]}", token=token)
                        st.success("Session revoked.")
                        st.rerun()
        except ApiError as exc:
            st.error(exc.message)

        all_out_pw = st.text_input("Confirm Current Password to Sign Out All Devices", type="password", key="all_out_pw")
        if st.button("Sign Out All Devices (Revoke All Sessions)", key="btn_logout_all"):
            try:
                lr = api_post("/auth/logout-all", {}, token=token, extra_headers={"X-Confirm-Password": all_out_pw})
                st.success(lr.get("message"))
                for k in ("token", "refresh_token", "user"):
                    st.session_state.pop(k, None)
                st.session_state["page"] = "Login"
                st.rerun()
            except ApiError as exc:
                st.error(exc.message)
