"""Regression tests verifying critical security, DB, CV, and performance fixes from the complete technical audit."""
from datetime import datetime, timezone
import secrets
from unittest.mock import patch

import numpy as np
from fastapi.testclient import TestClient

from backend.config import settings
from backend.database.db import session_scope
from backend.database.models import (
    AttendanceScanLog,
    AuditLog,
    Company,
    CompanyMembership,
    FaceEmbedding,
    FeedbackComment,
    SecurityEvent,
    User,
    UserSession,
)
from backend.main import app
from backend.scripts.backup_db import enforce_backup_retention, list_backups
from backend.security.auth import create_dashboard_auth_token, hash_password
from backend.security.crypto import encrypt_embedding
from backend.services.attendance_service import process_recognized_scan
from backend.services.audit_service import verify_audit_integrity
from backend.services.face_engine import face_engine
from backend.services.liveness_challenge import challenge_store
from backend.services.security_decision import evaluate_admin_dashboard_face_verification
from backend.services.twin_verification_service import (
    _token_failures,
    inspect_ambiguity_token,
    issue_ambiguity_token,
    record_ambiguity_token_failure,
)


def _unit_vec(seed: int) -> np.ndarray:
    rng = np.random.default_rng(seed)
    v = rng.standard_normal(512).astype(np.float32)
    return v / np.linalg.norm(v)


def test_audit_backup_glob_and_no_server_path(tmp_path):
    f1 = tmp_path / f"{settings.DB_NAME}_backup_20260101_000001.json"
    f2 = tmp_path / f"{settings.DB_NAME}_backup_20260102_000002.json"
    f1.write_text("{}", encoding="utf-8")
    f2.write_text("{}", encoding="utf-8")
    listed = list_backups(str(tmp_path))
    assert len(listed) == 2
    assert "path" not in listed[0]
    assert "filename" in listed[0]
    pruned = enforce_backup_retention(str(tmp_path), keep=1)
    assert pruned == 1
    assert len(list_backups(str(tmp_path))) == 1


def test_audit_ambiguity_token_failure_pruning():
    tok = issue_ambiguity_token(
        company_id=1,
        scanner_user_id=1,
        candidate_ids=[1, 2],
        similarity_score=0.72,
        liveness_score=0.90,
        blur_score=100.0,
        brightness_score=120.0,
        reason="CLOSE_MARGIN",
    )
    payload = inspect_ambiguity_token(tok, expected_company_id=1)
    jti = payload["jti"]
    assert record_ambiguity_token_failure(jti) == 1
    assert jti in _token_failures
    # Simulate expiry of failure entry and confirm pruning
    cnt, _ = _token_failures[jti]
    _token_failures[jti] = (cnt, 0.0)
    inspect_ambiguity_token(tok, expected_company_id=1)
    assert jti not in _token_failures


