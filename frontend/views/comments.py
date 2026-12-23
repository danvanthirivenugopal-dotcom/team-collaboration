"""Comments & Feedback page (handwritten Page 2 — Public Feedback & Sentiment Tabs)."""
import hashlib
import html
import re
import streamlit as st
from frontend.components.ui_kit import render_breadcrumb, render_empty_state, render_page_header
from frontend.utils.api_client import ApiError, api_get, api_post

_EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}$")

_SENTIMENT_UI = {
    "POSITIVE": ("Positive", "var(--fa-success)", "rgba(16, 185, 129, 0.14)"),
    "NEGATIVE": ("Negative", "var(--fa-error)", "rgba(239, 68, 68, 0.14)"),
    "NEUTRAL_SUGGESTION": ("Suggestion", "var(--fa-primary)", "rgba(37, 99, 235, 0.12)"),
    "MIXED": ("Mixed", "var(--fa-warning)", "rgba(245, 158, 11, 0.15)"),
    "NEEDS_REVIEW": ("Needs Review", "var(--fa-text-secondary)", "rgba(100, 116, 139, 0.14)"),
}

_CATEGORY_TO_TAB = {
    "POSITIVE": "POSITIVE",
    "NEGATIVE": "NEGATIVE",
    "NEUTRAL_SUGGESTION": "SUGGESTIONS_OTHER",
    "MIXED": "SUGGESTIONS_OTHER",
    "NEEDS_REVIEW": "SUGGESTIONS_OTHER",
}


