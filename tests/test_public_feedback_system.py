"""
Comprehensive tests for the Public Feedback & Comments System (Backend API, Sentiment Classifier,
Security/XSS/Spam/Duplicate/Rate-Limit checks, RBAC Moderation, and Streamlit UI via AppTest).
All test rows inserted into MySQL are cleaned up afterwards; existing database records are untouched.
"""
from datetime import datetime, timedelta, timezone
import secrets
import pyotp
import pytest
from fastapi.testclient import TestClient

from backend.database.db import session_scope
from backend.database.models import AuditLog, FeedbackComment, User, UserSession
from backend.main import app
from backend.security.auth import generate_mfa_secret, hash_password
from backend.security.crypto import encrypt_secret
from backend.security.rate_limit import rate_limiter
from backend.services.feedback_service import classify_feedback_sentiment, sanitize_feedback_text

client = TestClient(app)


@pytest.fixture(autouse=True)
def _reset_rate_limit():
    rate_limiter._hits.clear()
    yield
    rate_limiter._hits.clear()


@pytest.fixture()
def feedback_sandbox():
    tag = secrets.token_hex(4)
    pw = f"Sup@{tag}9!"
    created_comment_ids: list[int] = []
    created_user_ids: list[int] = []
    super_mfa = generate_mfa_secret()

    from backend.database.models import AttendanceRule, Company, CompanyMembership
    created_company_ids: list[int] = []

    with session_scope() as db:
        comp = Company(
            company_name=f"FeedbackCorp {tag}",
            company_code=f"FBC-{tag}",
            contact_person_name=f"Mod CA {tag}",
            email=f"supmod_{tag}@example.com",
            phone_number="+91 9000011111",
            status="Approved",
            scanner_enabled=True,
        )
        db.add(comp)
        db.flush()
        created_company_ids.append(comp.id)
        db.add(AttendanceRule(company_id=comp.id, rule_name="FB Rule"))

        ca_user = User(
            employee_code=f"FSM-{tag}",
            full_name=f"Company Mod {tag}",
            email=f"supmod_{tag}@example.com",
            phone_number="+91 9000011111",
            password_hash=hash_password(pw),
            role="Company_Admin",
            account_type="Company",
            company_id=comp.id,
            approval_status="Approved",
            email_verified=True,
            is_active=True,
            terms_accepted=True,
        )
        regular_user = User(
            employee_code=f"FNE-{tag}",
            full_name=f"Normal Emp {tag}",
            email=f"normemp_{tag}@example.com",
            phone_number="+91 9000011112",
            password_hash=hash_password(pw),
            role="User",
            account_type="Individual",
            company_id=comp.id,
            approval_status="Approved",
            email_verified=True,
            is_active=True,
            terms_accepted=True,
        )
        db.add_all([ca_user, regular_user])
        db.flush()
        db.add(CompanyMembership(user_id=ca_user.id, company_id=comp.id, membership_role="Company_Admin", is_primary=True))
        created_user_ids.extend([ca_user.id, regular_user.id])
        sup_email = ca_user.email
        reg_email = regular_user.email
        sup_id = ca_user.id
        comp_id = comp.id

    def _login(email: str, account_type: str = "Individual", company_id: int | None = None) -> str:
        cap = client.get("/auth/captcha").json()
        parts = cap["question"].replace("What is ", "").replace("?", "").split()
        a, op, b = int(parts[0]), parts[1], int(parts[2])
        ans = str(a + b) if op == "+" else str(a - b)
        payload = {
            "account_type": account_type,
            "email": email,
            "password": pw,
            "company_id": company_id,
            "captcha_key": cap["captcha_key"],
            "captcha_answer": ans,
        }
        resp = client.post("/auth/login", json=payload)
        assert resp.status_code == 200, resp.text
        return resp.json()["access_token"]

    from backend.security.auth import create_dashboard_auth_token, decode_access_token
    ca_tok = _login(sup_email, "Company", comp_id)
    ca_claims = decode_access_token(ca_tok)
    d_tok = create_dashboard_auth_token(int(ca_claims["sub"]), int(ca_claims["company_id"]), ca_claims.get("jti"))

    try:
        yield {
            "tag": tag,
            "super_token": ca_tok,
            "dash_headers": {"Authorization": f"Bearer {ca_tok}", "X-Dashboard-Auth": d_tok},
            "user_token": _login(reg_email),
            "super_id": sup_id,
            "comp_id": comp_id,
            "comment_ids": created_comment_ids,
        }
    finally:
        with session_scope() as db:
            if created_comment_ids:
                db.query(FeedbackComment).filter(FeedbackComment.id.in_(created_comment_ids)).delete(
                    synchronize_session=False
                )
            db.query(FeedbackComment).filter(FeedbackComment.author_name.like(f"%{tag}%")).delete(
                synchronize_session=False
            )
            if created_user_ids:
                db.query(UserSession).filter(UserSession.user_id.in_(created_user_ids)).delete(
                    synchronize_session=False
                )
                db.query(AuditLog).filter(AuditLog.actor_user_id.in_(created_user_ids)).delete(
                    synchronize_session=False
                )
            if created_company_ids:
                db.query(AuditLog).filter(AuditLog.company_id.in_(created_company_ids)).delete(
                    synchronize_session=False
                )
                db.query(CompanyMembership).filter(CompanyMembership.company_id.in_(created_company_ids)).delete(
                    synchronize_session=False
                )
                db.query(AttendanceRule).filter(AttendanceRule.company_id.in_(created_company_ids)).delete(
                    synchronize_session=False
                )
            if created_user_ids:
                db.query(User).filter(User.id.in_(created_user_ids)).delete(synchronize_session=False)
            if created_company_ids:
                db.query(Company).filter(Company.id.in_(created_company_ids)).delete(synchronize_session=False)


