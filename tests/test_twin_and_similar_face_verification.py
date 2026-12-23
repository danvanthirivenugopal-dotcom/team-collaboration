"""
Validation & Security Test Suite for Identical Twin and Similar-Face Verification:
Covers all 15 scenarios (normal match, twins, lookalikes, close margins, poor quality frames,
inconsistent multi-frame identities, duplicate frames, secondary Employee ID + Argon2id PIN success/fail,
invalid ID/PIN, brute-force lockout, cross-company & unrelated candidate rejection, duplicate prevention & LEAVE/STAY,
simultaneous multi-face stream, PAD/liveness gate, FAR/FRR calibration, and UI status strings).
"""
import base64
from datetime import datetime, timezone
from pathlib import Path
import secrets
from unittest.mock import patch

import cv2
import numpy as np
import pytest
from fastapi.testclient import TestClient

from backend.database.db import session_scope
from backend.database.models import (
    AttendanceRecord,
    AttendanceRule,
    AttendanceScanLog,
    AuditLog,
    Company,
    CompanyMembership,
    FaceEmbedding,
    Notification,
    SecurityEvent,
    Shift,
    User,
    UserSession,
)
from backend.main import app
from backend.security.auth import create_dashboard_auth_token, decode_access_token, hash_password
from backend.security.crypto import encrypt_embedding
from backend.security.rate_limit import rate_limiter
from backend.services.face_engine import face_engine
from backend.services.liveness_challenge import challenge_store
from backend.services.pad_engine import pad_engine
from backend.services.security_decision import multi_face_tracker
from backend.services.twin_verification_service import (
    calibrate_similarity_thresholds,
    hash_secondary_pin,
    score_candidates_with_ambiguity,
)

client = TestClient(app)


def _dummy_b64(seed: int = 1) -> str:
    rng = np.random.default_rng(seed)
    img = rng.integers(70, 190, size=(240, 320, 3), dtype=np.uint8)
    ok, buf = cv2.imencode(".jpg", img, [int(cv2.IMWRITE_JPEG_QUALITY), 85])
    assert ok
    return "data:image/jpeg;base64," + base64.b64encode(buf.tobytes()).decode("ascii")


def _make_gray_thumb(seed: int, delta: int = 0) -> np.ndarray:
    rng = np.random.default_rng(seed)
    base = np.full((48, 48), 115, dtype=np.uint8)
    cv2.ellipse(base, (24 + delta, 24), (13, 17), 0, 0, 360, int(155 + (seed % 40)), -1)
    cv2.circle(base, (19 + delta, 20), 2, 45, -1)
    cv2.circle(base, (29 + delta, 20), 2, 45, -1)
    noise = rng.integers(-4, 5, size=(48, 48), dtype=np.int16)
    return np.clip(base.astype(np.int16) + noise, 0, 255).astype(np.uint8)


def _unit_vec(seed: int) -> np.ndarray:
    rng = np.random.default_rng(seed)
    v = rng.normal(size=(512,)).astype(np.float32)
    return v / np.linalg.norm(v)


def _similar_vec(base_vec: np.ndarray, ortho_seed: int, target_cosine: float) -> np.ndarray:
    """Construct a normalized 512-D vector with exact cosine similarity `target_cosine` to `base_vec`."""
    cand = _unit_vec(ortho_seed)
    proj = cand - float(np.dot(cand, base_vec)) * base_vec
    proj = proj / np.linalg.norm(proj)
    sin_term = float(np.sqrt(max(0.0, 1.0 - target_cosine ** 2)))
    out = target_cosine * base_vec + sin_term * proj
    return (out / np.linalg.norm(out)).astype(np.float32)


def _login(email: str, password: str, account_type: str = "Company", company_id=None) -> str:
    cap = client.get("/auth/captcha").json()
    parts = cap["question"].replace("What is ", "").replace("?", "").split()
    a, op, b = int(parts[0]), parts[1], int(parts[2])
    ans = str(a + b) if op == "+" else str(a - b)
    r = client.post(
        "/auth/login",
        json={
            "account_type": account_type,
            "email": email,
            "password": password,
            "company_id": company_id,
            "captcha_key": cap["captcha_key"],
            "captcha_answer": ans,
        },
    )
    assert r.status_code == 200, r.text
    return r.json()["access_token"]


@pytest.fixture(autouse=True)
def _reset_limits():
    rate_limiter._hits.clear()
    yield
    rate_limiter._hits.clear()


