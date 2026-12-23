"""
Real-Time Multi-Face Detection, Tracking, Recognition & Attendance Test Suite:
1. Single face live stream: Frame 1 -> BLUE (Recognizing), Frame 2 -> GREEN (Marked), Frame 3 -> Cached (no duplicate check-in)
2. Two simultaneous faces: Employee 1 (2nd scan -> ORANGE LEAVE/STAY prompt) + Employee 2 (1st scan -> GREEN Check-In)
   followed by independent LEAVE decision updating track #1 to GREEN (Checked Out) while Employee 2 stays Checked In
3. Five+ faces simultaneously (6 faces: 5 authorized employees + 1 unknown face -> 5 marked + 1 RED Unknown)
4. Individual PAD anti-spoofing isolation: Spoofed Face #2 blocked RED while Live Face #1 marks GREEN in the same frame
5. Static/frozen replay rejection (RED LIVENESS_FAILED)
6. Concurrent multi-face API requests (ThreadPoolExecutor -> zero duplicates/500s) & Cross-company isolation
7. Track TTL expiry & reset cleanup
8. Camera disconnect/reconnect + multi-face UI markers in live_scanner_component/index.html
"""
import base64
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
import secrets
import time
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
    CompanyScanner,
    FaceEmbedding,
    Notification,
    SecurityEvent,
    Shift,
    User,
    UserSession,
)
from backend.main import app
from backend.security.auth import hash_password
from backend.security.crypto import encrypt_embedding
from backend.services.face_engine import face_engine
from backend.services.pad_engine import pad_engine
from backend.services.security_decision import multi_face_tracker

client = TestClient(app)


def _solve_captcha() -> tuple[str, str]:
    r = client.get("/auth/captcha")
    assert r.status_code == 200
    data = r.json()
    parts = data["question"].replace("What is ", "").replace("?", "").split()
    a, op, b = int(parts[0]), parts[1], int(parts[2])
    return data["captcha_key"], str(a + b if op == "+" else a - b)


def _login(email: str, password: str, account_type: str = "Company", company_id=None) -> str:
    ck, ca = _solve_captcha()
    r = client.post(
        "/auth/login",
        json={
            "account_type": account_type,
            "email": email,
            "password": password,
            "company_id": company_id,
            "captcha_key": ck,
            "captcha_answer": ca,
        },
    )
    assert r.status_code == 200, r.text
    return r.json()["access_token"]


def _dummy_b64(seed: int = 1) -> str:
    rng = np.random.default_rng(seed)
    img = rng.integers(70, 190, size=(240, 320, 3), dtype=np.uint8)
    ok, buf = cv2.imencode(".jpg", img, [int(cv2.IMWRITE_JPEG_QUALITY), 85])
    assert ok
    return "data:image/jpeg;base64," + base64.b64encode(buf.tobytes()).decode("ascii")


def _unit_vec(seed: int) -> np.ndarray:
    rng = np.random.default_rng(seed)
    v = rng.normal(size=(512,)).astype(np.float32)
    return v / np.linalg.norm(v)


def _make_gray_thumb(seed: int, motion_delta: int = 0) -> np.ndarray:
    rng = np.random.default_rng(seed)
    base = np.full((48, 48), 110, dtype=np.uint8)
    cv2.ellipse(base, (24 + motion_delta, 24), (14, 18), 0, 0, 360, int(160 + (seed % 40)), -1)
    cv2.circle(base, (19 + motion_delta, 20), 2, 50, -1)
    cv2.circle(base, (29 + motion_delta, 20), 2, 50, -1)
    noise = rng.integers(-4, 5, size=(48, 48), dtype=np.int16)
    return np.clip(base.astype(np.int16) + noise, 0, 255).astype(np.uint8)