def test_sentiment_classifier_categories_and_text_priority():
    cat, _ = classify_feedback_sentiment("Excellent attendance system, very fast and accurate!", rating=5)
    assert cat == "POSITIVE"

    cat_neg, _ = classify_feedback_sentiment("Face recognition is not working and camera is slow.", rating=1)
    assert cat_neg == "NEGATIVE"

    # Text drives classification even when star rating looks high
    cat_neg_override, _ = classify_feedback_sentiment(
        "Login problems and frequent application bugs keep breaking checkout.", rating=5
    )
    assert cat_neg_override == "NEGATIVE"

    cat_sug, _ = classify_feedback_sentiment("Please add an export feature and improve dashboard design.", rating=4)
    assert cat_sug == "NEUTRAL_SUGGESTION"

    cat_mix, _ = classify_feedback_sentiment("Good design but slow performance on older webcams.", rating=3)
    assert cat_mix == "MIXED"

    cat_amb, _ = classify_feedback_sentiment("Checked out the portal yesterday afternoon.", rating=3)
    assert cat_amb == "NEEDS_REVIEW"


def test_xss_spam_and_validation_rejection(feedback_sandbox):
    # Invalid / too short name
    r_short = client.post(
        "/public/comments",
        json={"author_name": "A", "rating": 5, "comment_text": "Excellent attendance system!"},
    )
    assert r_short.status_code == 400

    # Control chars / extra whitespace normalized; executable XSS markup rejected with 400
    assert sanitize_feedback_text("Hello\x00   world\x07!") == "Hello world!"
    r_xss = client.post(
        "/public/comments",
        json={"author_name": "Tester", "rating": 5, "comment_text": "<script>alert(1)</script>"},
    )
    assert r_xss.status_code == 400
    r_evt = client.post(
        "/public/comments",
        json={"author_name": "Tester", "rating": 5, "comment_text": "<img src=x onerror=alert(1)>"},
    )
    assert r_evt.status_code == 400

    # Link spam rejected
    r_spam = client.post(
        "/public/comments",
        json={
            "author_name": "Spammer",
            "rating": 5,
            "comment_text": "Visit https://a.example.com and https://b.example.com and https://c.example.com now!",
        },
    )
    assert r_spam.status_code == 400