@pytest.fixture()
def twin_env():
    tag = secrets.token_hex(4)
    pw = f"Twin@{tag}99!"
    pin_a = "7391"
    pin_b = "8462"
    pin_n = "5528"

    vec_norm = _unit_vec(901)
    vec_twin_a = _unit_vec(902)
    vec_twin_b = _similar_vec(vec_twin_a, 903, target_cosine=0.92)  # Identical twin pair (~0.92 similarity!)
    vec_look_c = _unit_vec(904)
    vec_look_d = _similar_vec(vec_look_c, 905, target_cosine=0.89)  # Unflagged similar-looking non-twins
    vec_comp_b = _unit_vec(906)

    cids: list[int] = []
    uids: list[int] = []

    with session_scope() as db:
        comp_a = Company(
            company_name=f"TwinCorpA {tag}",
            company_code=f"TCA-{tag}",
            contact_person_name="Owner A",
            email=f"tca_{tag}@example.com",
            phone_number="+91 9555500001",
            status="Approved",
            approved_at=datetime.now(timezone.utc).replace(tzinfo=None),
            scanner_enabled=True,
        )
        comp_b = Company(
            company_name=f"TwinCorpB {tag}",
            company_code=f"TCB-{tag}",
            contact_person_name="Owner B",
            email=f"tcb_{tag}@example.com",
            phone_number="+91 9555500002",
            status="Approved",
            approved_at=datetime.now(timezone.utc).replace(tzinfo=None),
            scanner_enabled=True,
        )
        db.add_all([comp_a, comp_b])
        db.flush()
        cids.extend([comp_a.id, comp_b.id])
        db.add_all([
            AttendanceRule(company_id=comp_a.id, rule_name="Twin Rule A"),
            AttendanceRule(company_id=comp_b.id, rule_name="Twin Rule B"),
        ])

        ca_a = User(
            employee_code=f"CA-{tag}", full_name="Admin A", email=f"tca_{tag}@example.com",
            phone_number="+91 9555500001", password_hash=hash_password(pw), role="Company_Admin",
            account_type="Company", company_id=comp_a.id, approval_status="Approved", is_active=True, terms_accepted=True,
        )
        emp_norm = User(
            employee_code=f"NRM-{tag}", full_name="Normal Employee", email=f"nrm_{tag}@example.com",
            phone_number="+91 9555500010", password_hash=hash_password(pw), role="User",
            account_type="Individual", company_id=comp_a.id, approval_status="Approved",
            face_enrolled=True, is_active=True, terms_accepted=True,
            require_secondary_verification=False, secondary_pin_hash=hash_secondary_pin(pin_n),
        )
        twin_a = User(
            employee_code=f"TWN1-{tag}", full_name="Twin Brother A", email=f"twna_{tag}@example.com",
            phone_number="+91 9555500011", password_hash=hash_password(pw), role="User",
            account_type="Individual", company_id=comp_a.id, approval_status="Approved",
            face_enrolled=True, is_active=True, terms_accepted=True,
            require_secondary_verification=True, secondary_pin_hash=hash_secondary_pin(pin_a),
        )
        twin_b = User(
            employee_code=f"TWN2-{tag}", full_name="Twin Brother B", email=f"twnb_{tag}@example.com",
            phone_number="+91 9555500012", password_hash=hash_password(pw), role="User",
            account_type="Individual", company_id=comp_a.id, approval_status="Approved",
            face_enrolled=True, is_active=True, terms_accepted=True,
            require_secondary_verification=True, secondary_pin_hash=hash_secondary_pin(pin_b),
        )
        look_c = User(
            employee_code=f"LK1-{tag}", full_name="Lookalike C", email=f"lkc_{tag}@example.com",
            phone_number="+91 9555500013", password_hash=hash_password(pw), role="User",
            account_type="Individual", company_id=comp_a.id, approval_status="Approved",
            face_enrolled=True, is_active=True, terms_accepted=True,
            require_secondary_verification=False, secondary_pin_hash=hash_secondary_pin("4826"),
        )
        look_d = User(
            employee_code=f"LK2-{tag}", full_name="Lookalike D", email=f"lkd_{tag}@example.com",
            phone_number="+91 9555500014", password_hash=hash_password(pw), role="User",
            account_type="Individual", company_id=comp_a.id, approval_status="Approved",
            face_enrolled=True, is_active=True, terms_accepted=True,
            require_secondary_verification=False, secondary_pin_hash=hash_secondary_pin("6284"),
        )
        other_emp = User(
            employee_code=f"OB-{tag}", full_name="Company B Emp", email=f"ob_{tag}@example.com",
            phone_number="+91 9555500099", password_hash=hash_password(pw), role="User",
            account_type="Individual", company_id=comp_b.id, approval_status="Approved",
            face_enrolled=True, is_active=True, terms_accepted=True,
            require_secondary_verification=False, secondary_pin_hash=hash_secondary_pin("9191"),
        )
        db.add_all([ca_a, emp_norm, twin_a, twin_b, look_c, look_d, other_emp])
        db.flush()
        uids.extend([u.id for u in (ca_a, emp_norm, twin_a, twin_b, look_c, look_d, other_emp)])

        db.add(CompanyMembership(user_id=ca_a.id, company_id=ca_a.company_id, membership_role="Company_Admin", is_primary=True, is_active=True))
        for u, vec in (
            (emp_norm, vec_norm),
            (twin_a, vec_twin_a),
            (twin_b, vec_twin_b),
            (look_c, vec_look_c),
            (look_d, vec_look_d),
            (other_emp, vec_comp_b),
        ):
            db.add(CompanyMembership(user_id=u.id, company_id=u.company_id, membership_role=u.role, is_primary=True))
            db.add(FaceEmbedding(
                user_id=u.id, company_id=u.company_id, pose_label="aggregate",
                embedding_dim=512, embedding_encrypted=encrypt_embedding(vec),
                model_name="insightface_buffalo_sc", quality_score=0.95, status="Active",
            ))

    face_engine.invalidate_company_cache()
    ca_tok = _login(f"tca_{tag}@example.com", pw, "Company", cids[0])
    emp_tok = _login(f"nrm_{tag}@example.com", pw, "Individual")
    dash_tok = create_dashboard_auth_token(uids[0], cids[0], decode_access_token(ca_tok).get("jti"))

    try:
        yield {
            "tag": tag,
            "pw": pw,
            "comp_a_id": cids[0],
            "comp_b_id": cids[1],
            "ca_tok": ca_tok,
            "emp_tok": emp_tok,
            "dash_tok": dash_tok,
            "norm_id": uids[1],
            "norm_code": f"NRM-{tag}",
            "pin_n": pin_n,
            "twin_a_id": uids[2],
            "twin_a_code": f"TWN1-{tag}",
            "pin_a": pin_a,
            "twin_b_id": uids[3],
            "twin_b_code": f"TWN2-{tag}",
            "pin_b": pin_b,
            "look_c_id": uids[4],
            "look_c_code": f"LK1-{tag}",
            "look_d_id": uids[5],
            "look_d_code": f"LK2-{tag}",
            "other_emp_code": f"OB-{tag}",
            "vec_norm": vec_norm,
            "vec_twin_a": vec_twin_a,
            "vec_twin_b": vec_twin_b,
            "vec_look_c": vec_look_c,
            "vec_look_d": vec_look_d,
        }
    finally:
        with session_scope() as db:
            db.query(AttendanceScanLog).filter(AttendanceScanLog.company_id.in_(cids)).delete(synchronize_session=False)
            db.query(AttendanceRecord).filter(AttendanceRecord.company_id.in_(cids)).delete(synchronize_session=False)
            db.query(SecurityEvent).filter(SecurityEvent.company_id.in_(cids)).delete(synchronize_session=False)
            db.query(Notification).filter(Notification.company_id.in_(cids)).delete(synchronize_session=False)
            db.query(AuditLog).filter(AuditLog.company_id.in_(cids)).delete(synchronize_session=False)
            db.query(FaceEmbedding).filter(FaceEmbedding.user_id.in_(uids)).delete(synchronize_session=False)
            db.query(UserSession).filter(UserSession.user_id.in_(uids)).delete(synchronize_session=False)
            db.query(CompanyMembership).filter(CompanyMembership.company_id.in_(cids)).delete(synchronize_session=False)
            db.query(Shift).filter(Shift.company_id.in_(cids)).delete(synchronize_session=False)
            db.query(AttendanceRule).filter(AttendanceRule.company_id.in_(cids)).delete(synchronize_session=False)
            db.query(User).filter(User.id.in_(uids)).delete(synchronize_session=False)
            db.query(Company).filter(Company.id.in_(cids)).delete(synchronize_session=False)