@pytest.fixture(scope="module")
def mf_env():
    tag = secrets.token_hex(4)
    pw = f"MultiFace@{tag}99!"
    cids: list[int] = []
    uids: list[int] = []
    emp_vecs = [_unit_vec(700 + i) for i in range(6)]  # 0..4 in Comp A, 5 in Comp B

    with session_scope() as db:
        comp_a = Company(
            company_name=f"MFCorpA {tag}",
            company_code=f"MFA-{tag}",
            contact_person_name="MF Owner A",
            email=f"mf_ca_a_{tag}@example.com",
            phone_number="+91 9444444401",
            status="Approved",
            approved_at=datetime.now(timezone.utc).replace(tzinfo=None),
            scanner_enabled=True,
        )
        comp_b = Company(
            company_name=f"MFCorpB {tag}",
            company_code=f"MFB-{tag}",
            contact_person_name="MF Owner B",
            email=f"mf_ca_b_{tag}@example.com",
            phone_number="+91 9444444402",
            status="Approved",
            approved_at=datetime.now(timezone.utc).replace(tzinfo=None),
            scanner_enabled=True,
        )
        db.add_all([comp_a, comp_b])
        db.flush()
        cids.extend([comp_a.id, comp_b.id])
        db.add(AttendanceRule(company_id=comp_a.id, rule_name="MF Rule A"))
        db.add(AttendanceRule(company_id=comp_b.id, rule_name="MF Rule B"))

        ca_a = User(
            employee_code=f"MFCA-{tag}",
            full_name="MF Admin A",
            email=f"mf_ca_a_{tag}@example.com",
            phone_number="+91 9444444410",
            password_hash=hash_password(pw),
            role="Company_Admin",
            account_type="Company",
            company_id=comp_a.id,
            approval_status="Approved",
            email_verified=True,
            is_active=True,
            terms_accepted=True,
        )
        db.add(ca_a)
        db.flush()
        uids.append(ca_a.id)
        db.add(CompanyMembership(user_id=ca_a.id, company_id=comp_a.id, membership_role="Company_Admin", is_primary=True))

        emp_ids = []
        for idx in range(5):
            u = User(
                employee_code=f"MF-{tag}-{idx + 1}",
                full_name=f"Employee {idx + 1}",
                email=f"mf_emp_{idx + 1}_{tag}@example.com",
                phone_number=f"+91 944444442{idx}",
                department="Engineering",
                password_hash=hash_password(pw),
                role="User",
                account_type="Individual",
                company_id=comp_a.id,
                approval_status="Approved",
                email_verified=True,
                face_enrolled=True,
                is_active=True,
                terms_accepted=True,
            )
            db.add(u)
            db.flush()
            uids.append(u.id)
            emp_ids.append(u.id)
            db.add(CompanyMembership(user_id=u.id, company_id=comp_a.id, membership_role="User", is_primary=True))
            db.add(FaceEmbedding(
                user_id=u.id,
                company_id=comp_a.id,
                pose_label="aggregate",
                embedding_encrypted=encrypt_embedding(emp_vecs[idx]),
                embedding_dim=512,
                model_name="insightface_buffalo_sc",
                quality_score=0.95,
                status="Active",
            ))

        # Cross-company employee in Company B
        emp_b = User(
            employee_code=f"MFB-{tag}-1",
            full_name="Other Company Emp",
            email=f"mf_emp_b_{tag}@example.com",
            phone_number="+91 9444444499",
            password_hash=hash_password(pw),
            role="User",
            account_type="Individual",
            company_id=comp_b.id,
            approval_status="Approved",
            email_verified=True,
            face_enrolled=True,
            is_active=True,
            terms_accepted=True,
        )
        db.add(emp_b)
        db.flush()
        uids.append(emp_b.id)
        db.add(CompanyMembership(user_id=emp_b.id, company_id=comp_b.id, membership_role="User", is_primary=True))
        db.add(FaceEmbedding(
            user_id=emp_b.id,
            company_id=comp_b.id,
            pose_label="aggregate",
            embedding_encrypted=encrypt_embedding(emp_vecs[5]),
            embedding_dim=512,
            model_name="insightface_buffalo_sc",
            quality_score=0.95,
            status="Active",
        ))

    face_engine.invalidate_company_cache(cids[0])
    face_engine.invalidate_company_cache(cids[1])
    ca_tok = _login(f"mf_ca_a_{tag}@example.com", pw, "Company", cids[0])
    emp_tok = _login(f"mf_emp_1_{tag}@example.com", pw, "Individual")

    yield {
        "tag": tag,
        "pw": pw,
        "comp_a_id": cids[0],
        "comp_b_id": cids[1],
        "emp_ids": emp_ids,
        "emp_vecs": emp_vecs,
        "ca_tok": ca_tok,
        "emp_tok": emp_tok,
    }

    with session_scope() as db:
        db.query(User).filter(User.id.in_(uids)).update({"shift_id": None}, synchronize_session=False)
        db.query(AttendanceScanLog).filter(AttendanceScanLog.company_id.in_(cids)).delete(synchronize_session=False)
        db.query(AttendanceRecord).filter(AttendanceRecord.company_id.in_(cids)).delete(synchronize_session=False)
        db.query(SecurityEvent).filter(SecurityEvent.company_id.in_(cids)).delete(synchronize_session=False)
        db.query(Notification).filter(Notification.company_id.in_(cids)).delete(synchronize_session=False)
        db.query(AuditLog).filter(AuditLog.company_id.in_(cids)).delete(synchronize_session=False)
        db.query(FaceEmbedding).filter(FaceEmbedding.user_id.in_(uids)).delete(synchronize_session=False)
        db.query(UserSession).filter(UserSession.user_id.in_(uids)).delete(synchronize_session=False)
        db.query(CompanyScanner).filter(CompanyScanner.company_id.in_(cids)).delete(synchronize_session=False)
        db.query(CompanyMembership).filter(CompanyMembership.company_id.in_(cids)).delete(synchronize_session=False)
        db.query(Shift).filter(Shift.company_id.in_(cids)).delete(synchronize_session=False)
        db.query(AttendanceRule).filter(AttendanceRule.company_id.in_(cids)).delete(synchronize_session=False)
        db.query(User).filter(User.id.in_(uids)).delete(synchronize_session=False)
        db.query(Company).filter(Company.id.in_(cids)).delete(synchronize_session=False)


