"""
Administrative Console (6-Role Company-Based RBAC):
- Company_Admin (face-verified): Full company authority (Participation, Attendance, Audits, Leaves, Settings, Comment Moderation, System Diagnostics)
- Admin: Operational authority within own company (Participation & Guest approvals/promotions, Attendance & Corrections, Audits, Leaves, Scanner access)
"""
from datetime import date, datetime, time
import html
import altair as alt
import pandas as pd
import streamlit as st

from frontend.components.id_card import render_id_card, render_profile_photo_updater
from frontend.components.live_scanner_component import live_face_scanner
from frontend.components.ui_kit import (
    render_analytics_bars,
    render_breadcrumb,
    render_empty_state,
    render_hero_banner,
    render_page_header,
    render_scanner_stopped_box,
    render_stat_card,
)
from frontend.utils.api_client import (
    PUBLIC_API_BASE_URL,
    ApiError,
    api_delete,
    api_download,
    api_get,
    api_post,
    api_put,
    api_upload_file,
    fetch_authenticated_image_data_uri,
    invalidate_profile_image_cache,
)
from frontend.utils.theme import get_theme
from frontend.views.developer_console import render_developer_console


def _render_admin_face_verification_gate(user: dict, token: str, reason: str | None = None) -> None:
    """
    Dedicated Administrator Face Verification screen reusing the exact visual shell,
    camera container, toggle controls, info panel, and summary cards of Attendance Scanner.
    """
    company_name = user.get("company_name") or "Authorized Company"
    render_hero_banner(
        title="SMART ATTENDANCE",
        description="Real-time face recognition for accurate, secure and contactless attendance tracking.",
        subtitle_badge=f"ADMINISTRATOR VERIFICATION • {company_name.upper()}",
    )

    last_err = st.session_state.get("admin_verify_error")
    scanner_active = st.session_state.get("admin_verify_scanner_active", False)
    left_col, right_col = st.columns([1.2, 1], gap="large")

    with left_col:
        st.markdown("### Live Administrator Face Verification Scanner")

        toggle_label = "STOP CAMERA SCANNER" if scanner_active else "START CAMERA SCANNER"
        toggle_type = "secondary" if scanner_active else "primary"
        if st.button(toggle_label, key="toggle_admin_verify_scanner", type=toggle_type, use_container_width=True):
            st.session_state["admin_verify_scanner_active"] = not scanner_active
            if st.session_state["admin_verify_scanner_active"]:
                st.session_state["admin_verify_nonce"] = st.session_state.get("admin_verify_nonce", 0) + 1
                st.session_state.pop("admin_verify_error", None)
            st.rerun()

        if st.session_state.get("admin_verify_scanner_active", False):
            comp_val = live_face_scanner(
                mode="admin_verify",
                api_base_url=PUBLIC_API_BASE_URL,
                theme=get_theme(),
                auth_token=token,
                scan_nonce=st.session_state.get("admin_verify_nonce", 1),
                key="admin_dashboard_face_verify_scanner",
            )
            if isinstance(comp_val, dict) and comp_val.get("event") == "admin_verify_result":
                res = comp_val.get("result") or {}
                if comp_val.get("ok") and res.get("dashboard_auth_token"):
                    st.session_state["dashboard_auth_token"] = res["dashboard_auth_token"]
                    st.session_state["admin_verify_scanner_active"] = False
                    st.session_state.pop("admin_verify_error", None)
                    st.success(res.get("message", "ADMIN VERIFIED — Opening Company Dashboard."))
                    st.rerun()
                else:
                    st.session_state["admin_verify_error"] = {
                        "title": res.get("title") or "ACCESS DENIED",
                        "detail": res.get("detail") or "Unable to verify administrator identity.",
                        "outcome": res.get("outcome") or "ACCESS_DENIED",
                        "recognized_name": res.get("recognized_name"),
                    }
                    st.rerun()
        else:
            render_scanner_stopped_box(
                "Click <b>START CAMERA SCANNER</b> above to verify administrator identity and unlock Company Dashboard."
            )

        if last_err:
            rec_line = (
                f"Recognized: **{last_err['recognized_name']}** — "
                if last_err.get("recognized_name")
                else ""
            )
            st.error(f"**RED • ACCESS DENIED ({last_err.get('title', 'Unauthorized')})**\n\n{rec_line}{last_err.get('detail', '')}")
        elif reason and not scanner_active:
            st.info(reason)

    with right_col:
        if last_err:
            pill_html = '<span class="pill pill-red">RED • ACCESS DENIED</span>'
        elif scanner_active:
            pill_html = '<span class="pill" style="background:rgba(245,158,11,0.14);color:#D97706;">ORANGE • VERIFYING IDENTITY</span>'
        else:
            pill_html = '<span class="pill pill-blue">BLUE • DETECTING FACE</span>'

        st.markdown(
            f"""
            <div class="fa-card" style="min-height:260px;">
              <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px;margin-bottom:8px;">
                <div class="fa-card-title" style="font-size:20px;margin-bottom:0;">Administrator Verification Rule</div>
                {pill_html}
              </div>
              <div style="font-size:14px;color:var(--fa-primary);font-weight:700;margin-bottom:10px;">
                {company_name} — {user.get('full_name')} ({user.get('employee_code') or 'Company Admin'})
              </div>
              <p class="fa-card-text" style="margin-bottom:12px;">
                Signed-in account: <b>{user.get('email')}</b>
              </p>
              <div style="font-size:14px;color:var(--fa-text-primary);line-height:1.9;">
                • <b>Single Front Pose:</b> Please look directly at the camera (no head turns required).<br/>
                • <b>Authorized Admin Only:</b> Face must match the signed-in Company Administrator.<br/>
                • <b>Liveness &amp; Anti-Spoof:</b> Presentation attack &amp; live multi-frame checks required.<br/>
                • <b>Employee Restriction:</b> Recognized employees cannot open Company Dashboard.<br/>
                • <b>No Attendance Marked:</b> Dashboard verification never records check-in/check-out.
              </div>
            </div>
            """,
            unsafe_allow_html=True,
        )

        st.markdown("<div style='height:8px;'></div>", unsafe_allow_html=True)
        b1, b2 = st.columns(2)
        with b1:
            if st.button("Retry Verification", key="btn_retry_admin_verify", type="primary", use_container_width=True):
                st.session_state.pop("admin_verify_error", None)
                st.session_state["admin_verify_scanner_active"] = True
                st.session_state["admin_verify_nonce"] = st.session_state.get("admin_verify_nonce", 1) + 1
                st.rerun()
        with b2:
            if st.button("Return to Scanner", key="btn_return_to_scanner", use_container_width=True):
                st.session_state.pop("admin_verify_error", None)
                st.session_state["admin_verify_scanner_active"] = False
                st.session_state["page"] = "Home"
                st.rerun()

    st.markdown("<div style='height:8px;'></div>", unsafe_allow_html=True)
    c1, c2, c3 = st.columns(3)
    with c1:
        render_stat_card(
            "Authenticated Administrator",
            str(user.get("full_name") or "Company Admin"),
            f"Company: {company_name}",
            variant="stat-blue",
        )
    with c2:
        status_val = "VERIFYING IDENTITY" if scanner_active else "READY TO VERIFY"
        status_sub = "Camera live on terminal" if scanner_active else "Click START CAMERA SCANNER"
        render_stat_card("Verification Status", status_val, status_sub, variant="stat-green")
    with c3:
        guard_val = "ACCESS DENIED" if last_err else "LOCKED"
        guard_sub = (last_err.get("title") if last_err else "Biometric Dashboard Guard")
        render_stat_card("Dashboard Access", guard_val, str(guard_sub), variant="stat-red")