def _mock_stream(specs_per_call: list[list[dict]]):
    st_ctx = {"idx": -1, "specs": []}

    def _det(img_bgr, max_faces=12, run_insight=True):
        st_ctx["idx"] += 1
        st_ctx["specs"] = specs_per_call[min(st_ctx["idx"], len(specs_per_call) - 1)]
        return [s["bbox"] for s in st_ctx["specs"]], [], "yolov8_face"

    def _ext(img_bgr, bbox, insight_faces=None, compute_embedding=True):
        s = next(x for x in st_ctx["specs"] if x["bbox"] == bbox)
        return {
            "bbox_xyxy": bbox,
            "face_box": s["face_box"],
            "blur_score": s.get("blur_score", 145.0),
            "brightness": s.get("brightness", 130.0),
            "quality_ok": s.get("quality_ok", True),
            "pad": s.get("pad", {
                "model_version": pad_engine.MODEL_VERSION,
                "adjusted_live_prob": 0.92,
                "print_prob": 0.03,
                "replay_prob": 0.05,
                "verdict": "LIVE",
                "attack_category": None,
            }),
            "liveness_score": s.get("liveness_score", 0.92),
            "head_pose": {"yaw": s.get("yaw", 0.0), "pitch": 0.0, "roll": 0.0},
            "gray_48": s["gray_48"],
            "embedding": s["embedding"] if compute_embedding else None,
        }

    return _det, _ext