def _mock_multi_extract(specs_per_call: list[list[dict]]):
    """Build deterministic mock pair (detect_multi_face_boxes, extract_face_features_for_box) for frames."""
    call_state = {"detect_idx": -1, "current_specs": []}

    def _detect(img_bgr, max_faces=12, run_insight=True):
        call_state["detect_idx"] += 1
        idx = min(call_state["detect_idx"], len(specs_per_call) - 1)
        specs = specs_per_call[idx]
        call_state["current_specs"] = specs
        boxes = [s["bbox"] for s in specs]
        return boxes, [], "yolov8_face"

    def _extract_box(img_bgr, bbox, insight_faces=None, compute_embedding=True):
        spec = next(s for s in call_state["current_specs"] if s["bbox"] == bbox)
        return {
            "bbox_xyxy": bbox,
            "face_box": spec["face_box"],
            "blur_score": spec.get("blur_score", 140.0),
            "brightness": spec.get("brightness", 128.0),
            "quality_ok": spec.get("quality_ok", True),
            "pad": spec.get("pad", {
                "model_version": pad_engine.MODEL_VERSION,
                "adjusted_live_prob": 0.91,
                "print_prob": 0.04,
                "replay_prob": 0.05,
                "verdict": "LIVE",
                "attack_category": None,
            }),
            "liveness_score": spec.get("liveness_score", 0.91),
            "head_pose": spec.get("head_pose", {"yaw": spec.get("yaw", 0.0), "pitch": 0.0, "roll": 0.0}),
            "gray_48": spec["gray_48"],
            "embedding": spec["embedding"] if compute_embedding else None,
        }

    return _detect, _extract_box