def test_audit_critical_fixes_end_to_end():
    tag = secrets.token_hex(4)
    pw = f"AuditFix!{tag}99"
    pw_hash = hash_password(pw)
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    comp_id = None
    admin_id = None
    emp_id = None
    guest_id = None
    prem_id = None
    comment_id = None
    client = TestClient(app)

    vec_admin = _unit_vec(9101)
    vec_emp = _unit_vec(9102)
    # Create a probe that scores >= 0.45 with admin AND >= admin_sim + 0.08 with emp (triggers bypass if unchecked!)
    probe = 0.50 * vec_admin + 0.866 * vec_emp
    probe = probe / np.linalg.norm(probe)

    try:
        with session_scope() as db:
            comp = Company(
                company_name=f"AuditFixCorp {tag}",
                company_code=f"AFC-{tag.upper()}",
                contact_person_name="Audit Admin",
                email=f"afc_{tag}@example.com",
                official_email=f"afc_{tag}@example.com",
                phone_number="9000000010",
                status="Approved",
                verification_status="Verified",
                scanner_enabled=True,
                approved_at=now,
                verified_at=now,
                activated_at=now,
            )
            db.add(comp)
            db.flush()
            comp_id = comp.id

            admin = User(
                company_id=comp_id,
                employee_code=f"ADM-{tag.upper()}",
                full_name="Audit Admin",
                email=f"aud_adm_{tag}@example.com",
                phone_number="9000000011",
                password_hash=pw_hash,
                role="Company_Admin",
                account_type="Company",
                approval_status="Approved",
                account_status="Active",
                is_active=True,
                email_verified=True,
                face_enrolled=True,
                biometric_consent=True,
                approved_at=now,
            )
            emp = User(
                company_id=comp_id,
                employee_code=f"EMP-{tag.upper()}",
                full_name="Audit Emp",
                email=f"aud_emp_{tag}@example.com",
                phone_number="9000000012",
                password_hash=pw_hash,
                role="User",
                account_type="Individual",
                approval_status="Approved",
                account_status="Active",
                is_active=True,
                email_verified=True,
                face_enrolled=True,
                biometric_consent=True,
                approved_at=now,
            )
            guest = User(
                company_id=comp_id,
                employee_code=f"GST-{tag.upper()}",
                full_name="Audit Guest",
                email=f"aud_gst_{tag}@example.com",
                phone_number="9000000013",
                password_hash=pw_hash,
                role="Guest",
                account_type="Individual",
                approval_status="Approved",
                account_status="Active",
                is_active=True,
                email_verified=True,
                approved_at=now,
            )
            prem = User(
                company_id=comp_id,
                employee_code=f"PRM-{tag.upper()}",
                full_name="Audit Premium",
                email=f"aud_prm_{tag}@example.com",
                phone_number="9000000014",
                password_hash=pw_hash,
                role="Premium_User",
                account_type="Individual",
                approval_status="Approved",
                account_status="Active",
                is_active=True,
                email_verified=True,
                approved_at=now,
            )
            db.add_all([admin, emp, guest, prem])
            db.flush()
            admin_id, emp_id, guest_id, prem_id = admin.id, emp.id, guest.id, prem.id

            db.add_all([
                CompanyMembership(user_id=admin_id, company_id=comp_id, membership_role="Company_Admin", is_active=True),
                CompanyMembership(user_id=emp_id, company_id=comp_id, membership_role="User", is_active=True),
                FaceEmbedding(user_id=admin_id, company_id=comp_id, pose_label="aggregate", embedding_dim=512, embedding_encrypted=encrypt_embedding(vec_admin), model_name="buffalo_sc", status="Active"),
                FaceEmbedding(user_id=emp_id, company_id=comp_id, pose_label="aggregate", embedding_dim=512, embedding_encrypted=encrypt_embedding(vec_emp), model_name="buffalo_sc", status="Active"),
            ])
            fc = FeedbackComment(
                author_name="Audit Reviewer",
                author_email=f"private_{tag}@example.com",
                rating=5,
                comment_text="Great system audit check!",
                status="Approved",
                sentiment_category="POSITIVE",
                visibility_status="PUBLIC",
            )
            db.add(fc)
            db.flush()
            comment_id = fc.id
            face_engine.invalidate_company_cache(comp_id)

            # 1. Verify Guest & Premium User scan logs persist ENUM values cleanly (no MySQL 503 truncation!)
            res_g = process_recognized_scan(db, user=guest, company=comp, similarity_score=0.8, liveness_score=0.9, blur_score=100.0, brightness_score=120.0, actor_user_id=admin_id)
            assert res_g["action"] == "GUEST_PENDING_PROMOTION"
            res_p = process_recognized_scan(db, user=prem, company=comp, similarity_score=0.8, liveness_score=0.9, blur_score=100.0, brightness_score=120.0, actor_user_id=admin_id)
            assert res_p["action"] == "ATTENDANCE_NOT_PERMITTED"
            ev_types = {r.event_type for r in db.query(AttendanceScanLog).filter(AttendanceScanLog.company_id == comp_id).all()}
            assert "GUEST_ATTENDANCE_BLOCKED" in ev_types
            assert "PREMIUM_ATTENDANCE_BLOCKED" in ev_types

            # 2. Verify Admin Dashboard Face Auth rejects probe where employee scores >= admin + 0.08
            fake_extract = {
                "embedding": probe,
                "face_box": [0.2, 0.2, 0.8, 0.8],
                "blur_score": 120.0,
                "brightness": 130.0,
                "liveness_score": 0.94,
                "head_pose": {"yaw": 0.0, "pitch": 0.0, "roll": 0.0},
                "pad": {
                    "model_version": "test",
                    "print_prob": 0.02,
                    "replay_prob": 0.02,
                    "live_prob": 0.94,
                    "adjusted_live_prob": 0.94,
                    "verdict": "LIVE",
                    "attack_category": None,
                },
            }
            seq_imgs = [
                np.full((120, 120, 3), 120 + i * 10, dtype=np.uint8)
                for i in range(3)
            ]
            yaw_iter = iter([-4.0, 0.0, 5.0])
            idx_iter = iter(range(3))
            def _fake_extract(*args, **kwargs):
                i = next(idx_iter, 0)
                return {
                    **fake_extract,
                    "image_bgr": seq_imgs[i],
                    "head_pose": {"yaw": next(yaw_iter, 0.0), "pitch": 0.0, "roll": 0.0},
                }
            chal = challenge_store.create(company_id=comp_id, scanner_user_id=admin_id, purpose="dashboard_face_verify")
            with patch.object(face_engine, "decode_base64_image", side_effect=seq_imgs), \
                 patch.object(face_engine, "extract_embedding", side_effect=_fake_extract):
                verify_res = evaluate_admin_dashboard_face_verification(
                    db,
                    company=comp,
                    admin_user=admin,
                    frames_b64=["frame1", "frame2", "frame3"],
                    challenge_id=chal.challenge_id,
                    ip_address="127.0.0.1",
                )
            assert verify_res["ok"] is False
            assert verify_res["http_status"] == 403, verify_res
            assert verify_res["outcome"] == "ACCESS_DENIED_EMPLOYEE", verify_res

        # 3. Verify Company Admin login -> comments endpoint redacts author_email & developer diagnostics scopes to company
        with patch("backend.routers.auth.verify_and_consume_captcha", return_value=True):
            lr = client.post(
                "/auth/login",
                json={
                    "account_type": "Company",
                    "email": f"aud_adm_{tag}@example.com",
                    "password": pw,
                    "captcha_key": "test-cap-1",
                    "captcha_answer": "OK",
                },
            )
            assert lr.status_code == 200, lr.text
            from backend.security.auth import decode_access_token
            tok = lr.json()["access_token"]
            tok_jti = decode_access_token(tok).get("jti")
            dash_tok = create_dashboard_auth_token(admin_id, comp_id, tok_jti)
            hdrs = {"Authorization": f"Bearer {tok}", "X-Dashboard-Auth": dash_tok}

            comments = client.get("/dashboard/comments", headers=hdrs)
            assert comments.status_code == 200
            for row in comments.json():
                assert "author_email" not in row

            diag = client.get("/developer/diagnostics", headers=hdrs)
            assert diag.status_code == 200
            # This company only has the 2 scan logs we created (Guest + Premium)
            assert diag.json()["metrics"]["total_scan_logs"] == 2

            # 3b. Corrupt frame returns clean HTTP 400 (FaceQualityError handler), not HTTP 500
            bad_det = client.post("/dashboard/face-verify/detect", json={"image_base64": "A" * 1024}, headers=hdrs)
            assert bad_det.status_code == 400

            # 4. Verify Suspended Company blocks Individual Login too!
            with session_scope() as db:
                c = db.query(Company).filter(Company.id == comp_id).first()
                c.status = "Suspended"
            emp_lr = client.post(
                "/auth/login",
                json={
                    "account_type": "Individual",
                    "email": f"aud_emp_{tag}@example.com",
                    "password": pw,
                    "captcha_key": "test-cap-2",
                    "captcha_answer": "OK",
                },
            )
            assert emp_lr.status_code == 403

            # 5. Verify dead CompanyMembership bug fixed: inactive membership blocks Company Login!
            with session_scope() as db:
                c = db.query(Company).filter(Company.id == comp_id).first()
                c.status = "Approved"
                m = db.query(CompanyMembership).filter(CompanyMembership.user_id == admin_id, CompanyMembership.company_id == comp_id).first()
                m.is_active = False
            adm_lr2 = client.post(
                "/auth/login",
                json={
                    "account_type": "Company",
                    "email": f"aud_adm_{tag}@example.com",
                    "password": pw,
                    "captcha_key": "test-cap-3",
                    "captcha_answer": "OK",
                },
            )
            assert adm_lr2.status_code == 403

        # 6. Verify audit log integrity helper detects unbroken chain
        with session_scope() as db:
            integ = verify_audit_integrity(db, company_id=comp_id)
            assert integ["valid"] is True

    finally:
        with session_scope() as db:
            if comp_id:
                face_engine.invalidate_company_cache(comp_id)
                db.query(SecurityEvent).filter(SecurityEvent.company_id == comp_id).delete(synchronize_session=False)
                db.query(AuditLog).filter(AuditLog.company_id == comp_id).delete(synchronize_session=False)
                db.query(AttendanceScanLog).filter(AttendanceScanLog.company_id == comp_id).delete(synchronize_session=False)
                db.query(FaceEmbedding).filter(FaceEmbedding.company_id == comp_id).delete(synchronize_session=False)
                db.query(CompanyMembership).filter(CompanyMembership.company_id == comp_id).delete(synchronize_session=False)
            for uid in (admin_id, emp_id, guest_id, prem_id):
                if uid:
                    db.query(UserSession).filter(UserSession.user_id == uid).delete(synchronize_session=False)
            if comment_id:
                db.query(FeedbackComment).filter(FeedbackComment.id == comment_id).delete(synchronize_session=False)
            for uid in (admin_id, emp_id, guest_id, prem_id):
                if uid:
                    db.query(User).filter(User.id == uid).delete(synchronize_session=False)
            if comp_id:
                db.query(Company).filter(Company.id == comp_id).delete(synchronize_session=False)