def test_1_to_4_scoring_ambiguity_twins_and_lookalikes(twin_env):
    cands = [
        (twin_env["norm_id"], "Normal Employee", twin_env["norm_code"], twin_env["vec_norm"]),
        (twin_env["twin_a_id"], "Twin Brother A", twin_env["twin_a_code"], twin_env["vec_twin_a"]),
        (twin_env["twin_b_id"], "Twin Brother B", twin_env["twin_b_code"], twin_env["vec_twin_b"]),
        (twin_env["look_c_id"], "Lookalike C", twin_env["look_c_code"], twin_env["vec_look_c"]),
        (twin_env["look_d_id"], "Lookalike D", twin_env["look_d_code"], twin_env["vec_look_d"]),
    ]

    # 1. Normal distinct employee -> CLEAR_MATCH
    r_norm = score_candidates_with_ambiguity(twin_env["vec_norm"], cands)
    assert r_norm["outcome"] == "CLEAR_MATCH"
    assert r_norm["best_uid"] == twin_env["norm_id"]

    # 2. Twin Brother B's probe lies slightly closer to Twin A in noisy capture (0.97 vs 0.95) -> AMBIGUOUS_IDENTITY!
    twin_probe = _similar_vec(twin_env["vec_twin_a"], 950, target_cosine=0.95)
    r_twin = score_candidates_with_ambiguity(twin_probe, cands, flagged_user_ids={twin_env["twin_a_id"], twin_env["twin_b_id"]})
    assert r_twin["outcome"] == "AMBIGUOUS_IDENTITY"
    assert set(r_twin["candidate_ids"]) >= {twin_env["twin_a_id"], twin_env["twin_b_id"]}

    # 3. Similar-looking non-twins (neither flagged! margin ~0.01 < 0.08) -> AMBIGUOUS_IDENTITY via score margin!
    look_probe = (twin_env["vec_look_c"] * 0.52 + twin_env["vec_look_d"] * 0.48)
    look_probe = (look_probe / np.linalg.norm(look_probe)).astype(np.float32)
    r_look = score_candidates_with_ambiguity(look_probe, cands)
    assert r_look["outcome"] == "AMBIGUOUS_IDENTITY"
    assert r_look["reason"] == "SCORE_MARGIN_TOO_CLOSE"


def test_5_6_14_poor_quality_inconsistent_frames_and_liveness(twin_env):
    hdr = {"Authorization": f"Bearer {twin_env['ca_tok']}"}
    b, fb = (40, 40, 170, 190), [0.12, 0.16, 0.53, 0.79]

    # Poor quality frame -> RED POOR_QUALITY, no attendance
    d_bad, e_bad = _mock_stream([
        [{"bbox": b, "face_box": fb, "gray_48": _make_gray_thumb(1, 0), "embedding": twin_env["vec_norm"], "quality_ok": False, "blur_score": 12.0}],
    ])
    with patch.object(face_engine, "detect_multi_face_boxes", side_effect=d_bad), patch.object(face_engine, "extract_face_features_for_box", side_effect=e_bad):
        r_bad = client.post("/scanner/analyze-multi", headers=hdr, json={"session_id": f"pq_{twin_env['tag']}", "image_base64": _dummy_b64(1), "reset_tracks": True})
    assert r_bad.status_code == 200
    assert r_bad.json()["faces"][0]["visual_status"] == "RED"
    assert r_bad.json()["faces"][0]["recognition_status"] == "POOR_QUALITY"

    # Inconsistent identities across Frame 1 (Lookalike C -> Lookalike D) -> AMBIGUOUS_IDENTITY, no guess!
    d_inc, e_inc = _mock_stream([
        [{"bbox": b, "face_box": fb, "gray_48": _make_gray_thumb(2, 0), "embedding": twin_env["vec_look_c"], "yaw": -2.0}],
        [{"bbox": b, "face_box": fb, "gray_48": _make_gray_thumb(2, 4), "embedding": _unit_vec(901), "yaw": 3.0}],
    ])
    # Notice vec_look_c vs vec_norm switches from look_c to norm across two frames!
    with patch.object(face_engine, "detect_multi_face_boxes", side_effect=d_inc), patch.object(face_engine, "extract_face_features_for_box", side_effect=e_inc):
        r_inc = client.post("/scanner/analyze-multi", headers=hdr, json={"session_id": f"inc_{twin_env['tag']}", "frames": [_dummy_b64(2), _dummy_b64(3)], "reset_tracks": True})
    f_inc = r_inc.json()["faces"][0]
    assert f_inc["visual_status"] == "ORANGE"
    assert f_inc["recognition_status"] == "AMBIGUOUS_IDENTITY"
    assert f_inc["employee_name"] is None
    assert f_inc["status_label"] == "SIMILAR FACE DETECTED - VERIFY IDENTITY"

    # Presentation attack (photo of twin) still rejected as RED SPOOF_BLOCKED before secondary verification
    spoof_pad = {
        "model_version": pad_engine.MODEL_VERSION, "adjusted_live_prob": 0.14,
        "print_prob": 0.85, "replay_prob": 0.01, "verdict": "POSSIBLE_PRESENTATION_ATTACK", "attack_category": "PRINT_ATTACK",
    }
    d_sp, e_sp = _mock_stream([
        [{"bbox": b, "face_box": fb, "gray_48": _make_gray_thumb(3, 0), "embedding": twin_env["vec_twin_a"], "pad": spoof_pad}],
        [{"bbox": b, "face_box": fb, "gray_48": _make_gray_thumb(3, 4), "embedding": twin_env["vec_twin_a"], "pad": spoof_pad}],
    ])
    with patch.object(face_engine, "detect_multi_face_boxes", side_effect=d_sp), patch.object(face_engine, "extract_face_features_for_box", side_effect=e_sp):
        r_sp = client.post("/scanner/analyze-multi", headers=hdr, json={"session_id": f"sp_{twin_env['tag']}", "frames": [_dummy_b64(4), _dummy_b64(5)], "reset_tracks": True})
    assert r_sp.json()["faces"][0]["visual_status"] == "RED"
    assert r_sp.json()["faces"][0]["recognition_status"] == "SPOOF_BLOCKED"