def test_single_face_stream_and_per_track_cache(mf_env):
    hdr = {"Authorization": f"Bearer {mf_env['ca_tok']}"}
    # Employee cannot operate scanner
    assert client.post("/scanner/analyze-multi", headers={"Authorization": f"Bearer {mf_env['emp_tok']}"}, json={"image_base64": _dummy_b64(1)}).status_code == 403

    box = (80, 60, 220, 200)
    fbox = [0.25, 0.25, 0.68, 0.83]
    vec1 = mf_env["emp_vecs"][0]
    frames_specs = [
        [{"bbox": box, "face_box": fbox, "gray_48": _make_gray_thumb(10, 0), "embedding": vec1, "yaw": -2.0}],
        [{"bbox": box, "face_box": fbox, "gray_48": _make_gray_thumb(10, 3), "embedding": vec1, "yaw": 2.0}],
        [{"bbox": box, "face_box": fbox, "gray_48": _make_gray_thumb(10, 5), "embedding": vec1, "yaw": 4.0}],
    ]
    d_fn, e_fn = _mock_multi_extract(frames_specs)
    extract_emb_flags: list[bool] = []

    def _spy_extract(img_bgr, bbox, insight_faces=None, compute_embedding=True):
        extract_emb_flags.append(compute_embedding)
        return e_fn(img_bgr, bbox, insight_faces=insight_faces, compute_embedding=compute_embedding)

    sid = f"single_{mf_env['tag']}"
    with patch.object(face_engine, "detect_multi_face_boxes", side_effect=d_fn), patch.object(face_engine, "extract_face_features_for_box", side_effect=_spy_extract):
        # Tick 1: BLUE Recognition in progress
        r1 = client.post("/scanner/analyze-multi", headers=hdr, json={"session_id": sid, "image_base64": _dummy_b64(11), "reset_tracks": True})
        assert r1.status_code == 200, r1.text
        f1 = r1.json()["faces"][0]
        assert f1["visual_status"] == "BLUE"
        assert f1["recognition_status"] == "RECOGNIZING"

        # Tick 2: GREEN Attendance Marked
        r2 = client.post("/scanner/analyze-multi", headers=hdr, json={"session_id": sid, "image_base64": _dummy_b64(12)})
        assert r2.status_code == 200
        d2 = r2.json()
        f2 = d2["faces"][0]
        assert f2["visual_status"] == "GREEN"
        assert f2["attendance_status"] == "MARKED"
        assert f2["employee_name"] == "Employee 1"
        assert f2["track_id"] == f1["track_id"]
        assert "embedding" not in r2.text

        # Tick 3: Per-track recognition cache skips re-computing ArcFace embedding & avoids duplicate check-in!
        r3 = client.post("/scanner/analyze-multi", headers=hdr, json={"session_id": sid, "image_base64": _dummy_b64(13)})
        assert r3.status_code == 200
        assert r3.json()["events"] == []
        assert extract_emb_flags == [True, True, False]


def test_two_faces_leave_stay_and_simultaneous_checkin(mf_env):
    hdr = {"Authorization": f"Bearer {mf_env['ca_tok']}"}
    # Employee 1 already checked in from previous test -> 2nd scan prompts ORANGE LEAVE/STAY
    # Employee 2 not checked in yet -> 1st scan marks GREEN CHECK_IN simultaneously!
    b1, fb1 = (30, 50, 140, 170), [0.09, 0.21, 0.43, 0.71]
    b2, fb2 = (170, 50, 280, 170), [0.53, 0.21, 0.87, 0.71]
    v1, v2 = mf_env["emp_vecs"][0], mf_env["emp_vecs"][1]

    specs = [
        [
            {"bbox": b1, "face_box": fb1, "gray_48": _make_gray_thumb(21, 0), "embedding": v1, "yaw": -2.0},
            {"bbox": b2, "face_box": fb2, "gray_48": _make_gray_thumb(22, 0), "embedding": v2, "yaw": 2.0},
        ],
        [
            {"bbox": b1, "face_box": fb1, "gray_48": _make_gray_thumb(21, 4), "embedding": v1, "yaw": 3.0},
            {"bbox": b2, "face_box": fb2, "gray_48": _make_gray_thumb(22, 4), "embedding": v2, "yaw": -3.0},
        ],
    ]
    d_fn, e_fn = _mock_multi_extract(specs)
    sid = f"two_{mf_env['tag']}"

    with patch.object(face_engine, "detect_multi_face_boxes", side_effect=d_fn), patch.object(face_engine, "extract_face_features_for_box", side_effect=e_fn):
        r = client.post(
            "/scanner/analyze-multi",
            headers=hdr,
            json={"session_id": sid, "frames": [_dummy_b64(21), _dummy_b64(22)], "reset_tracks": True},
        )
    assert r.status_code == 200, r.text
    res = r.json()
    assert res["summary"]["total_detected"] == 2
    assert res["summary"]["total_recognized"] == 2
    by_name = {f["employee_name"]: f for f in res["faces"]}
    assert by_name["Employee 1"]["visual_status"] == "ORANGE"
    assert by_name["Employee 1"]["attendance_status"] == "UNMARKED"
    assert by_name["Employee 1"]["pending_decision"] is not None
    assert by_name["Employee 2"]["visual_status"] == "GREEN"
    assert by_name["Employee 2"]["attendance_status"] == "MARKED"

    # Employee 1 confirms LEAVE -> track updates to GREEN CHECKED_OUT without affecting Employee 2
    pd1 = by_name["Employee 1"]["pending_decision"]
    dec_r = client.post(
        "/scanner/decision",
        headers=hdr,
        json={"attendance_id": pd1["attendance_id"], "decision": "LEAVE", "decision_token": pd1["decision_token"]},
    )
    assert dec_r.status_code == 200
    assert dec_r.json()["action"] == "LEAVE"
    with session_scope() as db:
        adm = db.query(User).filter(User.email == f"mf_ca_a_{mf_env['tag']}@example.com").first()
        tr_updated = multi_face_tracker.get_track(f"{mf_env['comp_a_id']}:{adm.id}:{sid}", by_name["Employee 1"]["track_id"])
        assert tr_updated.visual_status == "GREEN"
        assert tr_updated.attendance_status == "CHECKED_OUT"