def test_public_submission_auto_publish_no_email_leak_and_duplicate_block(feedback_sandbox):
    tag = feedback_sandbox["tag"]
    secret_email = f"private_secret_{tag}@example.com"

    # Submit POSITIVE with private email
    r_pos = client.post(
        "/public/comments",
        json={
            "author_name": f"Alice {tag}",
            "author_email": secret_email,
            "rating": 5,
            "comment_text": f"Excellent attendance system {tag}, fast and accurate recognition!",
        },
    )
    assert r_pos.status_code == 201, r_pos.text
    pos_data = r_pos.json()
    feedback_sandbox["comment_ids"].append(pos_data["id"])
    assert pos_data["visibility_status"] == "PUBLIC"
    assert pos_data["sentiment_category"] == "POSITIVE"

    # Duplicate immediate submission blocked with 409
    r_dup = client.post(
        "/public/comments",
        json={
            "author_name": f"Alice {tag}",
            "author_email": secret_email,
            "rating": 5,
            "comment_text": f"Excellent attendance system {tag}, fast and accurate recognition!",
        },
    )
    assert r_dup.status_code == 409

    # Submit NEGATIVE, NEUTRAL_SUGGESTION, MIXED
    r_neg = client.post(
        "/public/comments",
        json={
            "author_name": f"Bob {tag}",
            "author_email": f"bob_{tag}@example.com",
            "rating": 2,
            "comment_text": f"Camera is slow and face recognition is not working properly ({tag}).",
        },
    )
    assert r_neg.status_code == 201
    feedback_sandbox["comment_ids"].append(r_neg.json()["id"])
    assert r_neg.json()["sentiment_category"] == "NEGATIVE"

    r_sug = client.post(
        "/public/comments",
        json={
            "author_name": f"Cara {tag}",
            "rating": 4,
            "comment_text": f"Please add an export feature for monthly shift summaries ({tag}).",
        },
    )
    assert r_sug.status_code == 201
    feedback_sandbox["comment_ids"].append(r_sug.json()["id"])
    assert r_sug.json()["sentiment_category"] == "NEUTRAL_SUGGESTION"

    r_mix = client.post(
        "/public/comments",
        json={
            "author_name": f"Dan {tag}",
            "rating": 3,
            "comment_text": f"Useful application but face recognition needs improvement ({tag}).",
        },
    )
    assert r_mix.status_code == 201
    feedback_sandbox["comment_ids"].append(r_mix.json()["id"])
    assert r_mix.json()["sentiment_category"] == "MIXED"

    # Category endpoints isolate properly & strip private emails completely
    pos_list = client.get("/public/comments?category=POSITIVE").json()
    neg_list = client.get("/public/comments?category=NEGATIVE").json()
    other_list = client.get("/public/comments?category=SUGGESTIONS_OTHER").json()

    assert any(c["id"] == pos_data["id"] for c in pos_list)
    assert not any(c["id"] == r_neg.json()["id"] for c in pos_list)
    assert any(c["id"] == r_neg.json()["id"] for c in neg_list)
    assert not any(c["id"] == pos_data["id"] for c in neg_list)
    assert any(c["id"] == r_sug.json()["id"] for c in other_list)
    assert any(c["id"] == r_mix.json()["id"] for c in other_list)

    for row in pos_list + neg_list + other_list:
        assert "author_email" not in row
        assert "user_id" not in row
        assert secret_email not in str(row)

    # Summary reflects live counts
    summary = client.get("/public/comments/summary").json()
    assert summary["total_public"] >= 4
    assert summary["positive"] >= 1
    assert summary["negative"] >= 1
    assert summary["suggestions_and_other"] >= 2


def test_admin_moderation_rbac_reclassify_hide_restore_delete(feedback_sandbox):
    tag = feedback_sandbox["tag"]
    r_sub = client.post(
        "/public/comments",
        json={
            "author_name": f"ModTarget {tag}",
            "author_email": f"target_{tag}@example.com",
            "rating": 3,
            "comment_text": f"Tested scanner entry for office check-in ({tag}).",
        },
    )
    assert r_sub.status_code == 201
    cid = r_sub.json()["id"]
    feedback_sandbox["comment_ids"].append(cid)

    # Regular employee cannot access or mutate moderation endpoints
    assert client.get("/dashboard/comments", headers={"Authorization": f"Bearer {feedback_sandbox['user_token']}"}).status_code == 403
    assert (
        client.put(
            f"/dashboard/comments/{cid}",
            json={"visibility_status": "HIDDEN"},
            headers={"Authorization": f"Bearer {feedback_sandbox['user_token']}"},
        ).status_code
        == 403
    )

    sup_hdr = feedback_sandbox["dash_headers"]

    # Reclassify to POSITIVE
    r_re = client.put(f"/dashboard/comments/{cid}", json={"sentiment_category": "POSITIVE"}, headers=sup_hdr)
    assert r_re.status_code == 200
    assert r_re.json()["sentiment_category"] == "POSITIVE"
    assert any(c["id"] == cid for c in client.get("/public/comments?category=POSITIVE").json())

    # Hide -> disappears from public API
    r_hide = client.put(f"/dashboard/comments/{cid}", json={"visibility_status": "HIDDEN"}, headers=sup_hdr)
    assert r_hide.status_code == 200
    assert not any(c["id"] == cid for c in client.get("/public/comments?category=ALL").json())

    # Restore -> reappears in public API
    r_rest = client.put(f"/dashboard/comments/{cid}", json={"visibility_status": "PUBLIC"}, headers=sup_hdr)
    assert r_rest.status_code == 200
    assert any(c["id"] == cid for c in client.get("/public/comments?category=POSITIVE").json())

    # Delete -> permanently removed
    r_del = client.delete(f"/dashboard/comments/{cid}", headers=sup_hdr)
    assert r_del.status_code == 200
    assert not any(c["id"] == cid for c in client.get("/public/comments?category=ALL").json())


def test_public_rate_limit_enforced(feedback_sandbox):
    tag = feedback_sandbox["tag"]
    got_429 = False
    for idx in range(12):
        r = client.post(
            "/public/comments",
            json={
                "author_name": f"RateTester {tag} {idx}",
                "rating": 5,
                "comment_text": f"Great fast scanner experience number {idx} for {tag}!",
            },
        )
        if r.status_code == 201:
            feedback_sandbox["comment_ids"].append(r.json()["id"])
        elif r.status_code == 429:
            got_429 = True
            break
    assert got_429 is True