def test_7_to_13_secondary_verification_multiface_lockout_and_leave_stay(twin_env):
    hdr = {"Authorization": f"Bearer {twin_env['ca_tok']}"}
    b1, fb1 = (20, 40, 140, 180), [0.06, 0.16, 0.43, 0.75]
    b2, fb2 = (170, 40, 290, 180), [0.53, 0.16, 0.90, 0.75]

    # Multi-face stream: Face 1 = Normal Employee (marks GREEN immediately), Face 2 = Twin B (triggers ORANGE Verify Identity)
    twin_probe = _similar_vec(twin_env["vec_twin_b"], 955, target_cosine=0.96)
    d_mf, e_mf = _mock_stream([
        [
            {"bbox": b1, "face_box": fb1, "gray_48": _make_gray_thumb(10, 0), "embedding": twin_env["vec_norm"], "yaw": -1.0},
            {"bbox": b2, "face_box": fb2, "gray_48": _make_gray_thumb(11, 0), "embedding": twin_probe, "yaw": 1.0},
        ],
        [
            {"bbox": b1, "face_box": fb1, "gray_48": _make_gray_thumb(10, 4), "embedding": twin_env["vec_norm"], "yaw": 2.0},
            {"bbox": b2, "face_box": fb2, "gray_48": _make_gray_thumb(11, 4), "embedding": twin_probe, "yaw": -2.0},
        ],
    ])
    sid = f"mf_twin_{twin_env['tag']}"
    with patch.object(face_engine, "detect_multi_face_boxes", side_effect=d_mf), patch.object(face_engine, "extract_face_features_for_box", side_effect=e_mf):
        rmf = client.post("/scanner/analyze-multi", headers=hdr, json={"session_id": sid, "frames": [_dummy_b64(10), _dummy_b64(11)], "reset_tracks": True})
    assert rmf.status_code == 200, rmf.text
    faces = rmf.json()["faces"]
    f_norm = next(f for f in faces if f["track_id"] == 1)
    f_twin = next(f for f in faces if f["track_id"] == 2)

    assert f_norm["visual_status"] == "GREEN"
    assert f_norm["attendance_status"] == "MARKED"
    assert f_norm["employee_name"] == "Normal Employee"

    assert f_twin["visual_status"] == "ORANGE"
    assert f_twin["recognition_status"] == "AMBIGUOUS_IDENTITY"
    assert f_twin["status_label"] == "SIMILAR FACE DETECTED - VERIFY IDENTITY"
    assert f_twin["employee_name"] is None
    assert "Twin Brother" not in str(f_twin)
    sv = f_twin["pending_secondary_verification"]
    assert sv and "Similar facial profiles detected" in sv["message"]

    # Ensure neither Twin A nor Twin B has attendance yet
    with session_scope() as db:
        assert db.query(AttendanceRecord).filter(AttendanceRecord.user_id.in_([twin_env["twin_a_id"], twin_env["twin_b_id"]])).count() == 0

    # Wrong employee ID / cross-company employee / unrelated company employee / wrong PIN rejected
    assert client.post(
        "/scanner/secondary-verify", headers=hdr,
        json={"verification_token": sv["verification_token"], "employee_code": "INVALID-999", "pin": twin_env["pin_b"]},
    ).status_code == 401
    assert client.post(
        "/scanner/secondary-verify", headers=hdr,
        json={"verification_token": sv["verification_token"], "employee_code": twin_env["other_emp_code"], "pin": "9191"},
    ).status_code == 401
    # Cannot type Normal Employee's code & PIN for Twin face (candidate binding enforces 403!)
    assert client.post(
        "/scanner/secondary-verify", headers=hdr,
        json={"verification_token": sv["verification_token"], "employee_code": twin_env["norm_code"], "pin": twin_env["pin_n"]},
    ).status_code == 403

    # Note: 3 failures invalidate that token -> re-scan twin to get fresh token, then verify wrong PIN & right PIN
    with patch.object(face_engine, "detect_multi_face_boxes", side_effect=d_mf), patch.object(face_engine, "extract_face_features_for_box", side_effect=e_mf):
        # Issue fresh token for clean check-in verification
        d_f, e_f = _mock_stream([
            [{"bbox": b2, "face_box": fb2, "gray_48": _make_gray_thumb(12, 0), "embedding": twin_probe}],
            [{"bbox": b2, "face_box": fb2, "gray_48": _make_gray_thumb(12, 4), "embedding": twin_probe}],
        ])
    with patch.object(face_engine, "detect_multi_face_boxes", side_effect=d_f), patch.object(face_engine, "extract_face_features_for_box", side_effect=e_f):
        rf2 = client.post("/scanner/analyze-multi", headers=hdr, json={"session_id": f"tw2_{twin_env['tag']}", "frames": [_dummy_b64(12), _dummy_b64(13)], "reset_tracks": True})
    sv2 = rf2.json()["faces"][0]["pending_secondary_verification"]

    # Wrong PIN -> 401 & SecurityEvent logged
    bad_pin_resp = client.post(
        "/scanner/secondary-verify", headers=hdr,
        json={"verification_token": sv2["verification_token"], "employee_code": twin_env["twin_b_code"], "pin": "0101"},
    )
    assert bad_pin_resp.status_code == 401
    assert bad_pin_resp.json()["decision"] == "IDENTITY_VERIFICATION_FAILED"

    # Correct Employee ID + PIN for Twin Brother B -> marks Twin B cleanly, never touches Twin A!
    ok_resp = client.post(
        "/scanner/secondary-verify", headers=hdr,
        json={"verification_token": sv2["verification_token"], "employee_code": twin_env["twin_b_code"], "pin": twin_env["pin_b"]},
    )
    assert ok_resp.status_code == 200, ok_resp.text
    assert ok_resp.json()["action"] == "CHECK_IN"
    assert ok_resp.json()["user_name"] == "Twin Brother B"

    # Replay of same token blocked
    assert client.post(
        "/scanner/secondary-verify", headers=hdr,
        json={"verification_token": sv2["verification_token"], "employee_code": twin_env["twin_b_code"], "pin": twin_env["pin_b"]},
    ).status_code == 401

    with session_scope() as db:
        assert db.query(AttendanceRecord).filter(AttendanceRecord.user_id == twin_env["twin_b_id"]).count() == 1
        assert db.query(AttendanceRecord).filter(AttendanceRecord.user_id == twin_env["twin_a_id"]).count() == 0
        # Ensure plaintext PIN is never stored or leaked
        tb_row = db.query(User).filter(User.id == twin_env["twin_b_id"]).one()
        assert tb_row.secondary_pin_hash.startswith("$argon2id$")
        assert twin_env["pin_b"] not in tb_row.secondary_pin_hash

    # Second scan of Twin B triggers ambiguity -> verified by PIN -> returns LEAVE_OR_STAY_PROMPT -> LEAVE checks out without duplicate record!
    d_f3, e_f3 = _mock_stream([
        [{"bbox": b2, "face_box": fb2, "gray_48": _make_gray_thumb(14, 0), "embedding": twin_probe}],
        [{"bbox": b2, "face_box": fb2, "gray_48": _make_gray_thumb(14, 4), "embedding": twin_probe}],
    ])
    with patch.object(face_engine, "detect_multi_face_boxes", side_effect=d_f3), patch.object(face_engine, "extract_face_features_for_box", side_effect=e_f3):
        rf3 = client.post("/scanner/analyze-multi", headers=hdr, json={"session_id": f"tw3_{twin_env['tag']}", "frames": [_dummy_b64(14), _dummy_b64(15)], "reset_tracks": True})
    sv3 = rf3.json()["faces"][0]["pending_secondary_verification"]
    ok_2nd = client.post(
        "/scanner/secondary-verify", headers=hdr,
        json={"verification_token": sv3["verification_token"], "employee_code": twin_env["twin_b_code"], "pin": twin_env["pin_b"]},
    ).json()
    assert ok_2nd["action"] == "LEAVE_OR_STAY_PROMPT"
    dec_r = client.post(
        "/scanner/decision", headers=hdr,
        json={"attendance_id": ok_2nd["attendance_id"], "decision": "LEAVE", "decision_token": ok_2nd["decision_token"]},
    )
    assert dec_r.status_code == 200
    assert dec_r.json()["action"] == "LEAVE"
    with session_scope() as db:
        assert db.query(AttendanceRecord).filter(AttendanceRecord.user_id == twin_env["twin_b_id"]).count() == 1