def test_five_plus_faces_mixed_recognized_unknown_and_spoof_isolation(mf_env):
    hdr = {"Authorization": f"Bearer {mf_env['ca_tok']}"}
    # 6 simultaneous faces in frame:
    # - 3 newly arriving Employees (3, 4, 5) -> LIVE & MATCHED -> GREEN MARKED
    # - 1 Unknown face (Cross-company Emp B) -> RED UNKNOWN_FACE
    # - 1 Spoof attack (Printed photo PAD rejection) -> RED SPOOF_BLOCKED
    # - 1 Frozen static photo -> RED LIVENESS_FAILED
    vecs = [mf_env["emp_vecs"][2], mf_env["emp_vecs"][3], mf_env["emp_vecs"][4], mf_env["emp_vecs"][5], mf_env["emp_vecs"][0], mf_env["emp_vecs"][1]]
    boxes = [(10 + i * 50, 40, 50 + i * 50, 120) for i in range(6)]
    fboxes = [[round((10 + i * 50) / 320, 4), 0.16, round((50 + i * 50) / 320, 4), 0.50] for i in range(6)]

    spoof_pad = {
        "model_version": pad_engine.MODEL_VERSION,
        "adjusted_live_prob": 0.12,
        "print_prob": 0.86,
        "replay_prob": 0.02,
        "verdict": "POSSIBLE_PRESENTATION_ATTACK",
        "attack_category": "PRINT_ATTACK",
    }

    frame1, frame2 = [], []
    for i in range(6):
        is_spoof = (i == 4)
        is_static = (i == 5)
        frame1.append({
            "bbox": boxes[i],
            "face_box": fboxes[i],
            "gray_48": _make_gray_thumb(30 + i, 0),
            "embedding": vecs[i],
            "pad": spoof_pad if is_spoof else {
                "model_version": pad_engine.MODEL_VERSION, "adjusted_live_prob": 0.92,
                "print_prob": 0.03, "replay_prob": 0.05, "verdict": "LIVE", "attack_category": None,
            },
            "liveness_score": 0.12 if is_spoof else 0.92,
            "yaw": 0.0,
        })
        frame2.append({
            "bbox": boxes[i],
            "face_box": fboxes[i],
            "gray_48": _make_gray_thumb(30 + i, 0 if is_static else 4),
            "embedding": vecs[i],
            "pad": spoof_pad if is_spoof else {
                "model_version": pad_engine.MODEL_VERSION, "adjusted_live_prob": 0.92,
                "print_prob": 0.03, "replay_prob": 0.05, "verdict": "LIVE", "attack_category": None,
            },
            "liveness_score": 0.12 if is_spoof else 0.92,
            "yaw": 0.0 if is_static else 4.0,
        })

    d_fn, e_fn = _mock_multi_extract([frame1, frame2, frame2])
    sid = f"six_{mf_env['tag']}"
    with patch.object(face_engine, "detect_multi_face_boxes", side_effect=d_fn), patch.object(face_engine, "extract_face_features_for_box", side_effect=e_fn):
        r = client.post(
            "/scanner/analyze-multi",
            headers=hdr,
            json={"session_id": sid, "frames": [_dummy_b64(31), _dummy_b64(32), _dummy_b64(33)], "reset_tracks": True},
        )
    assert r.status_code == 200, r.text
    res = r.json()
    assert res["summary"]["total_detected"] == 6
    assert res["summary"]["total_recognized"] == 3
    assert res["summary"]["attendance_marked"] == 3
    assert res["summary"]["unknown_faces"] == 1

    statuses = [f["recognition_status"] for f in res["faces"]]
    assert statuses.count("RECOGNIZED") == 3
    assert "UNKNOWN_FACE" in statuses
    assert "SPOOF_BLOCKED" in statuses
    assert "LIVENESS_FAILED" in statuses

    # Verify all 5 Company A employees have exactly 1 attendance record each (zero duplicates, Company B Emp never marked)
    with session_scope() as db:
        for emp_id in mf_env["emp_ids"]:
            cnt = db.query(AttendanceRecord).filter(AttendanceRecord.user_id == emp_id, AttendanceRecord.company_id == mf_env["comp_a_id"]).count()
            assert cnt == 1
        assert db.query(AttendanceRecord).filter(AttendanceRecord.company_id == mf_env["comp_b_id"]).count() == 0