def render_comments_page() -> None:
    render_breadcrumb("Home", "Comments")
    render_page_header(
        "User Comments & Feedback",
        "Share your experience or suggestions for the Face AI Attendance System. Feedback is published immediately after validation.",
        badge="COMMUNITY FEEDBACK",
    )

    user = st.session_state.get("user")
    token = st.session_state.get("token")
    if "pub_fb_category" not in st.session_state:
        st.session_state["pub_fb_category"] = "POSITIVE"

    left, right = st.columns([1, 1.3], gap="large")
    with left:
        st.markdown("### Submit Feedback")
        with st.form("comment_form", clear_on_submit=True):
            if user:
                st.info(f"Submitting as **{user.get('full_name')}**")
                author_name = user.get("full_name") or ""
                author_email = user.get("email") or ""
            else:
                author_name = st.text_input("Your Name *", max_chars=120)
                author_email = st.text_input("Email ID (optional)", max_chars=191)
            rating = st.slider("Rating", min_value=1, max_value=5, value=5)
            comment_text = st.text_area(
                "Comment / Suggestion *",
                height=120,
                max_chars=1500,
                placeholder="Write your feedback here...",
            )
            submitted = st.form_submit_button("Submit Feedback", type="primary", use_container_width=True)
            if submitted:
                clean_name = (author_name or "").strip()
                clean_email = (author_email or "").strip()
                clean_body = (comment_text or "").strip()
                fp = hashlib.sha256(f"{clean_name.lower()}|{clean_body.lower()}".encode("utf-8")).hexdigest()

                if not clean_name or len(clean_name) < 2:
                    st.error("Please enter your name (at least 2 characters).")
                elif clean_email and not _EMAIL_RE.match(clean_email):
                    st.error("Please enter a valid email address or leave it blank.")
                elif len(clean_body) < 5:
                    st.error("Please write at least 5 characters in your comment or suggestion.")
                elif st.session_state.get("last_comment_fp") == fp:
                    st.warning("This feedback was already submitted.")
                else:
                    payload = {
                        "author_name": clean_name,
                        "author_email": clean_email or None,
                        "rating": rating,
                        "comment_text": clean_body,
                    }
                    try:
                        res = api_post("/public/comments", payload, token=token)
                        st.session_state["last_comment_fp"] = fp
                        sent_cat = res.get("sentiment_category", "POSITIVE")
                        st.session_state["pub_fb_category"] = _CATEGORY_TO_TAB.get(sent_cat, "POSITIVE")
                        label = _SENTIMENT_UI.get(sent_cat, ("Public", "", ""))[0]
                        st.success(f"{res.get('message', 'Thank you! Your feedback has been published.')} (Category: {label})")
                    except ApiError as exc:
                        st.error(exc.message)

    with right:
        st.markdown("### Public Feedback & Comments")
        try:
            summary = api_get("/public/comments/summary")
        except ApiError as exc:
            st.error(exc.message)
            return

        total_cnt = int(summary.get("total_public", 0))
        pos_cnt = int(summary.get("positive", 0))
        neg_cnt = int(summary.get("negative", 0))
        other_cnt = int(summary.get("suggestions_and_other", 0))

        m1, m2, m3 = st.columns(3, gap="small")
        m1.markdown(
            f"""
            <div class="fa-card" style="padding:10px 12px;margin-bottom:8px;text-align:center;">
              <div style="font-size:11px;font-weight:700;color:var(--fa-text-secondary);text-transform:uppercase;">Total Public Feedback</div>
              <div style="font-size:20px;font-weight:800;color:var(--fa-primary);">{total_cnt}</div>
            </div>
            """,
            unsafe_allow_html=True,
        )
        m2.markdown(
            f"""
            <div class="fa-card" style="padding:10px 12px;margin-bottom:8px;text-align:center;">
              <div style="font-size:11px;font-weight:700;color:var(--fa-text-secondary);text-transform:uppercase;">Positive Comments</div>
              <div style="font-size:20px;font-weight:800;color:var(--fa-success);">{pos_cnt}</div>
            </div>
            """,
            unsafe_allow_html=True,
        )
        m3.markdown(
            f"""
            <div class="fa-card" style="padding:10px 12px;margin-bottom:8px;text-align:center;">
              <div style="font-size:11px;font-weight:700;color:var(--fa-text-secondary);text-transform:uppercase;">Negative Comments</div>
              <div style="font-size:20px;font-weight:800;color:var(--fa-error);">{neg_cnt}</div>
            </div>
            """,
            unsafe_allow_html=True,
        )

        active_cat = st.session_state.get("pub_fb_category", "POSITIVE")
        t1, t2, t3 = st.columns(3, gap="small")
        if t1.button(
            f"Positive Comments ({pos_cnt})",
            key="fb_tab_positive",
            type="primary" if active_cat == "POSITIVE" else "secondary",
            use_container_width=True,
        ):
            st.session_state["pub_fb_category"] = "POSITIVE"
            st.rerun()
        if t2.button(
            f"Negative Comments ({neg_cnt})",
            key="fb_tab_negative",
            type="primary" if active_cat == "NEGATIVE" else "secondary",
            use_container_width=True,
        ):
            st.session_state["pub_fb_category"] = "NEGATIVE"
            st.rerun()
        if t3.button(
            f"Suggestions / Other ({other_cnt})",
            key="fb_tab_other",
            type="primary" if active_cat == "SUGGESTIONS_OTHER" else "secondary",
            use_container_width=True,
        ):
            st.session_state["pub_fb_category"] = "SUGGESTIONS_OTHER"
            st.rerun()

        active_cat = st.session_state.get("pub_fb_category", "POSITIVE")
        try:
            comments = api_get("/public/comments", params={"category": active_cat, "limit": 500})
        except ApiError as exc:
            st.error(exc.message)
            return

        with st.container(height=480, border=False):
            if not comments:
                if active_cat == "POSITIVE":
                    render_empty_state(
                        "No Positive Comments Yet",
                        "No positive comments yet. Be the first to share your experience!",
                    )
                elif active_cat == "NEGATIVE":
                    render_empty_state("No Negative Comments Yet", "No negative comments yet.")
                else:
                    render_empty_state(
                        "No Suggestions or Mixed Feedback Yet",
                        "No suggestions or mixed feedback yet.",
                    )
            else:
                for c in comments:
                    rating_val = max(1, min(5, int(c.get("rating", 5))))
                    stars = "★" * rating_val + "☆" * (5 - rating_val)
                    created = (c.get("created_at") or "")[:10]
                    author_safe = html.escape(c.get("author_name") or "User")
                    text_safe = html.escape(c.get("comment_text") or "")
                    cat_key = c.get("sentiment_category") or "POSITIVE"
                    badge_label, badge_color, badge_bg = _SENTIMENT_UI.get(
                        cat_key,
                        ("Public", "var(--fa-primary)", "rgba(37, 99, 235, 0.12)"),
                    )
                    st.markdown(
                        f"""
                        <div class="fa-card" style="margin-bottom:10px;">
                          <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;">
                            <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
                              <b style="color:var(--fa-text-primary);font-family:var(--fa-font-heading);">{author_safe}</b>
                              <span style="font-size:11px;font-weight:700;padding:2px 8px;border-radius:999px;color:{badge_color};background:{badge_bg};">{badge_label}</span>
                            </div>
                            <span style="color:var(--fa-warning);font-size:15px;" aria-label="{rating_val} out of 5 stars">{stars}</span>
                          </div>
                          <p class="fa-card-text" style="margin-top:8px;color:var(--fa-text-primary);">{text_safe}</p>
                          <div style="font-size:11.5px;color:var(--fa-text-secondary);margin-top:8px;">Posted {created}</div>
                        </div>
                        """,
                        unsafe_allow_html=True,
                    )