def test_15_admin_flag_employee_pin_endpoint_calibration_and_ui_statuses(twin_env):
    # Admin flags Normal Employee for extra verification & sets Argon2id PIN; employee can update own PIN via password
    dash_hdr = {"Authorization": f"Bearer {twin_env['ca_tok']}", "X-Dashboard-Auth": twin_env["dash_tok"]}
    r_upd = client.put(
        f"/dashboard/employees/{twin_env['norm_id']}",
        headers=dash_hdr,
        json={"require_secondary_verification": True, "secondary_pin": "6482"},
    )
    assert r_upd.status_code == 200, r_upd.text
    r_self = client.put(
        "/auth/me/secondary-pin",
        headers={"Authorization": f"Bearer {twin_env['emp_tok']}"},
        json={"current_password": twin_env["pw"], "new_pin": "3917", "confirm_pin": "3917"},
    )
    assert r_self.status_code == 200
    assert r_self.json()["has_secondary_pin"] is True

    # Calibrate threshold & margin measuring FAR and FRR cleanly across genuine, impostor & twin validation trials
    samples = [
        {"top1_sim": 0.78, "top2_sim": 0.24, "is_genuine": True, "top1_correct": True, "is_twin_or_lookalike": False},
        {"top1_sim": 0.69, "top2_sim": 0.21, "is_genuine": True, "top1_correct": True, "is_twin_or_lookalike": False},
        {"top1_sim": 0.31, "top2_sim": 0.25, "is_genuine": False, "top1_correct": False, "is_twin_or_lookalike": False},
        {"top1_sim": 0.72, "top2_sim": 0.69, "is_genuine": True, "top1_correct": False, "is_twin_or_lookalike": True},
        {"top1_sim": 0.65, "top2_sim": 0.62, "is_genuine": True, "top1_correct": False, "is_twin_or_lookalike": True},
    ]
    cal = calibrate_similarity_thresholds(samples)
    assert cal["far"] == 0.0
    assert cal["frr"] == 0.0
    assert cal["twin_auto_accept_rate"] == 0.0

    # Test single-sequence /scanner/analyze ambiguous prompt + 5-failure brute-force PIN lockout
    hdr = {"Authorization": f"Bearer {twin_env['ca_tok']}"}
    ch = challenge_store.create(twin_env["comp_a_id"], 1)
    ch_id = client.post("/scanner/liveness/init", headers=hdr).json()["challenge_id"]
    twin_probe = _similar_vec(twin_env["vec_twin_a"], 958, target_cosine=0.95)
    seq_frames = [_dummy_b64(41 + i) for i in range(4)]

    def _mock_seq_extract(b64, require_liveness=False, expected_pose=None, return_image=False):
        idx = seq_frames.index(b64) if b64 in seq_frames else 0
        res = {
            "embedding": twin_probe,
            "dim": 512,
            "bbox_xyxy": (60, 40, 200, 200),
            "face_box": [0.2, 0.16, 0.62, 0.83],
            "blur_score": 140.0,
            "brightness": 130.0,
            "liveness_score": 0.92,
            "pad": {
                "model_version": pad_engine.MODEL_VERSION,
                "adjusted_live_prob": 0.92,
                "print_prob": 0.03,
                "replay_prob": 0.05,
                "verdict": "LIVE",
                "attack_category": None,
            },
            "head_pose": {"yaw": float(-8 + idx * 5), "pitch": 0.0, "roll": 0.0, "nose_x_ratio": float(-0.08 + idx * 0.05), "nose_y_ratio": 0.05},
            "model_name": "insightface_buffalo_sc",
        }
        if return_image:
            res["image_bgr"] = np.full((240, 320, 3), 120 + idx * 8, dtype=np.uint8)
        return res

    with patch.object(face_engine, "extract_embedding", side_effect=_mock_seq_extract), patch(
        "backend.services.security_decision.verify_temporal_liveness",
        return_value={"passed": True, "metrics": {"yaw_delta": 15.0}},
    ):
        seq_res = client.post(
            "/scanner/analyze",
            headers=hdr,
            json={"challenge_id": ch_id, "frames": seq_frames},
        )
    assert seq_res.status_code == 200, seq_res.text
    sd = seq_res.json()
    assert sd["ok"] is False
    assert sd["decision"] == "AMBIGUOUS_IDENTITY"
    assert sd["requires_secondary_verification"] is True
    assert sd["message"] == "Similar facial profiles detected. Additional verification required."

    # Brute-force PIN lockout check (5 wrong tries on Twin A locks account with 429)
    from backend.services.twin_verification_service import issue_ambiguity_token
    got_429 = False
    for attempt in range(6):
        fresh_tok = issue_ambiguity_token(
            company_id=twin_env["comp_a_id"],
            scanner_user_id=1,
            candidate_ids=[twin_env["twin_a_id"], twin_env["twin_b_id"]],
            similarity_score=0.88,
            liveness_score=0.92,
            blur_score=140.0,
            brightness_score=130.0,
            reason="TWIN_FLAG_ENABLED",
        )
        r_try = client.post(
            "/scanner/secondary-verify",
            headers=hdr,
            json={"verification_token": fresh_tok, "employee_code": twin_env["twin_a_code"], "pin": f"99{attempt}1"},
        )
        if r_try.status_code == 429:
            got_429 = True
            break
    assert got_429 is True

    # Verify all 4 required Scanner UI status strings exist cleanly in live_scanner_component/index.html
    html_src = Path("D:/FACE AI/frontend/components/live_scanner_component/index.html").read_text(encoding="utf-8")
    for marker in (
        "DETECTING FACE",
        "IDENTITY VERIFIED",
        "SIMILAR FACE DETECTED - VERIFY IDENTITY",
        "IDENTITY VERIFICATION FAILED",
        "/scanner/secondary-verify",
        "Please look directly at the camera.",
        "Identity Verified. Opening Company Dashboard...",
    ):
        assert marker in html_src


