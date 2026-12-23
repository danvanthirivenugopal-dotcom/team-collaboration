"""
Home Page strictly following handwritten Page 1 (Default) & Page 4 (After Company Login):
- Default / Guest / Individual User:
  Hero: "Smart Attendance" + description + Logo on right
  Bottom: Left = Attendance Rule | Right top = Total Users & Total Companies | Right bottom = Recognition Performance (REAL DB stats only!)
- Company Login (handwritten Page 4):
  Hero: "Smart Attendance" + Logo
  Middle: Left = Scanner + START CAMERA SCANNER / STOP CAMERA SCANNER button + LEAVE/STAY dialog | Right = Attendance Rule
  Bottom: Total Users (This Company) | Total Attendance Marked (This Company) | Total Attendance Unmarked (This Company)
"""
import streamlit as st

from frontend.components.live_scanner_component import live_face_scanner
from frontend.components.ui_kit import render_hero_banner, render_scanner_stopped_box
from frontend.utils.api_client import PUBLIC_API_BASE_URL, ApiError, api_get, api_post
from frontend.utils.theme import get_theme


def _render_hero(subtitle_badge: str = "REAL-TIME BIOMETRIC ATTENDANCE") -> None:
    render_hero_banner(subtitle_badge=subtitle_badge)


def _render_public_home() -> None:
    _render_hero()
    try:
        stats = api_get("/public/stats")
    except ApiError as exc:
        st.error(f"Could not load live statistics from backend: {exc.message}")
        return

    perf = stats.get("recognition_performance", {})
    total_scans = perf.get("total_scans", 0)
    matched_scans = perf.get("matched_scans", 0)
    match_rate = perf.get("match_rate_percent")
    avg_sim = perf.get("average_similarity")

    left_col, right_col = st.columns([1.15, 1], gap="large")
    with left_col:
        st.markdown(
            f"""
            <div class="fa-card" style="min-height:245px;">
              <div class="fa-card-title" style="font-size:20px;margin-bottom:14px;">Attendance Rule</div>
              <p class="fa-card-text" style="font-size:15px;line-height:1.75;color:var(--fa-text-primary);">
                {stats.get('attendance_rule', '')}
              </p>
              <hr class="fa-divider" />
              <div style="font-size:13px;color:var(--fa-text-secondary);line-height:1.7;">
                • <b>First Scan (Check-In):</b> Records arrival time &amp; attendance date.<br/>
                • <b>Second Scan (Leave / Stay):</b> Displays mandatory Leave or Stay confirmation.<br/>
                • <b>Security:</b> Unknown faces never receive attendance records.
              </div>
            </div>
            """,
            unsafe_allow_html=True,
        )

    with right_col:
        r1, r2 = st.columns(2)
        with r1:
            st.markdown(
                f"""
                <div class="stat-card stat-blue">
                  <div class="stat-label">Total Users</div>
                  <div class="stat-value">{stats.get('total_users', 0)}</div>
                  <div class="stat-sub">Active database accounts</div>
                </div>
                """,
                unsafe_allow_html=True,
            )
        with r2:
            st.markdown(
                f"""
                <div class="stat-card stat-light">
                  <div class="stat-label">Total Companies</div>
                  <div class="stat-value">{stats.get('total_companies', 0)}</div>
                  <div class="stat-sub">Approved organizations</div>
                </div>
                """,
                unsafe_allow_html=True,
            )

        if total_scans > 0 and match_rate is not None:
            perf_value = f"{match_rate:.1f}%"
            perf_sub = f"{matched_scans} matched / {total_scans} total scans"
            if avg_sim is not None:
                perf_sub += f" • Avg cosine similarity: {avg_sim:.3f}"
        else:
            perf_value = "No scans yet"
            perf_sub = "Live recognition metrics appear after real scans are processed."

        st.markdown(
            f"""
            <div class="stat-card stat-green">
              <div class="stat-label">Recognition Performance</div>
              <div class="stat-value" style="font-size:26px;">{perf_value}</div>
              <div class="stat-sub">{perf_sub}</div>
            </div>
            """,
            unsafe_allow_html=True,
        )


