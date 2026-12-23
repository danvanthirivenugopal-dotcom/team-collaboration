"""Digital Employee / Company Admin Smart ID Card & Synchronized Profile Photo Controls."""
import html
from typing import Optional
import streamlit as st

from frontend.utils.api_client import (
    ApiError,
    api_delete,
    api_get,
    api_upload_file,
    fetch_authenticated_image_data_uri,
    invalidate_profile_image_cache,
)


def render_id_card(user: dict, today_status: str = "Not Marked", token: Optional[str] = None) -> None:
    name = user.get("full_name") or "User"
    initials = "".join(p[0].upper() for p in name.split()[:2]) or "U"
    emp_code = user.get("employee_code") or "PENDING"
    role = (user.get("role") or "User").replace("_", " ")
    company = user.get("company_name") or "Independent Account"
    dept = user.get("department") or "General"
    enrolled = "Enrolled" if user.get("face_enrolled") else "Not Enrolled"
    points = float(user.get("attendance_points", 0) or 0)

    status_color = "#10B981" if today_status in ("Checked_In", "Checked_Out", "Present", "Verified Admin") else "#60A5FA"
    if today_status in ("Absent", "Late", "Early_Departure"):
        status_color = "#EF4444" if today_status == "Absent" else "#F59E0B"

    auth_tok = token or st.session_state.get("token")
    img_uri = None
    if user.get("has_profile_image") and auth_tok:
        img_url = user.get("profile_image_url") or "/auth/me/profile-image"
        img_uri = fetch_authenticated_image_data_uri(
            img_url,
            auth_tok,
            version=int(user.get("profile_image_version") or 1),
        )

    avatar_html = (
        f'<img class="id-avatar-img" src="{img_uri}" alt="{html.escape(name)}" />'
        if img_uri
        else f'<div class="id-avatar">{html.escape(initials)}</div>'
    )

    st.markdown(
        f"""
        <div class="id-card">
          <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:18px;">
            <div>
              <div style="font-size:11px;letter-spacing:1.4px;opacity:0.8;text-transform:uppercase;">Face AI Smart ID Card</div>
              <div style="font-size:16px;font-weight:700;">{html.escape(str(company))}</div>
            </div>
            <span style="background:{status_color};padding:4px 12px;border-radius:999px;font-size:12px;font-weight:700;">
              {html.escape(today_status.replace('_', ' '))}
            </span>
          </div>
          <div style="display:flex;align-items:center;gap:18px;flex-wrap:wrap;">
            {avatar_html}
            <div>
              <div style="font-size:22px;font-weight:800;line-height:1.2;">{html.escape(str(name))}</div>
              <div style="font-size:14px;opacity:0.9;margin-top:2px;">{html.escape(str(role))} • {html.escape(str(dept))}</div>
              <div style="font-size:12px;opacity:0.78;margin-top:4px;">ID: {html.escape(str(emp_code))} | Biometric: {enrolled} | Leave Points: {points:.1f}</div>
            </div>
          </div>
        </div>
        """,
        unsafe_allow_html=True,
    )


def render_profile_photo_updater(user: dict, token: str, key_prefix: str = "self") -> None:
    """Reusable profile picture uploader synced across ID Card, Profile, and Company Team page."""
    with st.expander("Update Profile Picture"):
        st.caption(
            "Upload a clear JPEG, PNG, or WEBP photograph (max 2 MB). "
            "Updates your Digital ID Card and Company Team profile immediately without modifying your biometric face recognition templates."
        )
        uploaded = st.file_uploader(
            "Select Profile Photograph",
            type=["jpg", "jpeg", "png", "webp"],
            key=f"{key_prefix}_profile_photo_file",
        )
        c1, c2 = st.columns([1.2, 1])
        with c1:
            if st.button("Save Profile Photo", key=f"{key_prefix}_save_profile_photo", type="primary", use_container_width=True):
                if uploaded is None:
                    st.error("Please select a JPEG, PNG, or WEBP image file first.")
                else:
                    try:
                        res = api_upload_file(
                            "/auth/me/profile-image",
                            "file",
                            uploaded.name,
                            uploaded.getvalue(),
                            content_type=uploaded.type or "image/jpeg",
                            token=token,
                        )
                        try:
                            fresh_me = api_get("/auth/me", token=token)
                            st.session_state["user"] = {**user, **fresh_me}
                        except ApiError:
                            updated = dict(user)
                            updated["has_profile_image"] = res.get("has_profile_image", True)
                            updated["profile_image_version"] = res.get("profile_image_version", int(user.get("profile_image_version") or 1) + 1)
                            updated["profile_image_url"] = res.get("profile_image_url")
                            st.session_state["user"] = updated
                        invalidate_profile_image_cache()
                        st.success(res.get("message", "Profile photo updated!"))
                        st.rerun()
                    except ApiError as exc:
                        st.error(exc.message)
        with c2:
            if user.get("has_profile_image"):
                if st.button("Remove Photo", key=f"{key_prefix}_del_profile_photo", use_container_width=True):
                    try:
                        res = api_delete("/auth/me/profile-image", token=token)
                        updated = dict(user)
                        updated["has_profile_image"] = False
                        updated["profile_image_version"] = res.get("profile_image_version", int(user.get("profile_image_version") or 1) + 1)
                        updated["profile_image_url"] = None
                        st.session_state["user"] = updated
                        invalidate_profile_image_cache()
                        st.success(res.get("message", "Profile photo removed."))
                        st.rerun()
                    except ApiError as exc:
                        st.error(exc.message)