def render_admin_dashboard() -> None:
    user = st.session_state.get("user")
    token = st.session_state.get("token")
    if not user or not token:
        st.warning("Please sign in to access the Administrative Console.")
        return

    role = user.get("role")
    is_company_admin = role == "Company_Admin"
    is_admin = role == "Admin"
    has_company_ctx = bool(user.get("company_id"))
    if role not in ("Admin", "Company_Admin"):
        st.error("Access denied: Administrative console requires Admin or Company Admin privileges.")
        return

    if is_company_admin:
        try:
            vstat = api_get("/dashboard/face-verify/status", token=token)
        except ApiError as exc:
            st.error(exc.message)
            return
        if not vstat.get("verified"):
            st.session_state.pop("dashboard_auth_token", None)
            _render_admin_face_verification_gate(user, token, reason=vstat.get("reason"))
            return

    dash_ctx = None
    try:
        dash_ctx = api_get("/dashboard/my-context", token=token)
    except ApiError as exc:
        st.error(exc.message)
        return

    # Enforce strict individual session isolation inside Streamlit state:
    # clear any stale dashboard state if the authenticated user or session changed.
    ctx_uid = dash_ctx.get("user_id")
    ctx_sid = dash_ctx.get("session_id")
    if (
        st.session_state.get("dashboard_owner_id") != ctx_uid
        or st.session_state.get("dashboard_session_ref") != ctx_sid
    ):
        for stale_key in ("particip_filter", "act_page_num", "act_search_q", "act_dept_q", "admin_verify_error"):
            st.session_state.pop(stale_key, None)
        st.session_state["dashboard_owner_id"] = ctx_uid
        st.session_state["dashboard_session_ref"] = ctx_sid

    role = dash_ctx.get("role")
    is_company_admin = bool(dash_ctx.get("is_company_admin"))
    is_admin = role == "Admin"
    has_company_ctx = bool(dash_ctx.get("company_id"))
    scope_label = "Company Admin Session" if is_company_admin else "Admin Session"

    render_breadcrumb("Home", "Company Dashboard" if is_company_admin else "Admin Dashboard")

    h_left, h_right = st.columns([3.4, 1.3])
    with h_left:
        verified_badge = '<span class="pill pill-green" style="margin-left:8px;">GREEN • Face Verified</span>' if is_company_admin else ""
        st.markdown(
            f"""
            <div class="fa-card" style="padding:18px 24px;margin-bottom:14px;">
              <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px;">
                <div>
                  <h2 style="margin:0;color:var(--fa-text-primary);font-weight:800;">{'Company Admin Console' if is_company_admin else 'Admin Operational Console'}</h2>
                  <div style="font-size:13px;color:var(--fa-text-secondary);">{dash_ctx.get('company_name') or 'Company Workspace'} • Signed in as <b>{dash_ctx.get('full_name')}</b> ({str(role).replace('_', ' ')}) • {scope_label} <code>{ctx_sid}</code></div>
                </div>
                <div>
                  <span class="pill pill-blue">{'Company Admin' if is_company_admin else 'Admin'}</span>
                  {verified_badge}
                </div>
              </div>
            </div>
            """,
            unsafe_allow_html=True,
        )
    with h_right:
        st.markdown("<div style='height:8px;'></div>", unsafe_allow_html=True)
        if st.button("Open Attendance Scanner", key="btn_open_scanner_dash", type="primary", use_container_width=True):
            st.session_state["page"] = "Home"
            st.rerun()
        if is_company_admin and st.button("Lock Dashboard", key="btn_lock_company_dash", use_container_width=True):
            try:
                api_post("/dashboard/face-verify/revoke", {}, token=token)
            except ApiError:
                pass
            st.session_state.pop("dashboard_auth_token", None)
            st.session_state["page"] = "Home"
            st.rerun()

    if is_company_admin or is_admin:
        try:
            fresh_me = api_get("/auth/me", token=token)
            user = {**user, **fresh_me}
            st.session_state["user"] = user
        except ApiError:
            pass
        render_id_card(user, today_status="Verified Admin" if is_company_admin else "Active Admin", token=token)
        render_profile_photo_updater(user, token=token, key_prefix="comp_admin_dash")

    tabs_list = [
        "Participation",
        "Attendance Overview",
        "System Audit Logs",
        "Messages (Leaves)",
    ]
    if is_company_admin:
        tabs_list.extend(["Settings", "Comment Moderation", "System Diagnostics"])
    elif is_admin:
        tabs_list.append("Scanner Management")
    tabs_list.append("My Account & Sessions")

    tabs = st.tabs(tabs_list)

    company_overview = None
    if has_company_ctx:
        try:
            company_overview = api_get("/dashboard/overview", token=token)
        except ApiError as exc:
            st.error(exc.message)
            return

    # ---------------- 1. PARTICIPATION ----------------
    with tabs[0]:
        if has_company_ctx:
            ov = company_overview or {}
            p = ov.get("participation", {})
            _render_participation_interactive_hub(
                stats_counts={
                    "total_users": p.get("total_accounts", sum([
                        p.get("total_users", 0),
                        p.get("total_guests", 0),
                        p.get("total_premium_users", 0),
                        p.get("total_developers", 0),
                        p.get("total_admins", 0),
                    ])),
                    "total_guests": p.get("total_guests", 0),
                    "total_premium_users": p.get("total_premium_users", 0),
                    "total_developers": p.get("total_developers", 0),
                    "total_admins": p.get("total_admins", 0),
                    "pending_approvals": p.get("pending_approvals", 0),
                    "approved_accounts": p.get("approved_accounts", 0),
                },
                token=token,
            )
            try:
                _render_employee_management(token)
            except ApiError as exc:
                st.error(exc.message)
        else:
            st.info("No company selected.")

    # ---------------- 2. ATTENDANCE OVERVIEW ----------------
    with tabs[1]:
        if not has_company_ctx:
            st.info("Select a company during Company Login to view company attendance exports, or manage platform companies in the Platform Companies tab.")
        else:
            try:
                ctl_c1, ctl_c2, ctl_c3 = st.columns([1.3, 1.0, 0.8])
                act_date = ctl_c1.date_input("Monitoring Date", value=date.today(), key="live_act_date")
                auto_refresh_live = ctl_c2.checkbox("Auto-refresh Live Monitor (30s)", value=False, key="live_act_auto")
                if ctl_c3.button("Refresh Now", key="live_act_refresh_btn", use_container_width=True):
                    st.rerun()

                def _render_live_monitor_section() -> None:
                    ov_live = company_overview or api_get("/dashboard/overview", token=token)
                    m_live = ov_live.get("metrics", {})
                    if m_live.get("is_holiday_today"):
                        st.info(f"Company Holiday Today: **{m_live.get('holiday_name')}**")
                    elif m_live.get("is_weekly_off_today"):
                        st.info("Today is a configured company weekly off day.")

                    mc = st.columns(7)
                    mc[0].metric("Total Employees", m_live.get("total_employees", 0))
                    mc[1].metric("Present Today", m_live.get("present", 0))
                    mc[2].metric("On Leave", m_live.get("on_leave", 0))
                    mc[3].metric("Absent Today", m_live.get("absent", 0))
                    mc[4].metric("Checked In", m_live.get("currently_checked_in", 0))
                    mc[5].metric("Checked Out", m_live.get("checked_out", 0))
                    mc[6].metric("Late Arrivals", m_live.get("late_arrivals", 0))

                    tot_emp = int(m_live.get("total_employees", 0) or 0)
                    if tot_emp > 0:
                        render_analytics_bars(
                            "Today's Company Attendance Distribution",
                            [
                                ("Present Today", m_live.get("present", 0), tot_emp, f"{m_live.get('present', 0)} / {tot_emp}", "var(--fa-success)"),
                                ("Currently Checked In", m_live.get("currently_checked_in", 0), tot_emp, f"{m_live.get('currently_checked_in', 0)}", "var(--fa-primary)"),
                                ("On Approved Leave", m_live.get("on_leave", 0), tot_emp, f"{m_live.get('on_leave', 0)}", "var(--fa-light-blue)"),
                                ("Absent / Unmarked", m_live.get("absent", 0), tot_emp, f"{m_live.get('absent', 0)}", "var(--fa-error)"),
                            ],
                        )

                    st.markdown("##### Live Employee Activity Monitor")
                    af1, af2, af3, af4 = st.columns([1.4, 1.0, 1.0, 1.0])
                    act_search = af1.text_input("Search Name / ID / Dept", key="act_search_q", placeholder="Search employee...")
                    act_dept = af2.text_input("Department Filter", key="act_dept_q", placeholder="All")
                    act_role = af3.selectbox("Role", ["All", "Guest", "User", "Premium_User", "Developer", "Admin", "Company_Admin"], key="act_role_q")
                    act_status = af4.selectbox("Status", ["All", "Present", "Checked_In", "Checked_Out", "Late", "Early_Departure", "Half_Day", "On_Leave", "Absent", "Holiday", "Weekly_Off"], key="act_status_q")
                    act_page = st.number_input("Activity Page", min_value=1, value=1, step=1, key="act_page_num")

                    act_res = api_get(
                        "/dashboard/activity",
                        token=token,
                        params={
                            "target_date": str(act_date),
                            "search": act_search or None,
                            "department": act_dept.strip() if act_dept and act_dept.strip() else "All",
                            "role": act_role,
                            "status": act_status,
                            "page": int(act_page),
                            "page_size": 15,
                        },
                    )
                    act_items = act_res.get("items") or []
                    st.caption(f"Showing {len(act_items)} of {act_res.get('total', 0)} employee(s) for {act_res.get('date')}")
                    if act_items:
                        for emp_it in act_items:
                            img_uri = fetch_authenticated_image_data_uri(
                                emp_it.get("profile_image_url"),
                                token=token,
                                version=int(emp_it.get("profile_image_version") or 1),
                            )
                            ec_img, ec_info, ec_time, ec_stat = st.columns([0.55, 2.2, 1.8, 1.2])
                            with ec_img:
                                if img_uri:
                                    st.markdown(
                                        f'<img src="{img_uri}" alt="avatar" style="width:42px;height:42px;border-radius:50%;object-fit:cover;border:2px solid var(--fa-border);" />',
                                        unsafe_allow_html=True,
                                    )
                                else:
                                    init_ch = html.escape((emp_it.get("full_name") or "E")[:1].upper())
                                    st.markdown(
                                        f'<div style="width:42px;height:42px;border-radius:50%;background:var(--fa-primary);color:#fff;display:flex;align-items:center;justify-content:center;font-weight:700;">{init_ch}</div>',
                                        unsafe_allow_html=True,
                                    )
                            with ec_info:
                                st.markdown(f"**{emp_it['full_name']}** (`{emp_it['employee_code']}`)")
                                st.caption(f"{emp_it['department']} • {emp_it.get('designation') or emp_it['role']}")
                            with ec_time:
                                st.caption(
                                    f"In: **{emp_it.get('check_in_time') or '—'}** | "
                                    f"Out: **{emp_it.get('check_out_time') or '—'}**"
                                )
                                st.caption(f"Duration: **{emp_it.get('working_duration', '—')}**")
                            with ec_stat:
                                late_note = f" (+{emp_it['late_minutes']}m)" if emp_it.get("late_minutes") else ""
                                st.markdown(f"`{emp_it['status'].replace('_', ' ')}{late_note}`")
                    else:
                        render_empty_state("No Matching Activity", "No employees match the selected live activity filters.")

                if auto_refresh_live and hasattr(st, "fragment"):
                    @st.fragment(run_every=30)
                    def _auto_live_frag() -> None:
                        _render_live_monitor_section()
                    _auto_live_frag()
                else:
                    _render_live_monitor_section()

                fc1, fc2, fc3, fc4 = st.columns(4)
                sd = fc1.date_input("Start Date", value=date.today().replace(day=1), key="att_sd")
                ed = fc2.date_input("End Date", value=date.today(), key="att_ed")
                att_dept_f = fc3.text_input("Filter Department", key="att_dept_f", placeholder="All")
                att_stat_f = fc4.selectbox("Filter Status", ["All", "Present", "Checked_In", "Checked_Out", "Late", "Half_Day", "Early_Departure", "On_Leave", "Absent"], key="att_stat_f")

                with st.expander("Late Arrivals & Daily Absent Employees / Company Holidays"):
                    la_col, ab_col = st.columns(2)
                    with la_col:
                        st.markdown("###### Late Arrivals (Scheduled vs Actual)")
                        late_rows = api_get(
                            "/dashboard/late-arrivals",
                            token=token,
                            params={
                                "start_date": str(sd),
                                "end_date": str(ed),
                                "department": att_dept_f.strip() if att_dept_f.strip() else None,
                            },
                        )
                        if late_rows:
                            st.dataframe(pd.DataFrame(late_rows), use_container_width=True, hide_index=True)
                        else:
                            st.caption("No late arrivals in the selected range.")
                    with ab_col:
                        st.markdown(f"###### Absent Employees ({act_date})")
                        abs_res = api_get(
                            "/dashboard/absent",
                            token=token,
                            params={
                                "target_date": str(act_date),
                                "department": att_dept_f.strip() if att_dept_f.strip() else None,
                            },
                        )
                        if abs_res.get("is_holiday"):
                            st.info(f"Holiday ({abs_res.get('holiday_name')}) — 0 absent.")
                        elif abs_res.get("is_weekly_off"):
                            st.info("Weekly off day — 0 absent.")
                        elif abs_res.get("absent_employees"):
                            st.dataframe(pd.DataFrame(abs_res["absent_employees"]), use_container_width=True, hide_index=True)
                        else:
                            st.success("All eligible employees accounted for (present or on approved leave).")

                    st.markdown("###### Company Holidays Calendar")
                    hols = api_get("/dashboard/holidays", token=token)
                    if hols:
                        st.dataframe(pd.DataFrame(hols), use_container_width=True, hide_index=True)
                    if is_company_admin:
                        with st.form("add_holiday_form", clear_on_submit=True):
                            hc1, hc2, hc3 = st.columns([1, 1.5, 0.8])
                            h_date = hc1.date_input("Holiday Date", value=date.today(), key="hol_date_inp")
                            h_name = hc2.text_input("Holiday Name *", placeholder="Republic Day / Company Day")
                            h_opt = hc3.checkbox("Optional Holiday")
                            if st.form_submit_button("Add Holiday", type="primary"):
                                try:
                                    api_post("/dashboard/holidays", {"holiday_date": str(h_date), "holiday_name": h_name, "is_optional": h_opt}, token=token)
                                    st.success("Holiday added.")
                                    st.rerun()
                                except ApiError as exc:
                                    st.error(exc.message)

                recs = api_get(
                    "/dashboard/attendance",
                    token=token,
                    params={
                        "start_date": str(sd),
                        "end_date": str(ed),
                        "department": att_dept_f.strip() if att_dept_f.strip() else None,
                        "status": att_stat_f,
                    },
                )
                if recs:
                    st.dataframe(pd.DataFrame(recs), use_container_width=True, hide_index=True)
                    with st.expander("Adjust Attendance Status (Audited)"):
                        att_opts = {f"#{r['id']} {r['full_name']} — {r['attendance_date']} [{r['status']}]": r["id"] for r in recs}
                        with st.form("mod_att_form"):
                            sel_att = st.selectbox("Select Record", list(att_opts.keys()))
                            new_att_status = st.selectbox("New Status", ["Present", "Checked_In", "Checked_Out", "Late", "Half_Day", "Early_Departure", "On_Leave", "Absent"])
                            reason = st.text_input("Reason for Modification (recorded in Audit Log) *")
                            att_pw = st.text_input("Confirm Admin Password *", type="password", key="att_mod_pw")
                            if st.form_submit_button("Update Attendance Record", type="primary"):
                                try:
                                    mres = api_put(
                                        f"/dashboard/attendance/{att_opts[sel_att]}",
                                        {"status": new_att_status, "notes": reason},
                                        token=token,
                                        extra_headers={"X-Confirm-Password": att_pw},
                                    )
                                    st.success(mres.get("message"))
                                    st.rerun()
                                except ApiError as exc:
                                    st.error(exc.message)
                else:
                    render_empty_state("No Attendance Records", "No attendance entries were found for the selected date range.")

                with st.expander("Employee Attendance Correction Requests"):
                    corr_rows = api_get("/dashboard/attendance/corrections", token=token)
                    if corr_rows:
                        st.dataframe(pd.DataFrame(corr_rows), use_container_width=True, hide_index=True)
                        for cr in [c for c in corr_rows if c["status"] == "Pending"]:
                            st.markdown(
                                f"**#{cr['id']} {cr['full_name']}** ({cr['attendance_date']}) | "
                                f"Original: `{cr.get('original_status') or '-'}` → Requested: `{cr['requested_status']}` | Reason: {cr['reason']}"
                            )
                            if is_company_admin or is_admin:
                                cr_note = st.text_input("Review Note", key=f"cr_note_{cr['id']}")
                                b1, b2 = st.columns(2)
                                if b1.button("Approve Correction", key=f"cr_app_{cr['id']}", type="primary"):
                                    api_put(f"/dashboard/attendance/corrections/{cr['id']}", {"decision": "Approved", "review_note": cr_note}, token=token)
                                    st.success("Correction approved and attendance updated.")
                                    st.rerun()
                                if b2.button("Reject Correction", key=f"cr_rej_{cr['id']}"):
                                    api_put(f"/dashboard/attendance/corrections/{cr['id']}", {"decision": "Rejected", "review_note": cr_note}, token=token)
                                    st.warning("Correction rejected.")
                                    st.rerun()
                    else:
                        st.caption("No attendance correction requests submitted yet.")

                ec1, ec2, ec3 = st.columns([1.2, 1, 1])
                with ec1:
                    rep_labels = {
                        "Daily Attendance Report": "daily",
                        "Attendance Register": "attendance",
                        "Weekly Report": "weekly",
                        "Monthly Report": "monthly",
                        "Late Arrivals Report": "late_arrivals",
                        "Leave Report": "leaves",
                        "Employee Attendance %": "employee_summary",
                    }
                    sel_rep_label = st.selectbox("Report Type", list(rep_labels.keys()), key="att_report_type")
                    rep_type = rep_labels[sel_rep_label]
                export_params = {
                    "report_type": rep_type,
                    "start_date": str(sd),
                    "end_date": str(ed),
                    "department": att_dept_f.strip() if att_dept_f.strip() else "All",
                    "status": att_stat_f,
                }
                with ec2:
                    pdf_bytes = api_download("/dashboard/reports/export", token=token, params={"fmt": "pdf", **export_params})
                    st.download_button("Download PDF Report", data=pdf_bytes, file_name=f"{rep_type}_report.pdf", mime="application/pdf", use_container_width=True)
                with ec3:
                    xlsx_bytes = api_download("/dashboard/reports/export", token=token, params={"fmt": "xlsx", **export_params})
                    st.download_button("Download Excel Report", data=xlsx_bytes, file_name=f"{rep_type}_report.xlsx", mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", use_container_width=True)

                with st.expander("Company, Department & Trend Analytics"):
                    ana = api_get(
                        "/dashboard/analytics",
                        token=token,
                        params={"start_date": str(sd), "end_date": str(ed), "department": att_dept_f.strip() if att_dept_f.strip() else None},
                    )
                    ac1, ac2, ac3, ac4 = st.columns(4)
                    ac1.metric("Attendance Rate", f"{ana.get('attendance_rate_percent', 0):.1f}%")
                    ac2.metric("Late Rate", f"{ana.get('late_rate_percent', 0):.1f}%")
                    ac3.metric("Half-Days", ana.get("half_day_count", 0))
                    ac4.metric("Approved Leave Days", ana.get("leave_days_approved", 0))

                    daily_trends = ana.get("daily_trends") or []
                    if daily_trends:
                        st.markdown("##### Daily Attendance & Late Trend")
                        dt_df = pd.DataFrame(daily_trends)
                        dt_melt = dt_df.melt(id_vars=["date"], value_vars=["present", "late", "absent"], var_name="Category", value_name="Count")
                        chart = (
                            alt.Chart(dt_melt)
                            .mark_line(point=True)
                            .encode(x="date:T", y="Count:Q", color="Category:N", tooltip=["date:T", "Category:N", "Count:Q"])
                            .properties(height=240)
                        )
                        st.altair_chart(chart, use_container_width=True)

                    weekly_trends = ana.get("weekly_trends") or []
                    monthly_trends = ana.get("monthly_trends") or []
                    wt_c1, wt_c2 = st.columns(2)
                    if weekly_trends:
                        wt_c1.markdown("##### Weekly Trend")
                        wt_c1.dataframe(pd.DataFrame(weekly_trends), use_container_width=True, hide_index=True)
                    if monthly_trends:
                        wt_c2.markdown("##### Monthly Trend")
                        wt_c2.dataframe(pd.DataFrame(monthly_trends), use_container_width=True, hide_index=True)

                    dept_rows = ana.get("department_breakdown") or []
                    if dept_rows:
                        st.markdown("##### Department Breakdown & Attendance %")
                        dept_df = pd.DataFrame(dept_rows)
                        d_chart = (
                            alt.Chart(dept_df)
                            .mark_bar(cornerRadiusTopLeft=4, cornerRadiusTopRight=4)
                            .encode(x="department:N", y="attendance_percent:Q", color="department:N", tooltip=["department", "employees", "present_records", "late_records", "on_leave_days", "absent_records", "attendance_percent"])
                            .properties(height=220)
                        )
                        st.altair_chart(d_chart, use_container_width=True)
                        st.dataframe(dept_df, use_container_width=True, hide_index=True)
                    emp_sum = ana.get("per_employee_summary") or []
                    if emp_sum:
                        st.markdown("##### Employee Attendance Summary")
                        st.dataframe(pd.DataFrame(emp_sum), use_container_width=True, hide_index=True)
            except ApiError as exc:
                st.error(exc.message)

    # ---------------- 3. SYSTEM AUDIT LOGS ----------------
    with tabs[2]:
        try:
            if st.button("Verify Audit Log Integrity (HMAC Chain)", key="btn_verify_audit"):
                vres = api_get("/dashboard/audit-logs/verify", token=token)
                if vres.get("valid"):
                    st.success(f"Audit log integrity verified ({vres.get('signed_entries')} signed entries checked, 0 tampered).")
                else:
                    st.error(f"WARNING: Tampering detected on audit log IDs: {vres.get('tampered_ids')}")

            alerts = api_get("/dashboard/security-alerts", token=token)
            if alerts:
                with st.expander(f"Security Alerts & Warnings ({len(alerts)})"):
                    st.dataframe(pd.DataFrame(alerts), use_container_width=True, hide_index=True)

            st.markdown("#### Anti-Spoofing & Malpractice Security Monitoring")
            st.caption("Tracks scanner presentation-attack and liveness events without storing raw camera frames or biometrics. Uncertain predictions require manual review and never auto-accuse employees.")
            ev_ep = "/dashboard/security-events"
            fc1, fc2 = st.columns(2)
            res_filter = fc1.selectbox(
                "Verification Result",
                ["All", "POSSIBLE_PRESENTATION_ATTACK", "LIVENESS_FAILED", "VERIFICATION_UNCERTAIN", "MULTIPLE_FACES", "UNKNOWN_FACE", "POOR_QUALITY", "LIVE_AND_MATCHED"],
                key="sec_ev_res_filter",
            )
            risk_filter = fc2.selectbox("Risk Level", ["All", "Critical", "High", "Medium", "Low"], key="sec_ev_risk_filter")
            sec_events = api_get(
                ev_ep,
                token=token,
                params={"verification_result": res_filter, "risk_level": risk_filter},
            )
            if sec_events:
                m1, m2, m3, m4 = st.columns(4)
                m1.metric("Total Events", len(sec_events))
                m2.metric("Presentation Attacks", sum(1 for e in sec_events if e["verification_result"] == "POSSIBLE_PRESENTATION_ATTACK"))
                m3.metric("Liveness Failed", sum(1 for e in sec_events if e["verification_result"] == "LIVENESS_FAILED"))
                m4.metric("Pending Review", sum(1 for e in sec_events if e["review_status"] == "Pending_Review"))
                st.dataframe(pd.DataFrame(sec_events), use_container_width=True, hide_index=True)

                rev_opts = {
                    f"Event #{e['event_id']} — {e['detection_category']} [{e['risk_level']}] ({e['review_status']})": e["event_id"]
                    for e in sec_events
                    if e["verification_result"] != "LIVE_AND_MATCHED"
                }
                if rev_opts:
                    with st.form("review_sec_ev_form"):
                        sel_ev = st.selectbox("Select Event to Review", list(rev_opts.keys()))
                        new_rev = st.selectbox(
                            "Review Decision",
                            ["Reviewed_False_Positive", "Confirmed_Incident", "Dismissed", "Pending_Review"],
                        )
                        if st.form_submit_button("Save Review Status", type="primary"):
                            rres = api_put(f"{ev_ep}/{rev_opts[sel_ev]}", {"review_status": new_rev}, token=token)
                            st.success(rres.get("message"))
                            st.rerun()
            else:
                render_empty_state("No Security Events", "No anti-spoofing or liveness security events match the selected filters.")

            st.markdown("#### System Audit Trail")
            logs = api_get("/dashboard/audit-logs", token=token)
            if logs:
                st.dataframe(pd.DataFrame(logs), use_container_width=True, hide_index=True)
            else:
                st.info("No audit events recorded yet.")
        except ApiError as exc:
            st.error(exc.message)

    # ---------------- 4. MESSAGES / LEAVE REQUESTS & ANNOUNCEMENTS ----------------
    with tabs[3]:
        if not has_company_ctx:
            st.info("Company context required to review company leave requests and announcements.")
        else:
            with st.expander("Broadcast & Manage Company Announcements"):
                with st.form("company_announcement_form", clear_on_submit=True):
                    ann_title = st.text_input("Announcement Title *")
                    ann_msg = st.text_area("Message to Employees *")
                    ac1, ac2, ac3 = st.columns(3)
                    ann_dept = ac1.text_input("Target Department (optional)")
                    ann_role = ac2.selectbox("Target Role (optional)", ["All", "User", "Premium_User", "Developer", "Admin"])
                    ann_exp = ac3.date_input("Expiry Date (optional)", value=None)
                    if st.form_submit_button("Publish Announcement", type="primary"):
                        try:
                            ann_payload = {
                                "title": ann_title,
                                "message": ann_msg,
                                "target_department": ann_dept.strip() or None,
                                "target_role": None if ann_role == "All" else ann_role,
                                "expires_at": f"{ann_exp}T23:59:59" if ann_exp else None,
                                "is_active": True,
                            }
                            ares = api_post("/dashboard/announcements", ann_payload, token=token)
                            st.success(ares.get("message"))
                            st.rerun()
                        except ApiError as exc:
                            st.error(exc.message)
                try:
                    ann_list = api_get("/dashboard/announcements", token=token)
                    for a in ann_list:
                        st.caption(
                            f"[{'Active' if a['is_active'] else 'Inactive'}] **{a['title']}** — {a['message']} "
                            f"(Dept: {a.get('target_department') or 'All'}, Role: {a.get('target_role') or 'All'})"
                        )
                        if st.button("Deactivate" if a["is_active"] else "Activate", key=f"ann_tog_{a['id']}"):
                            api_put(f"/dashboard/announcements/{a['id']}", {"is_active": not a["is_active"]}, token=token)
                            st.rerun()
                except ApiError:
                    pass

            if is_company_admin:
                with st.expander("Configurable Leave Types & Annual Balances"):
                    try:
                        pols = api_get("/dashboard/leave-policies", token=token)
                        if pols:
                            st.dataframe(pd.DataFrame(pols), use_container_width=True, hide_index=True)
                            del_pol_map = {f"{p['leave_type_name']} ({p['annual_allowance']}d)": p["id"] for p in pols}
                            dc1, dc2 = st.columns([3, 1])
                            sel_del_pol = dc1.selectbox("Policy to Remove", list(del_pol_map.keys()), key="del_pol_sel")
                            if dc2.button("Remove Policy", key="btn_del_pol"):
                                api_delete(f"/dashboard/leave-policies/{del_pol_map[sel_del_pol]}", token=token)
                                st.success("Policy removed.")
                                st.rerun()
                    except ApiError as exc:
                        st.error(exc.message)
                    with st.form("leave_policy_form", clear_on_submit=True):
                        pc1, pc2, pc3 = st.columns(3)
                        p_name = pc1.text_input("Leave Type Name *", placeholder="Annual Leave")
                        p_cat = pc2.selectbox("Category", ["Casual", "Sick", "Emergency", "Academic", "Permission", "Other"])
                        p_days = pc3.number_input("Annual Days Allowance", min_value=0.0, max_value=365.0, value=12.0)
                        p_req = st.checkbox("Requires Admin Approval", value=True)
                        if st.form_submit_button("Save Leave Policy", type="primary"):
                            try:
                                pres = api_post(
                                    "/dashboard/leave-policies",
                                    {"leave_type_name": p_name, "mapped_category": p_cat, "annual_allowance": float(p_days), "requires_approval": p_req, "is_active": True},
                                    token=token,
                                )
                                st.success(pres.get("message"))
                                st.rerun()
                            except ApiError as exc:
                                st.error(exc.message)

            try:
                leaves = api_get("/dashboard/leaves", token=token)
                if not leaves:
                    st.info("No leave requests received yet.")
                for lr in leaves:
                    badge = "Pending" if lr["status"] == "Pending" else lr["status"]
                    l_label = lr.get("custom_leave_type") or lr["leave_type"]
                    with st.expander(f"[{badge}] {lr['full_name']} ({lr['role']}) — {l_label} ({lr['start_date']} → {lr['end_date']})"):
                        st.write(f"**Reason:** {lr['reason']}")
                        if lr["status"] == "Pending":
                            note = st.text_input("Review Note (optional)", key=f"lnote_{lr['id']}")
                            award = st.checkbox("Award attendance credit points upon approval", value=True, key=f"lpts_{lr['id']}")
                            lc1, lc2 = st.columns(2)
                            if lc1.button("Approve Leave", key=f"lapp_{lr['id']}", type="primary"):
                                res = api_put(f"/dashboard/leaves/{lr['id']}", {"status": "Approved", "review_note": note, "award_credit_points": award}, token=token)
                                st.success(res.get("message"))
                                st.rerun()
                            if lc2.button("Reject Leave", key=f"lrej_{lr['id']}"):
                                res = api_put(f"/dashboard/leaves/{lr['id']}", {"status": "Rejected", "review_note": note, "award_credit_points": False}, token=token)
                                st.warning(res.get("message"))
                                st.rerun()
                        else:
                            st.caption(f"Reviewed | Points awarded: {lr['credit_points_awarded']} | Note: {lr['review_note'] or '—'}")
            except ApiError as exc:
                st.error(exc.message)

    # ---------------- 5..7. COMPANY ADMIN ONLY SECTIONS ----------------
    if is_company_admin:
        with tabs[4]:
            section = st.selectbox(
                "Settings Section",
                ["Attendance Rules & Shift Timing", "Shift Management", "Authorized Scanners", "Company & Scanner Settings"],
                key="dash_settings_section",
            )
            if section == "Attendance Rules & Shift Timing":
                _render_attendance_rules_editor(token)
            elif section == "Shift Management":
                _render_shift_manager(token)
            elif section == "Authorized Scanners":
                _render_scanner_manager(token)
            elif section == "Company & Scanner Settings":
                _render_company_settings(token)

        with tabs[5]:
            st.markdown("#### Public Feedback Sentiment & Moderation")
            filter_choice = st.selectbox(
                "Filter Feedback",
                ["All", "POSITIVE", "NEGATIVE", "NEUTRAL_SUGGESTION", "MIXED", "NEEDS_REVIEW", "HIDDEN"],
                key="admin_fb_filter",
            )
            params: dict = {}
            if filter_choice == "HIDDEN":
                params["visibility_status"] = "HIDDEN"
            elif filter_choice != "All":
                params["sentiment_category"] = filter_choice

            try:
                comments = api_get("/dashboard/comments", token=token, params=params)
                if not comments:
                    st.info("No feedback comments match the selected filter.")
                cat_options = ["POSITIVE", "NEGATIVE", "NEUTRAL_SUGGESTION", "MIXED", "NEEDS_REVIEW"]
                for cm in comments:
                    vis = cm.get("visibility_status", "PUBLIC")
                    scat = cm.get("sentiment_category", "POSITIVE")
                    conf = cm.get("classification_confidence")
                    conf_str = f"{int(round(float(conf) * 100))}%" if conf is not None else "N/A"
                    with st.expander(f"[{vis} | {scat}] {cm['author_name']} — {cm['rating']}/5 ★"):
                        st.write(cm["comment_text"])
                        st.caption(
                            f"Submitted: {(cm.get('created_at') or '')[:19]} | "
                            f"Email: {cm.get('author_email') or 'Not provided'} | "
                            f"Confidence: {conf_str} | Moderation: {cm.get('moderation_status', 'AUTO_PUBLISHED')}"
                        )
                        cur_idx = cat_options.index(scat) if scat in cat_options else 0
                        mc1, mc2, mc3, mc4 = st.columns([1.6, 1.1, 1.0, 0.9])
                        new_cat = mc1.selectbox(
                            "Category",
                            cat_options,
                            index=cur_idx,
                            key=f"cm_cat_{cm['id']}",
                            label_visibility="collapsed",
                        )
                        if mc2.button("Update Category", key=f"cm_reclass_{cm['id']}", type="primary", use_container_width=True):
                            api_put(f"/dashboard/comments/{cm['id']}", {"sentiment_category": new_cat}, token=token)
                            st.rerun()
                        if vis == "PUBLIC":
                            if mc3.button("Hide", key=f"cm_hide_{cm['id']}", use_container_width=True):
                                api_put(f"/dashboard/comments/{cm['id']}", {"visibility_status": "HIDDEN"}, token=token)
                                st.rerun()
                        else:
                            if mc3.button("Restore", key=f"cm_rest_{cm['id']}", use_container_width=True):
                                api_put(f"/dashboard/comments/{cm['id']}", {"visibility_status": "PUBLIC"}, token=token)
                                st.rerun()
                        if mc4.button("Delete", key=f"cm_del_{cm['id']}", use_container_width=True):
                            api_delete(f"/dashboard/comments/{cm['id']}", token=token)
                            st.rerun()
            except ApiError as exc:
                st.error(exc.message)

        with tabs[6]:
            render_developer_console()
    elif is_admin:
        with tabs[4]:
            st.markdown("#### Authorized Company Scanners & Terminal Access")
            st.caption("Admin can monitor company scanner terminals and operate the Live Attendance Scanner. Creating or deactivating terminals requires Company Admin.")
            try:
                scanners = api_get("/dashboard/scanners", token=token) or []
                if scanners:
                    st.dataframe(pd.DataFrame(scanners), use_container_width=True, hide_index=True)
                else:
                    st.info("Default Company Attendance Terminal is ready. Ask your Company Admin if dedicated terminals are needed.")
            except ApiError as exc:
                st.error(exc.message)
            if st.button("Launch Company Attendance Scanner", key="btn_admin_launch_scanner", type="primary"):
                st.session_state["page"] = "Home"
                st.rerun()

    # ---------------- PERSONAL ACCOUNT DASHBOARD (STRICTLY SELF-SCOPED) ----------------
    with tabs[-1]:
        st.markdown("#### My Account & Active Sessions")
        st.caption("Personal Account Scope — strictly bound to your authenticated login. Other administrators cannot view or modify this tab.")
        try:
            my_acc = api_get("/dashboard/my-account", token=token)
            pc1, pc2, pc3, pc4 = st.columns(4)
            pc1.metric("My Role", str(my_acc.get("role", "")).replace("_", " "))
            pc2.metric("Account Status", my_acc.get("account_status", "Active"))
            pc3.metric("Active Sessions", my_acc.get("active_sessions_count", 1))
            pc4.metric("Face Enrolled", "Yes" if my_acc.get("face_enrolled") else "No")

            st.markdown(
                f"""
                <div class="fa-card" style="padding:14px 18px;margin-bottom:12px;">
                  <b>{html.escape(str(my_acc.get('full_name') or ''))}</b> ({html.escape(str(my_acc.get('employee_code') or ''))})<br/>
                  Email: <code>{html.escape(str(my_acc.get('email') or ''))}</code> • Phone: {html.escape(str(my_acc.get('phone_number') or '-'))}<br/>
                  Company: <b>{html.escape(str(my_acc.get('company_name') or '-'))}</b> • Current Session Ref: <code>{html.escape(str(my_acc.get('current_session_ref') or '-'))}</code><br/>
                  MFA Enabled: {'Yes' if my_acc.get('mfa_enabled') else 'No'} • Last Login: {html.escape(str(my_acc.get('last_login_at') or '-'))}
                </div>
                """,
                unsafe_allow_html=True,
            )
        except ApiError as exc:
            st.error(exc.message)

        try:
            sessions = api_get("/auth/sessions", token=token) or []
            st.markdown("##### My Active Device Sessions")
            if sessions:
                st.dataframe(pd.DataFrame(sessions), use_container_width=True, hide_index=True)
                other_s = [s for s in sessions if not s.get("is_current")]
                if other_s:
                    sel_sid = st.selectbox("Revoke Another Session", [s["id"] for s in other_s], key="my_acc_revoke_sid")
                    if st.button("Revoke Selected Session", key="btn_my_acc_revoke_sess"):
                        try:
                            api_delete(f"/auth/sessions/{sel_sid}", token=token)
                            st.success("Session revoked.")
                            st.rerun()
                        except ApiError as exc:
                            st.error(exc.message)
            else:
                st.caption("No active device sessions found.")
        except ApiError as exc:
            st.error(exc.message)

        try:
            my_acts = api_get("/dashboard/my-account/activity", token=token) or []
            with st.expander("My Personal Activity Log"):
                if my_acts:
                    st.dataframe(pd.DataFrame(my_acts), use_container_width=True, hide_index=True)
                else:
                    st.caption("No personal activity entries recorded yet.")
        except ApiError as exc:
            st.error(exc.message)


def _render_employee_management(token: str) -> None:
    st.markdown("---")
    st.markdown("#### Employee Management & Lifecycle")
    cur_role = (st.session_state.get("user") or {}).get("role", "")
    can_lifecycle_edit = cur_role == "Company_Admin"
    emps = api_get("/dashboard/employees", token=token)
    shifts = []
    try:
        shifts = api_get("/dashboard/shifts", token=token) or []
    except ApiError:
        shifts = []
    shift_opts = {"Company Default": None}
    for s in shifts:
        shift_opts[f"{s['shift_name']} ({s['start_time']}-{s['end_time']})"] = s["id"]

    if emps:
        st.dataframe(pd.DataFrame(emps), use_container_width=True, hide_index=True)
        e_map = {
            f"#{e['id']} {e['full_name']} ({e['email']}) [{e['approval_status']}]": e
            for e in emps
            if can_lifecycle_edit or e["role"] not in ("Admin", "Company_Admin")
        }
        if e_map:
            with st.form("emp_edit_form"):
                sel_k = st.selectbox("Select Employee to Manage", list(e_map.keys()))
                target = e_map[sel_k]
                c1, c2, c3, c4 = st.columns(4)
                edit_role_pool = (
                    ["Guest", "User", "Premium_User", "Developer", "Admin", "Company_Admin"]
                    if can_lifecycle_edit
                    else ["Guest", "User", "Premium_User", "Developer"]
                )
                role = c1.selectbox("Role", edit_role_pool, index=edit_role_pool.index(target["role"]) if target["role"] in edit_role_pool else 0)
                app_choices = ["Approved", "Pending", "Rejected", "Suspended"]
                app_stat = c2.selectbox("Approval", app_choices, index=app_choices.index(target.get("approval_status")) if target.get("approval_status") in app_choices else 0)
                dept = c3.text_input("Department", value=target.get("department") or "")
                desig = c4.text_input("Designation", value=target.get("designation") or "")
                c5, c6, c7, c8 = st.columns(4)
                emp_stat_opts = ["Onboarding", "Active", "On_Leave", "Notice_Period", "Exited"]
                cur_es = target.get("employment_status") or "Active"
                emp_stat = c5.selectbox("Lifecycle Status", emp_stat_opts, index=emp_stat_opts.index(cur_es) if cur_es in emp_stat_opts else 1)
                cur_shift_label = next((k for k, v in shift_opts.items() if v == target.get("shift_id")), "Company Default")
                sel_shift_label = c6.selectbox("Assigned Shift", list(shift_opts.keys()), index=list(shift_opts.keys()).index(cur_shift_label), disabled=not can_lifecycle_edit)
                cur_jdate = date.fromisoformat(target["joining_date"]) if target.get("joining_date") else None
                cur_rdate = date.fromisoformat(target["resignation_date"]) if target.get("resignation_date") else None
                j_date_in = c7.date_input("Joining Date", value=cur_jdate, key=f"ed_jd_{target['id']}")
                r_date_in = c8.date_input("Resignation Date", value=cur_rdate, key=f"ed_rd_{target['id']}")
                is_act = st.checkbox("Active", value=bool(target.get("is_active", True)))
                t1, t2 = st.columns([1.2, 1.4])
                req_2fa = t1.checkbox(
                    "Additional Verification (Twin / Similar Face)",
                    value=bool(target.get("require_secondary_verification", False)),
                )
                sec_pin = t2.text_input(
                    "Set / Reset Personal PIN (4–10 chars, optional)",
                    type="password",
                    placeholder="Leave blank to keep existing PIN",
                )
                if st.form_submit_button("Save Employee Changes", type="primary"):
                    payload = {
                        "role": role,
                        "approval_status": app_stat,
                        "department": dept,
                        "designation": desig,
                        "employment_status": emp_stat,
                        "is_active": is_act,
                        "joining_date": str(j_date_in) if j_date_in else None,
                        "resignation_date": str(r_date_in) if r_date_in else None,
                        "require_secondary_verification": req_2fa,
                    }
                    if sec_pin.strip():
                        payload["secondary_pin"] = sec_pin.strip()
                    new_sh_id = shift_opts[sel_shift_label]
                    if can_lifecycle_edit and new_sh_id is not None and new_sh_id != target.get("shift_id"):
                        payload["shift_id"] = new_sh_id
                    try:
                        api_put(f"/dashboard/employees/{target['id']}", payload, token=token)
                        st.success("Employee updated.")
                        st.rerun()
                    except ApiError as exc:
                        st.error(exc.message)

            with st.expander("Update Employee Profile Photo"):
                pk = st.selectbox("Select Employee", list(e_map.keys()), key="emp_photo_target")
                emp_up = st.file_uploader(
                    "Choose Photo (JPEG, PNG, WEBP • max 2 MB)",
                    type=["jpg", "jpeg", "png", "webp"],
                    key="emp_mgmt_photo_file",
                )
                if st.button("Update Employee Photo", key="btn_emp_photo_save", type="primary"):
                    if emp_up is None:
                        st.error("Please select an image file first.")
                    else:
                        try:
                            pres = api_upload_file(
                                f"/dashboard/employees/{e_map[pk]['id']}/profile-image",
                                "file",
                                emp_up.name,
                                emp_up.getvalue(),
                                content_type=emp_up.type or "image/jpeg",
                                token=token,
                            )
                            invalidate_profile_image_cache()
                            st.success(pres.get("message", "Employee profile photo updated."))
                            st.rerun()
                        except ApiError as exc:
                            st.error(exc.message)

            with st.expander("Department / Designation Transfer"):
                with st.form("emp_transfer_form", clear_on_submit=True):
                    tk = st.selectbox("Employee to Transfer", list(e_map.keys()), key="tr_emp")
                    tc1, tc2, tc3, tc4 = st.columns(4)
                    new_d = tc1.text_input("New Department *")
                    new_ds = tc2.text_input("New Designation")
                    tr_sh = tc3.selectbox("New Shift", list(shift_opts.keys()), key="tr_sh")
                    tr_eff = tc4.date_input("Effective Date", value=date.today(), key="tr_eff_dt")
                    tr_reason = st.text_input("Transfer Reason *")
                    if st.form_submit_button("Transfer Employee", type="primary"):
                        try:
                            tres = api_post(
                                f"/dashboard/employees/{e_map[tk]['id']}/transfer",
                                {
                                    "new_department": new_d,
                                    "new_designation": new_ds or None,
                                    "new_shift_id": shift_opts[tr_sh],
                                    "effective_date": str(tr_eff),
                                    "reason": tr_reason,
                                },
                                token=token,
                            )
                            st.success(tres.get("message"))
                            st.rerun()
                        except ApiError as exc:
                            st.error(exc.message)

            with st.expander("Employee Exit & Secure Biometric Deletion"):
                with st.form("emp_exit_form", clear_on_submit=True):
                    xk = st.selectbox("Employee Exiting", list(e_map.keys()), key="ex_emp")
                    xc1, xc2 = st.columns(2)
                    ex_date = xc1.date_input("Exit Date", value=date.today())
                    ex_del_bio = xc2.checkbox("Purge Biometric Templates", value=True)
                    ex_reason = st.text_input("Exit Reason *")
                    ex_pw = st.text_input("Confirm Admin Password *", type="password", key="ex_pw")
                    ec1, ec2 = st.columns(2)
                    if ec1.form_submit_button("Process Employee Exit", type="primary"):
                        try:
                            eres = api_post(
                                f"/dashboard/employees/{e_map[xk]['id']}/exit",
                                {"exit_date": str(ex_date), "exit_reason": ex_reason, "delete_biometrics": ex_del_bio},
                                token=token,
                                extra_headers={"X-Confirm-Password": ex_pw},
                            )
                            st.success(eres.get("message"))
                            st.rerun()
                        except ApiError as exc:
                            st.error(exc.message)
                    if ec2.form_submit_button("Permanently Delete Account & Biometrics"):
                        try:
                            dres = api_delete(
                                f"/dashboard/employees/{e_map[xk]['id']}",
                                token=token,
                                extra_headers={"X-Confirm-Password": ex_pw},
                            )
                            st.warning(dres.get("message"))
                            st.rerun()
                        except ApiError as exc:
                            st.error(exc.message)

            if can_lifecycle_edit:
                with st.expander("Inter-Company Employee Transfer (Two-Company Authorized)"):
                    try:
                        elig_cos = api_get("/dashboard/company-transfers/eligible-companies", token=token) or []
                        transfers = api_get("/dashboard/company-transfers", token=token) or {"outgoing": [], "incoming": []}
                    except ApiError:
                        elig_cos = []
                        transfers = {"outgoing": [], "incoming": []}

                    if elig_cos:
                        with st.form("inter_company_transfer_form", clear_on_submit=True):
                            ict_emp = st.selectbox("Employee to Transfer Out", list(e_map.keys()), key="ict_emp")
                            dest_opts = {f"{c['company_name']} ({c['company_code']})": c["id"] for c in elig_cos}
                            ict_dest = st.selectbox("Destination Approved Company", list(dest_opts.keys()), key="ict_dest")
                            ict_reason = st.text_input("Transfer Authorization Reason *", key="ict_reason")
                            ict_pw = st.text_input("Confirm Company Admin Password *", type="password", key="ict_pw")
                            if st.form_submit_button("Initiate Authorized Transfer", type="primary"):
                                try:
                                    tres = api_post(
                                        "/dashboard/company-transfers",
                                        {
                                            "user_id": e_map[ict_emp]["id"],
                                            "to_company_id": dest_opts[ict_dest],
                                            "reason": ict_reason,
                                        },
                                        token=token,
                                        extra_headers={"X-Confirm-Password": ict_pw},
                                    )
                                    st.success(tres.get("message"))
                                    st.rerun()
                                except ApiError as exc:
                                    st.error(exc.message)
                    else:
                        st.caption("No other approved companies available for inter-company transfer.")

                    inc_list = [r for r in (transfers.get("incoming") or []) if r["status"] == "Pending_Destination"]
                    if inc_list:
                        st.markdown("###### Incoming Transfer Requests Awaiting Your Authorization")
                        inc_pw = st.text_input("Confirm Password to Approve/Reject Incoming Transfer", type="password", key="ict_inc_pw")
                        for ir in inc_list:
                            st.markdown(f"**#{ir['id']} {ir['employee_name']}** ({ir['employee_email']}) from **{ir['from_company_name']}** — _{ir['reason']}_")
                            ic1, ic2 = st.columns(2)
                            if ic1.button("Approve Incoming Transfer", key=f"btn_ict_app_{ir['id']}", type="primary"):
                                try:
                                    res = api_post(f"/dashboard/company-transfers/{ir['id']}/decision", {"decision": "Approved"}, token=token, extra_headers={"X-Confirm-Password": inc_pw})
                                    st.success(res.get("message"))
                                    st.rerun()
                                except ApiError as exc:
                                    st.error(exc.message)
                            if ic2.button("Reject Incoming Transfer", key=f"btn_ict_rej_{ir['id']}"):
                                try:
                                    res = api_post(f"/dashboard/company-transfers/{ir['id']}/decision", {"decision": "Rejected"}, token=token, extra_headers={"X-Confirm-Password": inc_pw})
                                    st.warning(res.get("message"))
                                    st.rerun()
                                except ApiError as exc:
                                    st.error(exc.message)

                with st.expander("Company Admin Ownership Transfer"):
                    own_candidates = {k: v for k, v in e_map.items() if v.get("approval_status") == "Approved" and v.get("is_active")}
                    if own_candidates:
                        with st.form("ownership_transfer_form", clear_on_submit=True):
                            ok_sel = st.selectbox("Select New Company Admin", list(own_candidates.keys()), key="own_tgt")
                            step_role = st.selectbox("Your Role After Transfer", ["Admin", "User"], key="own_step_role")
                            own_reason = st.text_input("Ownership Transfer Reason *", key="own_reason")
                            own_pw = st.text_input("Confirm Current Password *", type="password", key="own_pw")
                            if st.form_submit_button("Transfer Company Admin Ownership", type="primary"):
                                try:
                                    ores = api_post(
                                        "/dashboard/ownership/transfer",
                                        {
                                            "target_user_id": own_candidates[ok_sel]["id"],
                                            "step_down_to_role": step_role,
                                            "reason": own_reason,
                                        },
                                        token=token,
                                        extra_headers={"X-Confirm-Password": own_pw},
                                    )
                                    st.success(ores.get("message"))
                                    st.rerun()
                                except ApiError as exc:
                                    st.error(exc.message)
                    else:
                        st.caption("No eligible active approved members found.")

    if can_lifecycle_edit:
        with st.expander("Add New Employee / Admin / Company Admin"):
            with st.form("add_emp_form", clear_on_submit=True):
                c1, c2 = st.columns(2)
                fn = c1.text_input("Full Name *")
                em = c2.text_input("Email ID *")
                ph = c1.text_input("Phone Number *")
                dp = c2.text_input("Department")
                dg = c1.text_input("Designation")
                rl = c2.selectbox("Role", ["User", "Premium_User", "Developer", "Admin", "Company_Admin", "Guest"])
                sh = c1.selectbox("Assigned Shift", list(shift_opts.keys()), key="add_emp_shift")
                pw = c2.text_input("Temporary Password *", type="password")
                jd_add = c1.date_input("Joining Date", value=date.today(), key="add_emp_jdate")
                if st.form_submit_button("Create Employee", type="primary"):
                    try:
                        res = api_post(
                            "/dashboard/employees",
                            {
                                "full_name": fn,
                                "email": em,
                                "phone_number": ph,
                                "department": dp,
                                "designation": dg or None,
                                "shift_id": shift_opts[sh],
                                "role": rl,
                                "joining_date": str(jd_add) if jd_add else None,
                                "password": pw,
                                "approval_status": "Approved",
                            },
                            token=token,
                        )
                        st.success(res.get("message"))
                        st.rerun()
                    except ApiError as exc:
                        st.error(exc.message)

    with st.expander("Department Transfer History"):
        try:
            tr_logs = api_get("/dashboard/department-transfers", token=token)
            if tr_logs:
                st.dataframe(pd.DataFrame(tr_logs), use_container_width=True, hide_index=True)
            else:
                st.caption("No department transfers recorded yet.")
        except ApiError as exc:
            st.error(exc.message)

    if can_lifecycle_edit:
        with st.expander("Bulk Employee Registration (CSV / Excel)"):
            st.caption("Upload a .csv or .xlsx with columns: full_name, email, phone_number, department, designation, role, employee_code, shift_name, joining_date, password. Employees must still enroll biometrics via live 5-pose scanner.")
            bulk_file = st.file_uploader("Upload Employee File", type=["csv", "xlsx"], key="bulk_emp_file")
            if bulk_file is not None:
                bc1, bc2 = st.columns(2)
                if bc1.button("Preview & Validate File", key="btn_bulk_preview"):
                    try:
                        prev = api_upload_file(
                            "/dashboard/employees/bulk-preview",
                            "file",
                            bulk_file.name,
                            bulk_file.getvalue(),
                            content_type=bulk_file.type or "application/octet-stream",
                            token=token,
                            method="POST",
                        )
                        st.session_state["bulk_preview_res"] = prev
                    except ApiError as exc:
                        st.error(exc.message)
                if bc2.button("Confirm Bulk Import", key="btn_bulk_import", type="primary"):
                    try:
                        imp = api_upload_file(
                            "/dashboard/employees/bulk-import",
                            "file",
                            bulk_file.name,
                            bulk_file.getvalue(),
                            content_type=bulk_file.type or "application/octet-stream",
                            token=token,
                            method="POST",
                        )
                        st.success(f"Imported {imp.get('imported_count', 0)} employee(s); {imp.get('error_count', 0)} row(s) skipped.")
                        st.session_state.pop("bulk_preview_res", None)
                        st.rerun()
                    except ApiError as exc:
                        st.error(exc.message)
            prev_res = st.session_state.get("bulk_preview_res")
            if prev_res:
                st.info(f"Valid: {prev_res.get('valid_count', 0)} | Errors: {prev_res.get('error_count', 0)}")
                if prev_res.get("valid_preview"):
                    st.dataframe(pd.DataFrame(prev_res["valid_preview"]), use_container_width=True, hide_index=True)
                if prev_res.get("errors"):
                    st.error("Validation Errors")
                    st.dataframe(pd.DataFrame(prev_res["errors"]), use_container_width=True, hide_index=True)


def _render_attendance_rules_editor(token: str) -> None:
    try:
        rule = api_get("/dashboard/rules", token=token) or {}
    except ApiError as exc:
        st.error(exc.message)
        return

    st_parts = [int(x) for x in (rule.get("shift_start_time") or "09:00").split(":")]
    en_parts = [int(x) for x in (rule.get("shift_end_time") or "18:00").split(":")]
    with st.form("rules_form"):
        rname = st.text_input("Rule Name", value=rule.get("rule_name", "Standard Attendance Rule"))
        c1, c2, c3 = st.columns(3)
        st_time = c1.time_input("Shift Start Time", value=time(st_parts[0], st_parts[1]))
        en_time = c2.time_input("Shift End Time", value=time(en_parts[0], en_parts[1]))
        grace = c3.number_input("Grace Period (min)", min_value=0, max_value=180, value=int(rule.get("grace_period_minutes", 15)))
        c4, c5, c6 = st.columns(3)
        early = c4.number_input("Early Departure (min)", min_value=0, max_value=180, value=int(rule.get("early_departure_minutes", 15)))
        min_hrs = c5.number_input("Min Working Hours", min_value=1.0, max_value=24.0, value=float(rule.get("min_working_hours", 8.0)))
        pts = c6.number_input("Leave Credit Points", min_value=0.0, max_value=10.0, value=float(rule.get("leave_credit_points", 1.0)))
        overnight = st.checkbox("Shift crosses midnight (overnight)", value=bool(rule.get("crosses_midnight", False)))
        cur_off = [d.strip() for d in (rule.get("weekly_off_days") or "Sun").split(",") if d.strip()]
        day_choices = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
        sel_off = st.multiselect("Weekly Off Days", day_choices, default=[d for d in cur_off if d in day_choices] or ["Sun"])
        desc = st.text_area("Rule Description", value=rule.get("rule_description") or "")
        if st.form_submit_button("Save Attendance Rules", type="primary"):
            try:
                res = api_put(
                    "/dashboard/rules",
                    {
                        "rule_name": rname,
                        "shift_start_time": st_time.strftime("%H:%M:%S"),
                        "shift_end_time": en_time.strftime("%H:%M:%S"),
                        "grace_period_minutes": int(grace),
                        "early_departure_minutes": int(early),
                        "min_working_hours": float(min_hrs),
                        "crosses_midnight": overnight,
                        "weekly_off_days": ", ".join(sel_off) or "Sun",
                        "allow_multiple_stays": True,
                        "leave_credit_points": float(pts),
                        "rule_description": desc,
                    },
                    token=token,
                )
                st.success(res.get("message"))
            except ApiError as exc:
                st.error(exc.message)


def _render_shift_manager(token: str) -> None:
    try:
        shifts = api_get("/dashboard/shifts", token=token)
        if shifts:
            st.dataframe(pd.DataFrame(shifts), use_container_width=True, hide_index=True)
    except ApiError as exc:
        st.error(exc.message)

    with st.form("shift_create_form", clear_on_submit=True):
        st.markdown("##### Add New Shift")
        sc1, sc2 = st.columns(2)
        sname = sc1.text_input("Shift Name", placeholder="Morning / Night Shift")
        scat = sc2.selectbox("Shift Category", ["Morning", "Evening", "Night", "General", "Custom"])
        c1, c2, c3 = st.columns(3)
        st_t = c1.time_input("Start Time", value=time(9, 0))
        en_t = c2.time_input("End Time", value=time(18, 0))
        gp = c3.number_input("Grace (min)", min_value=0, max_value=180, value=15)
        c4, c5, c6 = st.columns(3)
        min_h = c4.number_input("Full-Day Hours", min_value=1.0, max_value=24.0, value=8.0)
        half_h = c5.number_input("Half-Day Hours", min_value=0.5, max_value=12.0, value=4.0)
        off_days = c6.multiselect("Weekly Off", ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"], default=["Sun"], key="sh_off_days")
        overnight = st.checkbox("Crosses midnight")
        is_def = st.checkbox("Set as Default Company Shift")
        if st.form_submit_button("Create Shift", type="primary"):
            try:
                res = api_post(
                    "/dashboard/shifts",
                    {
                        "shift_name": sname,
                        "shift_category": scat,
                        "start_time": st_t.strftime("%H:%M:%S"),
                        "end_time": en_t.strftime("%H:%M:%S"),
                        "grace_period_minutes": int(gp),
                        "early_departure_minutes": int(gp),
                        "min_working_hours": float(min_h),
                        "half_day_hours": float(half_h),
                        "crosses_midnight": overnight,
                        "weekly_off_days": ", ".join(off_days) or "Sun",
                        "is_default": is_def,
                    },
                    token=token,
                )
                st.success(res.get("message"))
                st.rerun()
            except ApiError as exc:
                st.error(exc.message)


def _render_scanner_manager(token: str) -> None:
    st.markdown("##### Authorized Company Scanners & Connectivity")
    try:
        scanners = api_get("/dashboard/scanners", token=token)
        if scanners:
            st.dataframe(pd.DataFrame(scanners), use_container_width=True, hide_index=True)
            sc_map = {f"{s['scanner_code']} — {s['scanner_name']} [{s['connectivity']}]": s for s in scanners}
            sel_sc = st.selectbox("Manage Registered Scanner", list(sc_map.keys()), key="mgmt_scanner_sel")
            sc_obj = sc_map[sel_sc]
            c1, c2 = st.columns(2)
            if sc_obj["is_active"]:
                if c1.button("Deactivate Scanner", key="btn_deact_sc"):
                    api_put(f"/dashboard/scanners/{sc_obj['id']}", {"is_active": False}, token=token)
                    st.warning("Scanner deactivated.")
                    st.rerun()
            else:
                if c1.button("Activate Scanner", key="btn_act_sc", type="primary"):
                    api_put(f"/dashboard/scanners/{sc_obj['id']}", {"is_active": True}, token=token)
                    st.success("Scanner activated.")
                    st.rerun()
        else:
            st.info("No dedicated scanners registered yet. Register one below for multi-terminal tracking.")
    except ApiError as exc:
        st.error(exc.message)

    with st.form("register_scanner_form", clear_on_submit=True):
        st.markdown("##### Register New Authorized Scanner")
        rc1, rc2 = st.columns(2)
        sc_name = rc1.text_input("Scanner Name *", placeholder="Main Lobby Terminal")
        sc_loc = rc2.text_input("Physical Location", placeholder="Building A — Reception")
        if st.form_submit_button("Register Scanner", type="primary"):
            try:
                res = api_post("/dashboard/scanners", {"scanner_name": sc_name, "location": sc_loc or None}, token=token)
                st.success(res.get("message"))
                st.code(f"Scanner Code: {res['scanner_code']}\nOne-Time Secret: {res['scanner_secret']}")
            except ApiError as exc:
                st.error(exc.message)


def _render_company_settings(token: str) -> None:
    try:
        ov = api_get("/dashboard/overview", token=token)
    except ApiError as exc:
        st.error(exc.message)
        return
    comp = ov.get("company", {})
    with st.form("comp_settings_form"):
        cname = st.text_input("Company Name", value=comp.get("company_name", ""))
        tz = st.text_input("Timezone", value=comp.get("timezone", "Asia/Kolkata"))
        sc_en = st.checkbox("Enable Company Face Scanner", value=bool(comp.get("scanner_enabled", True)))
        if st.form_submit_button("Save Company Settings", type="primary"):
            try:
                res = api_put("/dashboard/settings", {"company_name": cname, "timezone": tz, "scanner_enabled": sc_en}, token=token)
                st.success(res.get("message"))
            except ApiError as exc:
                st.error(exc.message)


def _render_user_detail_and_role_conversion(
    user_id: int,
    *,
    token: str,
) -> None:
    """User Details, inline Pending Approval Actions, Role Conversion Dialog, and Conversion History."""
    base_prefix = "/dashboard"

    if st.button("← Back to List", key="btn_part_back_to_list"):
        st.session_state.pop("part_selected_user_id", None)
        st.session_state.pop("part_confirm_conv", None)
        st.rerun()

    try:
        detail = api_get(f"{base_prefix}/users/{user_id}", token=token)
    except ApiError as exc:
        st.error(exc.message)
        return

    u = detail["user"]
    allowed_targets = detail.get("allowed_target_roles", [])
    role_perms = detail.get("role_permissions", {})
    history = detail.get("conversion_history", [])

    status_pill = (
        '<span class="pill pill-green">Approved</span>'
        if u["approval_status"] == "Approved"
        else (
            '<span class="pill pill-red">Rejected</span>'
            if u["approval_status"] == "Rejected"
            else '<span class="pill" style="background:rgba(245,158,11,0.14);color:#D97706;">Pending</span>'
        )
    )
    acct_st = u.get("account_status") or ("Active" if u.get("is_active") and u.get("approval_status") == "Approved" else u.get("approval_status", "Pending"))
    active_pill = (
        f'<span class="pill pill-green">Account: {html.escape(str(acct_st))}</span>'
        if acct_st == "Active"
        else f'<span class="pill pill-red">Account: {html.escape(str(acct_st))}</span>'
    )
    st.markdown(
        f"""
        <div class="fa-card" style="padding:18px 22px;margin-bottom:12px;">
          <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:10px;">
            <div>
              <div style="font-size:12px;font-weight:700;color:var(--fa-text-secondary);text-transform:uppercase;">
                User #{u['id']} • {html.escape(u.get('employee_code') or 'No Code')}
              </div>
              <h3 style="margin:4px 0;color:var(--fa-text-primary);font-weight:800;">{html.escape(u['full_name'])}</h3>
              <div style="font-size:13px;color:var(--fa-text-secondary);">
                {html.escape(u['email'])} • Phone: <b>{html.escape(u.get('phone_number') or '—')}</b>
              </div>
            </div>
            <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap;">
              <span class="pill pill-blue">{html.escape(u['role'].replace('_', ' '))}</span>
              {status_pill}
              {active_pill}
            </div>
          </div>
        </div>
        """,
        unsafe_allow_html=True,
    )

    m1, m2, m3, m4 = st.columns(4)
    m1.metric("Company", f"{u.get('company_name') or 'Independent'} (#{u.get('company_id') or '—'})")
    m2.metric("Registered", (u.get("created_at") or "—")[:10])
    m3.metric("Last Login", (u.get("last_login_at") or "Never")[:19].replace("T", " "))
    m4.metric("Attendance Logs", u.get("attendance_count", 0))

    st.caption(
        f"Department: **{u.get('department') or '—'}** | "
        f"Designation: **{u.get('designation') or '—'}** | "
        f"Face Enrolled: **{'Yes' if u.get('face_enrolled') else 'No'}** | "
        f"Approved By: **{u.get('approved_by_name') or '—'}** ({(u.get('approved_at') or '—')[:16].replace('T', ' ')})"
    )
    if u.get("rejection_reason"):
        st.warning(
            f"Rejection Reason ({u.get('rejected_by_name') or 'Admin'} at "
            f"{(u.get('rejected_at') or '')[:16].replace('T', ' ')}): {u['rejection_reason']}"
        )

    # Approval / Rejection Controls for Pending / Reviewable accounts
    if u["approval_status"] in ("Pending", "Rejected"):
        st.markdown("#### Registration Approval Decision")
        app_reason = st.text_input("Approval / Rejection Note (optional)", key=f"det_app_note_{user_id}")
        ver_ok = st.checkbox(
            "I verified applicant identity, face enrollment & company association",
            value=bool(u.get("face_enrolled")),
            key=f"det_verify_chk_{user_id}",
        )
        ac1, ac2 = st.columns(2)
        if u["approval_status"] != "Approved" and ac1.button("Approve Registration", key=f"det_btn_approve_{user_id}", type="primary", use_container_width=True):
            try:
                res = api_post(
                    f"{base_prefix}/users/{user_id}/approve",
                    {"reason": app_reason or None, "verification_confirmed": bool(ver_ok)},
                    token=token,
                )
                st.success(res.get("message", "Account approved."))
                st.rerun()
            except ApiError as exc:
                st.error(exc.message)
        if u["approval_status"] != "Rejected" and ac2.button("Reject Registration", key=f"det_btn_reject_{user_id}", use_container_width=True):
            try:
                res = api_post(f"{base_prefix}/users/{user_id}/reject", {"reason": app_reason or None}, token=token)
                st.warning(res.get("message", "Account rejected."))
                st.rerun()
            except ApiError as exc:
                st.error(exc.message)

    # Account Lifecycle Actions (Suspend / Deactivate with Attendance Preservation / Reactivate)
    st.markdown("#### Account Lifecycle Status Actions")
    lc_reason = st.text_input("Lifecycle Reason *", key=f"det_lc_reason_{user_id}", placeholder="e.g., Completed internship / Resigned / Policy hold")
    lc_cat = st.selectbox("Deactivation Category", ["Resigned", "Retired", "Completed_Intern", "Other"], key=f"det_lc_cat_{user_id}")
    lc1, lc2, lc3 = st.columns(3)
    if lc1.button("Suspend Account", key=f"det_btn_susp_{user_id}", use_container_width=True):
        try:
            res = api_post(f"{base_prefix}/users/{user_id}/suspend", {"reason": lc_reason}, token=token)
            st.warning(res.get("message"))
            st.rerun()
        except ApiError as exc:
            st.error(exc.message)
    if lc2.button("Deactivate (Preserve Attendance)", key=f"det_btn_deact_{user_id}", use_container_width=True):
        try:
            res = api_post(
                f"{base_prefix}/users/{user_id}/deactivate",
                {"reason": lc_reason, "deactivation_category": lc_cat},
                token=token,
            )
            st.warning(res.get("message"))
            st.rerun()
        except ApiError as exc:
            st.error(exc.message)
    if lc3.button("Reactivate Account", key=f"det_btn_react_{user_id}", type="primary", use_container_width=True):
        try:
            res = api_post(f"{base_prefix}/users/{user_id}/reactivate", {"reason": lc_reason}, token=token)
            st.success(res.get("message"))
            st.rerun()
        except ApiError as exc:
            st.error(exc.message)

    st.markdown("---")
    st.markdown("#### Role Conversion Management")
    rc1, rc2 = st.columns(2)
    with rc1:
        st.info(f"**Current Role:** {u['role'].replace('_', ' ')}\n\n{u.get('permissions_summary', '')}")
    if not allowed_targets:
        with rc2:
            st.warning("Your current role does not have permission to convert this user's role.")
    else:
        with rc2:
            target_role = st.selectbox(
                "New Role",
                options=allowed_targets,
                format_func=lambda r: r.replace("_", " "),
                key=f"conv_target_role_{user_id}",
            )
            st.caption(f"**New Permissions Summary:** {role_perms.get(target_role, '')}")

        conv_reason = st.text_input(
            "Conversion Reason *",
            placeholder="e.g., Promoted to full-time developer / upgraded membership",
            key=f"conv_reason_{user_id}",
        )
        if st.button("Confirm Conversion", key=f"btn_prep_conv_{user_id}", type="primary"):
            if not conv_reason or len(conv_reason.strip()) < 3:
                st.error("Please enter a conversion reason (at least 3 characters).")
            else:
                st.session_state["part_confirm_conv"] = {
                    "user_id": user_id,
                    "user_name": u["full_name"],
                    "current_role": u["role"],
                    "new_role": target_role,
                    "reason": conv_reason.strip(),
                }
                st.rerun()

        pending_conv = st.session_state.get("part_confirm_conv")
        if pending_conv and pending_conv.get("user_id") == user_id:
            st.markdown(
                f"""
                <div class="decision-card">
                  <div class="decision-title">Confirm Role Conversion</div>
                  <div class="decision-sub">
                    User: <b>{html.escape(pending_conv['user_name'])}</b><br/>
                    Current Role: <b>{html.escape(pending_conv['current_role'].replace('_', ' '))}</b> &rarr;
                    New Role: <b>{html.escape(pending_conv['new_role'].replace('_', ' '))}</b><br/>
                    Reason: <b>{html.escape(pending_conv['reason'])}</b><br/>
                    <span style="font-size:12px;">Existing user ID, attendance records, and face embeddings remain preserved; active sessions refresh immediately.</span>
                  </div>
                </div>
                """,
                unsafe_allow_html=True,
            )
            cc1, cc2 = st.columns(2)
            if cc1.button("Confirm Role Conversion", key=f"btn_exec_conv_{user_id}", type="primary", use_container_width=True):
                try:
                    cres = api_post(
                        f"{base_prefix}/users/{user_id}/convert-role",
                        {"new_role": pending_conv["new_role"], "reason": pending_conv["reason"]},
                        token=token,
                        extra_headers=None,
                    )
                    st.session_state.pop("part_confirm_conv", None)
                    st.success(cres.get("message", "Role converted successfully."))
                    st.rerun()
                except ApiError as exc:
                    st.error(exc.message)
            if cc2.button("Cancel", key=f"btn_cancel_conv_{user_id}", use_container_width=True):
                st.session_state.pop("part_confirm_conv", None)
                st.rerun()

    st.markdown("#### Role Conversion History")
    if history:
        st.dataframe(pd.DataFrame(history), use_container_width=True, hide_index=True)
    else:
        render_empty_state("No Role Conversions Recorded", "Role transitions performed on this account appear here with actor and reason.")


def _render_participation_interactive_hub(
    stats_counts: dict,
    *,
    token: str,
) -> None:
    """Interactive 7-card Participation overview + Directory + Approvals + Role Conversion (6-Role Architecture)."""
    base_prefix = "/dashboard"

    if "part_active_card" not in st.session_state:
        st.session_state["part_active_card"] = "total_users"
        st.session_state["part_role_filter"] = "All"
        st.session_state["part_approval_filter"] = "All"
        st.session_state["part_active_filter"] = "All"
        st.session_state["part_company_filter"] = None
        st.session_state["part_page"] = 1

    cards_row1 = [
        ("total_users", "Total Users", stats_counts.get("total_users", 0), "All company accounts", "stat-blue", "All", "All"),
        ("guests", "Total Guests", stats_counts.get("total_guests", 0), "Guest / unknown enrollments", "stat-light", "Guest", "All"),
        ("premium", "Total Premium Users", stats_counts.get("total_premium_users", 0), "ID card only tier", "stat-blue", "Premium_User", "All"),
        ("developers", "Total Developers", stats_counts.get("total_developers", 0), "Developer accounts", "stat-light", "Developer", "All"),
    ]
    cards_row2 = [
        ("admins", "Total Admins", stats_counts.get("total_admins", 0), "Admin & Company Admin", "stat-blue", "ADMINS", "All"),
        ("pending", "Pending Approvals", stats_counts.get("pending_approvals", 0), "Awaiting approval review", "stat-red", "All", "Pending"),
        ("approved", "Approved Accounts", stats_counts.get("approved_accounts", 0), "Active approved accounts", "stat-green", "All", "Approved"),
    ]

    def _draw_card_row(card_defs):
        cols = st.columns(len(card_defs))
        for idx, (ckey, label, val, sub, variant, role_f, app_f) in enumerate(card_defs):
            is_sel = st.session_state.get("part_active_card") == ckey and not st.session_state.get("part_selected_user_id")
            border_style = "border:2px solid var(--fa-primary);box-shadow:var(--fa-shadow-hover);" if is_sel else ""
            with cols[idx]:
                st.markdown(
                    f"""
                    <div class="stat-card {variant}" style="margin-bottom:6px;{border_style}">
                      <div class="stat-label">{html.escape(label)}</div>
                      <div class="stat-value">{int(val or 0)}</div>
                      <div class="stat-sub">{html.escape(sub)}</div>
                    </div>
                    """,
                    unsafe_allow_html=True,
                )
                if st.button(f"Open {label}", key=f"btn_part_card_{ckey}", use_container_width=True, type="primary" if is_sel else "secondary"):
                    st.session_state["part_active_card"] = ckey
                    st.session_state["part_role_filter"] = role_f
                    st.session_state["part_approval_filter"] = app_f
                    st.session_state["part_role_select"] = role_f
                    st.session_state["part_app_select"] = app_f
                    st.session_state["part_page"] = 1
                    st.session_state.pop("part_selected_user_id", None)
                    st.session_state.pop("part_confirm_conv", None)
                    st.rerun()

    _draw_card_row(cards_row1)
    _draw_card_row(cards_row2)

    st.markdown("---")

    # If a specific user is selected, render User Details + Role Conversion View (preserving filters!)
    sel_uid = st.session_state.get("part_selected_user_id")
    if sel_uid:
        _render_user_detail_and_role_conversion(int(sel_uid), token=token)
        return

    # Otherwise render Directory / Pending Approvals List for the active card + Search/Filters
    active_card = st.session_state.get("part_active_card", "total_users")
    card_titles = {
        "total_users": "Complete Company Accounts",
        "guests": "Guest Registrations Directory",
        "premium": "Premium Users Directory (ID Card Only)",
        "developers": "Developers Directory",
        "admins": "Authorized Administrators Directory",
        "pending": "Pending Registration Approvals Queue",
        "approved": "Approved Accounts Directory",
    }
    hd1, hd2 = st.columns([4, 1])
    with hd1:
        st.markdown(f"#### {card_titles.get(active_card, 'User Management Directory')}")
    with hd2:
        if st.button("Reset Filters", key="btn_part_reset_filters", use_container_width=True):
            st.session_state["part_active_card"] = "total_users"
            st.session_state["part_role_filter"] = "All"
            st.session_state["part_approval_filter"] = "All"
            st.session_state["part_active_filter"] = "All"
            st.session_state["part_company_filter"] = None
            st.session_state["part_filter_search"] = ""
            st.session_state["part_filter_comp_label"] = "All Companies"
            st.session_state["part_filter_sort_by"] = "created_at"
            st.session_state["part_filter_sort_dir"] = "desc"
            st.session_state["part_search_box"] = ""
            st.session_state["part_role_select"] = "All"
            st.session_state["part_app_select"] = "All"
            st.session_state["part_act_select"] = "All"
            st.session_state["part_page"] = 1
            st.rerun()

    f1, f2, f3, f4 = st.columns([2, 1.2, 1.2, 1.2])
    with f1:
        if "part_search_box" not in st.session_state and st.session_state.get("part_filter_search"):
            st.session_state["part_search_box"] = st.session_state["part_filter_search"]
        search_q = st.text_input(
            "Search by Name, Email, or User ID",
            key="part_search_box",
            placeholder="e.g. John, john@company.com, or 12",
        )
        st.session_state["part_filter_search"] = search_q
    role_opts = ["All", "Guest", "User", "Premium_User", "Developer", "ADMINS", "Admin", "Company_Admin"]
    if st.session_state.get("part_role_select") not in role_opts:
        st.session_state["part_role_select"] = st.session_state.get("part_role_filter", "All")
    with f2:
        role_f = st.selectbox("Filter Role", role_opts, key="part_role_select")
        st.session_state["part_role_filter"] = role_f

    app_opts = ["All", "Pending", "Approved", "Rejected", "Suspended"]
    if st.session_state.get("part_app_select") not in app_opts:
        st.session_state["part_app_select"] = st.session_state.get("part_approval_filter", "All")
    with f3:
        app_f = st.selectbox("Filter Approval", app_opts, key="part_app_select")
        st.session_state["part_approval_filter"] = app_f

    act_opts = ["All", "Active", "Inactive"]
    if st.session_state.get("part_act_select") not in act_opts:
        st.session_state["part_act_select"] = st.session_state.get("part_active_filter", "All")
    with f4:
        act_f = st.selectbox("Account Status", act_opts, key="part_act_select")
        st.session_state["part_active_filter"] = act_f

    s1, s2, s3 = st.columns([1.4, 1.2, 1.0])
    s1.caption("Scope: Your Company Employees Only (Tenant Isolated)")

    sort_opts = ["created_at", "full_name", "email", "role", "approval_status", "last_login_at", "id"]
    if st.session_state.get("part_sort_by_sel") not in sort_opts:
        st.session_state["part_sort_by_sel"] = st.session_state.get("part_filter_sort_by", "created_at")
    sort_by = s2.selectbox("Sort By", sort_opts, key="part_sort_by_sel")
    st.session_state["part_filter_sort_by"] = sort_by

    dir_opts = ["desc", "asc"]
    if st.session_state.get("part_sort_dir_sel") not in dir_opts:
        st.session_state["part_sort_dir_sel"] = st.session_state.get("part_filter_sort_dir", "desc")
    sort_dir = s3.selectbox("Order", dir_opts, key="part_sort_dir_sel")
    st.session_state["part_filter_sort_dir"] = sort_dir

    params = {
        "search": search_q or None,
        "role": role_f,
        "approval_status": app_f,
        "active_status": act_f,
        "sort_by": sort_by,
        "sort_dir": sort_dir,
        "page": int(st.session_state.get("part_page", 1)),
        "page_size": 10,
    }

    try:
        dir_res = api_get(f"{base_prefix}/users/directory", token=token, params=params)
    except ApiError as exc:
        st.error(exc.message)
        return

    items = dir_res.get("items", [])
    total = dir_res.get("total", 0)
    cur_page = dir_res.get("page", 1)
    total_pages = dir_res.get("total_pages", 1)

    if not items:
        render_empty_state("No Matching Users", "Adjust your search or filter selections above.")
    else:
        table_rows = [
            {
                "User ID": r["id"],
                "Full Name": r["full_name"],
                "Email": r["email"],
                "Phone": r.get("phone_number") or "—",
                "Company": f"{r.get('company_name') or 'Independent'} (#{r.get('company_id') or '—'})",
                "Role": r["role"],
                "Face Enrolled": "Enrolled" if r.get("face_enrolled") else "Not Enrolled",
                "Approval": r["approval_status"],
                "Account": r.get("account_status") or ("Active" if r["is_active"] else "Inactive"),
                "Registered": (r.get("created_at") or "—")[:10],
                "Last Login": (r.get("last_login_at") or "Never")[:16].replace("T", " "),
            }
            for r in items
        ]
        st.dataframe(pd.DataFrame(table_rows), use_container_width=True, hide_index=True)

        st.markdown("##### Quick Actions & Applicant Details")
        if active_card == "pending" or app_f == "Pending":
            rej_note = st.text_input(
                "Optional Rejection Reason (applies when clicking Reject below)",
                key="part_batch_rej_note",
                placeholder="Reason for rejecting registration request...",
            )
        else:
            rej_note = None

        for r in items:
            row_cols = st.columns([3.4, 1.1, 1.1, 1.2])
            row_cols[0].markdown(
                f"**#{r['id']} {r['full_name']}** ({r['email']}) — "
                f"`{r['role']}` • **{r['approval_status']}** • "
                f"{r.get('company_name') or 'Independent'} (#{r.get('company_id') or '—'})"
            )
            if r["approval_status"] == "Pending":
                if row_cols[1].button("Approve", key=f"btn_part_app_{r['id']}", type="primary", use_container_width=True):
                    try:
                        ares = api_post(f"{base_prefix}/users/{r['id']}/approve", {}, token=token)
                        st.success(ares.get("message", "Approved."))
                        st.rerun()
                    except ApiError as exc:
                        st.error(exc.message)
                if row_cols[2].button("Reject", key=f"btn_part_rej_{r['id']}", use_container_width=True):
                    try:
                        rres = api_post(f"{base_prefix}/users/{r['id']}/reject", {"reason": rej_note or None}, token=token)
                        st.warning(rres.get("message", "Rejected."))
                        st.rerun()
                    except ApiError as exc:
                        st.error(exc.message)
            else:
                row_cols[1].caption(r.get("phone_number") or "—")
                row_cols[2].caption((r.get("created_at") or "—")[:10])
            if row_cols[3].button("View Details", key=f"btn_part_view_{r['id']}", use_container_width=True):
                st.session_state["part_selected_user_id"] = r["id"]
                st.session_state.pop("part_confirm_conv", None)
                st.rerun()

    p1, p2, p3 = st.columns([1, 2, 1])
    with p1:
        if st.button("◀ Previous Page", key="btn_part_prev", disabled=(cur_page <= 1), use_container_width=True):
            st.session_state["part_page"] = max(1, cur_page - 1)
            st.rerun()
    with p2:
        st.caption(f"Page **{cur_page}** of **{total_pages}** • Total matching accounts: **{total}**")
    with p3:
        if st.button("Next Page ▶", key="btn_part_next", disabled=(cur_page >= total_pages), use_container_width=True):
            st.session_state["part_page"] = min(total_pages, cur_page + 1)
            st.rerun()

    with st.expander("Approval & Role Conversion Audit History"):
        try:
            ah = api_get("/dashboard/approval-history", token=token)
            rc = ah.get("role_conversions") or []
            ae = ah.get("approval_events") or []
            if rc:
                st.markdown("###### Role Conversions")
                st.dataframe(pd.DataFrame(rc), use_container_width=True, hide_index=True)
            if ae:
                st.markdown("###### Registration Approvals & Rejections")
                st.dataframe(pd.DataFrame(ae), use_container_width=True, hide_index=True)
            if not rc and not ae:
                st.caption("No approval or role conversion events recorded yet.")
        except ApiError as exc:
            st.error(exc.message)