def _render_company_home_with_scanner() -> None:
    user = st.session_state["user"]
    token = st.session_state["token"]
    company_name = user.get("company_name") or "Authorized Company Scanner"
    _render_hero(subtitle_badge=f"AUTHORIZED SCANNER • {company_name.upper()}")

    try:
        status_data = api_get("/scanner/status", token=token)
    except ApiError as exc:
        st.error(f"Scanner status error: {exc.message}")
        return

    engine = status_data.get("engine", {})
    stats = status_data.get("stats", {})
    rule = status_data.get("attendance_rule")

    left_col, right_col = st.columns([1.2, 1], gap="large")

    with left_col:
        st.markdown("### Live Face Attendance Scanner")

        if not engine.get("recognition_ready"):
            detail = (engine.get("insightface_arcface") or {}).get("detail", "InsightFace/ArcFace not loaded.")
            st.warning(
                f"**Face recognition engine unavailable:** {detail}\n\n"
                "Per system rules, simulated face recognition is disabled. "
                "Install `insightface` and `onnxruntime` to enable live 512-D recognition."
            )

        scanners_list = status_data.get("scanners") or []
        selected_scanner_code = None
        if scanners_list:
            scanner_opts = {"Default Company Terminal": None}
            for sc in scanners_list:
                loc_str = f" ({sc['location']})" if sc.get("location") else ""
                scanner_opts[f"{sc['scanner_code']} — {sc['scanner_name']}{loc_str}"] = sc["scanner_code"]
            chosen_sc_label = st.selectbox("Authorized Scanner Terminal", list(scanner_opts.keys()), key="company_scanner_terminal")
            selected_scanner_code = scanner_opts[chosen_sc_label]

        # Toggle button matching handwritten Page 4 exactly!
        scanner_active = st.session_state.get("scanner_active", False)
        toggle_label = "STOP CAMERA SCANNER" if scanner_active else "START CAMERA SCANNER"
        toggle_type = "secondary" if scanner_active else "primary"
        if st.button(toggle_label, key="toggle_company_scanner", type=toggle_type, use_container_width=True):
            if not scanner_active:
                try:
                    s_res = api_post("/scanner/session/start", {"scanner_code": selected_scanner_code}, token=token)
                    st.session_state["scanner_session_id"] = s_res.get("scanner_session_id")
                except ApiError as exc:
                    st.error(exc.message)
                    return
                st.session_state["scanner_active"] = True
                st.session_state["att_scan_nonce"] = st.session_state.get("att_scan_nonce", 0) + 1
                st.session_state.pop("last_scan_result", None)
                st.session_state.pop("last_scan_error", None)
                if selected_scanner_code:
                    try:
                        api_post("/scanner/heartbeat", {"scanner_code": selected_scanner_code}, token=token)
                    except ApiError:
                        pass
            else:
                cur_sid = st.session_state.pop("scanner_session_id", None)
                if cur_sid:
                    try:
                        api_post("/scanner/session/stop", {"scanner_session_id": cur_sid, "reason": "manual_stop"}, token=token)
                    except ApiError:
                        pass
                st.session_state["scanner_active"] = False
            st.session_state.pop("pending_decision", None)
            st.rerun()

        if st.session_state.get("scanner_active", False) and not st.session_state.get("pending_decision"):
            scan_evt = live_face_scanner(
                mode="attendance",
                api_base_url=PUBLIC_API_BASE_URL,
                theme=get_theme(),
                auth_token=token,
                scanner_code=selected_scanner_code,
                scanner_session_id=st.session_state.get("scanner_session_id"),
                scan_nonce=st.session_state.get("att_scan_nonce", 1),
                key="company_live_attendance_scanner",
            )
            if isinstance(scan_evt, dict) and scan_evt.get("event") == "unknown_face_detected":
                st.session_state["scanner_active"] = False
                reg_cid = scan_evt.get("company_id") or user.get("company_id")
                reg_cname = scan_evt.get("company_name") or user.get("company_name") or "Authorized Company"
                st.session_state["guest_reg_from_scanner"] = True
                st.session_state["guest_reg_company_id"] = reg_cid
                st.session_state["guest_reg_company_name"] = reg_cname
                st.session_state["guest_reg_notification"] = (
                    f"Unknown Person detected at **{reg_cname}** attendance scanner. "
                    "Attendance was NOT marked. Complete the 3-step registration below for Admin verification & approval."
                )
                st.session_state["reg_step"] = 1
                st.session_state["reg_basic"] = {}
                st.session_state.pop("reg_enrollment_token", None)
                st.session_state.pop("reg_enrollment_done", None)
                st.toast(f"Unknown Person detected at {reg_cname}. Opening Guest Registration...")
                st.session_state["page"] = "Register"
                st.rerun()
        elif not st.session_state.get("pending_decision"):
            render_scanner_stopped_box(
                "Click <b>START CAMERA SCANNER</b> above to activate live browser face attendance."
            )

        # Mandatory Second-Scan LEAVE / STAY Confirmation Dialog
        pending = st.session_state.get("pending_decision")
        if pending:
            st.markdown(
                f"""
                <div class="decision-card">
                  <div class="decision-title">{pending.get('headline')}</div>
                  <div class="decision-sub">
                    Company: <b>{pending.get('company_name')}</b> | Checked in at: <b>{pending.get('check_in_time', '')[:19].replace('T', ' ')}</b>
                  </div>
                </div>
                """,
                unsafe_allow_html=True,
            )
            dc1, dc2 = st.columns(2)
            with dc1:
                if st.button("LEAVE", key="btn_scan_leave", type="primary", use_container_width=True):
                    try:
                        res = api_post(
                            "/scanner/decision",
                            {
                                "attendance_id": pending["attendance_id"],
                                "decision": "LEAVE",
                                "decision_token": pending["decision_token"],
                            },
                            token=token,
                        )
                        st.session_state["last_scan_result"] = res
                        st.session_state.pop("pending_decision", None)
                        st.rerun()
                    except ApiError as exc:
                        st.error(exc.message)
            with dc2:
                if st.button("STAY", key="btn_scan_stay", use_container_width=True):
                    try:
                        res = api_post(
                            "/scanner/decision",
                            {
                                "attendance_id": pending["attendance_id"],
                                "decision": "STAY",
                                "decision_token": pending["decision_token"],
                            },
                            token=token,
                        )
                        st.session_state["last_scan_result"] = res
                        st.session_state.pop("pending_decision", None)
                        st.rerun()
                    except ApiError as exc:
                        st.error(exc.message)

        # Last scan success / error feedback
        if st.session_state.get("last_scan_result"):
            res = st.session_state["last_scan_result"]
            st.success(f"**{res.get('headline', '')}**\n\n{res.get('message', '')}")
            st.session_state.pop("last_scan_error", None)
            if st.button("Scan Next Employee", key="btn_scan_next", type="primary"):
                st.session_state.pop("last_scan_result", None)
                st.session_state["scanner_active"] = True
                st.session_state["att_scan_nonce"] = st.session_state.get("att_scan_nonce", 0) + 1
                st.rerun()
        if st.session_state.get("last_scan_error"):
            st.error(st.session_state["last_scan_error"])
            if st.button("Clear message", key="clear_scan_err"):
                st.session_state.pop("last_scan_error", None)
                st.rerun()

    with right_col:
        if rule:
            st.markdown(
                f"""
                <div class="fa-card" style="min-height:260px;">
                  <div class="fa-card-title" style="font-size:20px;">Attendance Rule</div>
                  <div style="font-size:14px;color:var(--fa-primary);font-weight:700;margin-bottom:10px;">{rule.get('rule_name')}</div>
                  <p class="fa-card-text" style="margin-bottom:12px;">{rule.get('rule_description') or ''}</p>
                  <div style="font-size:14px;color:var(--fa-text-primary);line-height:1.9;">
                    • <b>Shift Time:</b> {rule.get('shift_start_time')} – {rule.get('shift_end_time')}{' (Overnight)' if rule.get('crosses_midnight') else ''}<br/>
                    • <b>Grace Period:</b> {rule.get('grace_period_minutes')} min<br/>
                    • <b>Early Departure Threshold:</b> {rule.get('early_departure_minutes')} min<br/>
                    • <b>Minimum Working Hours:</b> {rule.get('min_working_hours')} hrs<br/>
                    • <b>Weekly Off Days:</b> {rule.get('weekly_off_days', 'Sun')}
                  </div>
                </div>
                """,
                unsafe_allow_html=True,
            )
        else:
            st.markdown(
                """
                <div class="fa-card">
                  <div class="fa-card-title" style="font-size:20px;">Attendance Rule</div>
                  <p class="fa-card-text">No company attendance rule configured yet. Set shift timing inside Dashboard → Settings.</p>
                </div>
                """,
                unsafe_allow_html=True,
            )

    # Handwritten Page 4: Bottom 3 Company Summary Cards
    st.markdown("<div style='height:8px;'></div>", unsafe_allow_html=True)
    b1, b2, b3 = st.columns(3)
    with b1:
        st.markdown(
            f"""
            <div class="stat-card stat-blue">
              <div class="stat-label">Total Users (This Company)</div>
              <div class="stat-value">{stats.get('total_users', 0)}</div>
              <div class="stat-sub">Approved active employees</div>
            </div>
            """,
            unsafe_allow_html=True,
        )
    with b2:
        st.markdown(
            f"""
            <div class="stat-card stat-green">
              <div class="stat-label">Total Attendance Marked</div>
              <div class="stat-value">{stats.get('marked_today', 0)}</div>
              <div class="stat-sub">Date: {stats.get('date', '')}</div>
            </div>
            """,
            unsafe_allow_html=True,
        )
    with b3:
        st.markdown(
            f"""
            <div class="stat-card stat-red">
              <div class="stat-label">Total Attendance Unmarked</div>
              <div class="stat-value">{stats.get('unmarked_today', 0)}</div>
              <div class="stat-sub">Remaining for today</div>
            </div>
            """,
            unsafe_allow_html=True,
        )


def render_home_page() -> None:
    user = st.session_state.get("user")
    is_scanner_authorized = bool(
        user
        and user.get("company_id")
        and user.get("role") in ("Admin", "Company_Admin")
    )
    if is_scanner_authorized:
        _render_company_home_with_scanner()
    else:
        _render_public_home()