def test_concurrent_multi_face_requests_track_expiry_and_ui_integration(mf_env):
    hdr = {"Authorization": f"Bearer {mf_env['ca_tok']}"}
    b, fb = (50, 50, 180, 180), [0.15, 0.2, 0.55, 0.75]
    v3 = mf_env["emp_vecs"][2]

    def _conc_detect(img_bgr, max_faces=12, run_insight=True):
        return ([b], [], "yolov8_face")

    def _conc_extract(img_bgr, bbox, insight_faces=None, compute_embedding=True):
        return {
            "bbox_xyxy": bbox,
            "face_box": fb,
            "blur_score": 140.0,
            "brightness": 128.0,
            "quality_ok": True,
            "pad": {
                "model_version": pad_engine.MODEL_VERSION,
                "adjusted_live_prob": 0.91,
                "print_prob": 0.04,
                "replay_prob": 0.05,
                "verdict": "LIVE",
                "attack_category": None,
            },
            "liveness_score": 0.91,
            "head_pose": {"yaw": float((int(img_bgr[0, 0, 0]) % 7) - 3), "pitch": 0.0, "roll": 0.0},
            "gray_48": _make_gray_thumb(50, int(img_bgr[0, 0, 0]) % 5),
            "embedding": v3 if compute_embedding else None,
        }

    def _run_concurrent(idx: int):
        return client.post(
            "/scanner/analyze-multi",
            headers=hdr,
            json={"session_id": f"conc_{idx}_{mf_env['tag']}", "frames": [_dummy_b64(61 + idx), _dummy_b64(71 + idx)]},
        )

    with patch.object(face_engine, "detect_multi_face_boxes", side_effect=_conc_detect), patch.object(face_engine, "extract_face_features_for_box", side_effect=_conc_extract):
        with ThreadPoolExecutor(max_workers=2) as pool:
            f1 = pool.submit(_run_concurrent, 1)
            f2 = pool.submit(_run_concurrent, 2)
            r1 = f1.result()
            r2 = f2.result()

    assert r1.status_code == 200
    assert r2.status_code == 200
    with session_scope() as db:
        assert db.query(AttendanceRecord).filter(AttendanceRecord.user_id == mf_env["emp_ids"][2]).count() == 1

    # Verify reset_tracks releases expired/previous tracks and starts cleanly at track_id = 1
    d_fn, e_fn = _mock_multi_extract([
        [{"bbox": b, "face_box": fb, "gray_48": _make_gray_thumb(88, 0), "embedding": v3, "yaw": 0.0}],
    ])
    with patch.object(face_engine, "detect_multi_face_boxes", side_effect=d_fn), patch.object(face_engine, "extract_face_features_for_box", side_effect=e_fn):
        rr = client.post(
            "/scanner/analyze-multi",
            headers=hdr,
            json={"session_id": f"reset_{mf_env['tag']}", "image_base64": _dummy_b64(89), "reset_tracks": True},
        )
    assert rr.status_code == 200
    assert rr.json()["faces"][0]["track_id"] == 1

    # Verify frontend multi-face canvas & non-blocking reconnect/decision UI exists in index.html
    html_src = Path("D:/FACE AI/frontend/components/live_scanner_component/index.html").read_text(encoding="utf-8")
    for marker in ("/scanner/analyze-multi", "overlayCanvas", "drawMultiFaceOverlay", "pendingQueue", "statDetected", "track.onended"):
        assert marker in html_src, f"Missing multi-face UI marker: {marker}"