def test_simplified_front_pose_dashboard_verify_and_ambiguity_guard(twin_env):
    hdr = {"Authorization": f"Bearer {twin_env['ca_tok']}"}
    # Enroll Admin A with clean vector BEFORE calling /face-verify/init
    vec_adm = _unit_vec(777)
    with session_scope() as db:
        adm = db.query(User).filter(User.company_id == twin_env["comp_a_id"], User.role == "Company_Admin").one()
        adm_id = adm.id
        adm.face_enrolled = True
        db.add(FaceEmbedding(
            user_id=adm.id, company_id=twin_env["comp_a_id"], pose_label="aggregate",
            embedding_dim=512, embedding_encrypted=encrypt_embedding(vec_adm),
            model_name="insightface_buffalo_sc", quality_score=0.95, status="Active",
        ))
    face_engine.invalidate_company_cache(twin_env["comp_a_id"])

    init_r = client.post("/dashboard/face-verify/init", headers=hdr)
    assert init_r.status_code == 200, init_r.text
    init_d = init_r.json()
    assert init_d["challenge_type"] == "front_steady_liveness"
    assert init_d["axis"] == "front"
    assert init_d["pose_mode"] == "single_front_pose"
    assert init_d["instruction"] == "Please look directly at the camera."
    for turn_word in ("turn slightly left", "turn slightly right", "upward", "downward"):
        assert turn_word not in init_d["instruction"].lower()

    # Employee registration still preserves 5-direction sequence!
    from backend.services.enrollment_session import POSE_SEQUENCE
    assert POSE_SEQUENCE == ("front", "left", "right", "up", "down")

    frames = [_dummy_b64(81 + i) for i in range(4)]

    def _front_steady_extractor(b64, require_liveness=False, expected_pose=None, return_image=False, **kwargs):
        i = frames.index(b64) if b64 in frames else 0
        y = float((i % 2) * 0.4 - 0.2)  # Tiny natural steady gaze (< 0.5 deg, NO left/right turn!)
        p = float((i % 3) * 0.3 - 0.3)
        return {
            "embedding": vec_adm,
            "dim": 512,
            "bbox_xyxy": (60, 40, 200, 200),
            "face_box": [0.2, 0.16, 0.62, 0.83],
            "blur_score": 150.0,
            "brightness": 130.0,
            "liveness_score": 0.93,
            "pad": {
                "model_version": pad_engine.MODEL_VERSION,
                "adjusted_live_prob": 0.93, "print_prob": 0.03, "replay_prob": 0.04,
                "verdict": "LIVE", "attack_category": None,
            },
            "head_pose": {"yaw": y, "pitch": p, "roll": 0.1, "interocular_px": 54.0, "nose_x_ratio": y * 0.008, "nose_y_ratio": 0.2 + p * 0.008},
            "image_bgr": np.full((120, 120, 3), 100 + i * 7, dtype=np.uint8) if return_image else None,
        }

    with patch.object(face_engine, "extract_embedding", side_effect=_front_steady_extractor):
        vr = client.post("/dashboard/face-verify/verify", headers=hdr, json={"challenge_id": init_d["challenge_id"], "frames": frames})
    assert vr.status_code == 200, vr.text
    vd = vr.json()
    assert vd["ok"] is True
    assert vd["visual_status"] == "GREEN"
    assert vd["status_label"] == "ADMIN VERIFIED"
    assert vd["message"] == "Identity Verified. Opening Company Dashboard..."

    # If a flagged twin/similar profile overlaps the admin's score, dashboard access is withheld (AMBIGUOUS_IDENTITY -> 403)!
    with session_scope() as db:
        db.query(User).filter(User.id == adm_id).update({"require_secondary_verification": True})
    init_r2 = client.post("/dashboard/face-verify/init", headers=hdr).json()
    with patch.object(face_engine, "extract_embedding", side_effect=_front_steady_extractor):
        vr_amb = client.post("/dashboard/face-verify/verify", headers=hdr, json={"challenge_id": init_r2["challenge_id"], "frames": frames})
    assert vr_amb.status_code == 403
    assert vr_amb.json()["outcome"] == "AMBIGUOUS_IDENTITY"
    assert "dashboard_auth_token" not in vr_amb.json()