def test_streamlit_comments_ui_default_tabs_instant_submit_and_scroll(feedback_sandbox):
    from streamlit.testing.v1 import AppTest

    tag = feedback_sandbox["tag"]
    private_mail = f"ui_hidden_{tag}@example.com"
    created_ids: list[int] = []

    # Seed >15 positive comments so scrollable list holds all matching entries without truncation
    with session_scope() as db:
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        for i in range(16):
            row = FeedbackComment(
                author_name=f"ScrollUser{i}_{tag}",
                author_email=private_mail,
                rating=5,
                comment_text=f"Excellent reliable attendance scan #{i} ({tag})",
                status="Approved",
                sentiment_category="POSITIVE",
                classification_confidence=0.95,
                visibility_status="PUBLIC",
                moderation_status="AUTO_PUBLISHED",
                created_at=now - timedelta(minutes=i),
            )
            db.add(row)
            db.flush()
            created_ids.append(row.id)
        feedback_sandbox["comment_ids"].extend(created_ids)

    def _run_comments_harness():
        from fastapi.testclient import TestClient
        from backend.main import app as _app
        import frontend.views.comments as _comments_mod

        _tc = TestClient(_app)

        def _fake_get(path, token=None, params=None, timeout=15):
            r = _tc.get(path, params=params)
            if r.status_code >= 400:
                raise _comments_mod.ApiError(r.status_code, r.json().get("detail", "error"))
            return r.json()

        def _fake_post(path, payload, token=None, extra_headers=None, timeout=45):
            r = _tc.post(path, json=payload)
            if r.status_code >= 400:
                raise _comments_mod.ApiError(r.status_code, r.json().get("detail", "error"))
            return r.json()

        _comments_mod.api_get = _fake_get
        _comments_mod.api_post = _fake_post
        _comments_mod.render_comments_page()

    at = AppTest.from_function(_run_comments_harness)
    at.run(timeout=20)
    assert not at.exception

    # Default category is POSITIVE; heading is Public Feedback & Comments (never Approved Feedback)
    rendered_md = "\n".join(m.value for m in at.markdown)
    assert "Public Feedback & Comments" in rendered_md
    assert "Approved Feedback" not in rendered_md
    assert f"ScrollUser0_{tag}" in rendered_md
    assert f"ScrollUser15_{tag}" in rendered_md
    assert private_mail not in rendered_md

    # Switch to Negative Comments tab -> shows empty message when none or negative items only
    neg_btn = next(b for b in at.button if b.key == "fb_tab_negative")
    neg_btn.click().run(timeout=20)
    assert not at.exception
    neg_md = "\n".join(m.value for m in at.markdown)
    assert f"ScrollUser0_{tag}" not in neg_md

    # Switch back to Positive Comments
    pos_btn = next(b for b in at.button if b.key == "fb_tab_positive")
    pos_btn.click().run(timeout=20)
    assert f"ScrollUser0_{tag}" in "\n".join(m.value for m in at.markdown)

    # Submit a brand new negative comment via the UI form and verify immediate render without browser reload
    at.text_input[0].set_value(f"LiveUIAuthor {tag}")
    at.text_input[1].set_value(private_mail)
    at.text_area[0].set_value(f"Camera is slow when lighting drops in {tag}")
    at.button[0].click().run(timeout=20)
    assert not at.exception
    assert len(at.success) >= 1
    after_md = "\n".join(m.value for m in at.markdown)
    assert f"LiveUIAuthor {tag}" in after_md
    assert private_mail not in after_md

    # Cleanup live UI inserted row
    with session_scope() as db:
        rows = db.query(FeedbackComment.id).filter(FeedbackComment.author_name == f"LiveUIAuthor {tag}").all()
        feedback_sandbox["comment_ids"].extend(r[0] for r in rows)


def test_empty_category_messages_in_streamlit_ui(monkeypatch):
    from streamlit.testing.v1 import AppTest

    def _run_empty_harness():
        import frontend.views.comments as _comments_mod

        def _fake_get(path, token=None, params=None, timeout=15):
            if path == "/public/comments/summary":
                return {"total_public": 0, "positive": 0, "negative": 0, "suggestions_and_other": 0}
            return []

        _comments_mod.api_get = _fake_get
        _comments_mod.render_comments_page()

    at = AppTest.from_function(_run_empty_harness)
    at.run(timeout=15)
    assert "No positive comments yet. Be the first to share your experience!" in "\n".join(m.value for m in at.markdown)

    next(b for b in at.button if b.key == "fb_tab_negative").click().run(timeout=15)
    assert "No negative comments yet." in "\n".join(m.value for m in at.markdown)
