"""
Tests verifying the root-cause solvePnP head-pose fix + 5-pose registration + background face handling + fast-fail optimization:
1. Canonical Y-down +Z-forward solvePnP produces wrap-free angles (FRONT ~0 deg instead of -179.9 deg!).
2. _validate_pose_label accepts valid FRONT, LEFT, RIGHT, UP, DOWN and rejects FRONT for angled poses.
3. _select_primary_box safely ignores a tiny distant background face during registration while rejecting two similarly sized people.
4. Fast-fail ordering in extract_embedding skips InsightFace ArcFace embedding when pose fails.
5. Full 5-pose enrollment via scan_enrollment_pose returns diagnostics in non-production and completes 5/5 cleanly.
"""
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import cv2
import numpy as np
import pytest

from backend.database.db import session_scope
from backend.services.common_face_scanner import scan_enrollment_pose
from backend.services.enrollment_session import POSE_SEQUENCE, enrollment_store
from backend.services.face_engine import FaceEngine, FaceQualityError, face_engine


def _make_landmarks(pts_dict: dict[int, tuple[float, float]], w: int = 640, h: int = 480) -> dict:
    return {
        idx: SimpleNamespace(x=x / w, y=y / h, z=0.0)
        for idx, (x, y) in pts_dict.items()
    }


def _pose_pts(nose, chin, le, re, lm, rm):
    return _make_landmarks({1: nose, 152: chin, 33: le, 263: re, 61: lm, 291: rm})


def test_solvepnp_head_pose_math_front_left_right_up_down():
    front = _pose_pts((320, 240), (320, 320), (270, 200), (370, 200), (285, 280), (355, 280))
    left = _pose_pts((290, 240), (305, 320), (260, 200), (345, 200), (275, 280), (335, 280))
    right = _pose_pts((350, 240), (335, 320), (295, 200), (380, 200), (305, 280), (365, 280))
    up = _pose_pts((320, 215), (320, 305), (270, 195), (370, 195), (285, 268), (355, 268))
    down = _pose_pts((320, 265), (320, 330), (270, 205), (370, 205), (285, 292), (355, 292))

    pf = FaceEngine._solve_head_pose_from_landmarks(front, 640, 480)
    pl = FaceEngine._solve_head_pose_from_landmarks(left, 640, 480)
    pr = FaceEngine._solve_head_pose_from_landmarks(right, 640, 480)
    pu = FaceEngine._solve_head_pose_from_landmarks(up, 640, 480)
    pd = FaceEngine._solve_head_pose_from_landmarks(down, 640, 480)

    # FRONT must be near 0 deg (previously pitch=-179.9, roll=-180.0!)
    assert abs(pf["pitch"]) < 10.0 and abs(pf["yaw"]) < 5.0 and abs(pf["roll"]) < 5.0, pf
    assert abs(pl["yaw"]) > 15.0 and abs(pr["yaw"]) > 15.0 and pl["yaw"] * pr["yaw"] < 0
    assert pu["pitch"] < -8.0 and pd["pitch"] > 8.0

    # Pose label validation
    assert FaceEngine._validate_pose_label("front", pf) is None
    assert FaceEngine._validate_pose_label("left", pl) is None
    assert FaceEngine._validate_pose_label("right", pr) is None
    assert FaceEngine._validate_pose_label("up", pu) is None
    assert FaceEngine._validate_pose_label("down", pd) is None

    # Straight front pose MUST be rejected when asked for left/right/up/down!
    assert FaceEngine._validate_pose_label("left", pf) is not None
    assert FaceEngine._validate_pose_label("right", pf) is not None
    assert FaceEngine._validate_pose_label("up", pf) is not None
    assert FaceEngine._validate_pose_label("down", pf) is not None


def test_select_primary_box_background_vs_two_foreground_people():
    # Foreground person (220x260 = 57,200 px²) + tiny distant background face (60x70 = 4,200 px² < 4% of 640x480=12,288)
    fg_and_bg = [(200, 100, 420, 360), (20, 20, 80, 90)]
    chosen, err = FaceEngine._select_primary_box(fg_and_bg, 640, 480, allow_background_ignore=True)
    assert err is None and chosen == (200, 100, 420, 360)

    # Strict attendance mode (allow_background_ignore=False) rejects multiple faces
    chosen_s, err_s = FaceEngine._select_primary_box(fg_and_bg, 640, 480, allow_background_ignore=False)
    assert chosen_s is None and err_s == "MULTIPLE_FACES"

    # Two similarly sized foreground people MUST be rejected even during registration
    two_fg = [(80, 100, 280, 340), (320, 110, 500, 340)]
    chosen_2, err_2 = FaceEngine._select_primary_box(two_fg, 640, 480, allow_background_ignore=True)
    assert chosen_2 is None and err_2 == "MULTIPLE_FACES"


def test_fast_fail_pose_mismatch_skips_insightface_and_returns_diagnostics():
    img = np.full((480, 640, 3), 150, dtype=np.uint8)
    cv2.rectangle(img, (210, 110), (430, 370), (195, 165, 140), -1)
    rng = np.random.default_rng(7)
    img = np.clip(img.astype(np.int16) + rng.integers(-25, 26, img.shape), 0, 255).astype(np.uint8)

    mock_insight = MagicMock()
    face_engine._ensure_init()
    orig_insight = face_engine._insight_app
    face_engine._insight_app = mock_insight
    try:
        with patch.object(face_engine, "decode_base64_image", return_value=img), \
             patch.object(face_engine, "_detect_faces_yolo_or_haar", return_value=[(210, 110, 430, 370)]), \
             patch.object(face_engine, "estimate_head_pose", return_value={"pitch": -2.0, "yaw": 35.0, "roll": 0.0}):
            with pytest.raises(FaceQualityError) as ei:
                face_engine.extract_embedding(
                    "dummy_b64",
                    expected_pose="front",
                    allow_background_ignore=True,
                    include_diagnostics=True,
                )
        # Fast-fail skipped expensive InsightFace embedding call completely!
        assert mock_insight.get.call_count == 0
        diag = ei.value.metadata["diagnostics"]
        assert diag["face_detected"] is True
        assert diag["face_count"] == 1
        assert diag["yaw"] == 35.0
        assert diag["accepted"] is False
        assert "Look straight" in diag["rejection_reason"]
    finally:
        face_engine._insight_app = orig_insight


def test_five_pose_enrollment_accepts_front_through_down_with_diagnostics():
    sess = enrollment_store.create()
    vec = np.random.default_rng(123).standard_normal(512).astype(np.float32)
    vec /= np.linalg.norm(vec)
    img = np.full((160, 160, 3), 150, dtype=np.uint8)

    pose_angles = {
        "front": {"pitch": -2.5, "yaw": 0.5, "roll": 0.0},
        "left": {"pitch": 1.0, "yaw": 26.0, "roll": -1.0},
        "right": {"pitch": 1.0, "yaw": -26.0, "roll": 1.0},
        "up": {"pitch": -18.0, "yaw": 0.0, "roll": 0.0},
        "down": {"pitch": 14.0, "yaw": 0.0, "roll": 0.0},
    }

    with session_scope() as db:
        for i, pose in enumerate(POSE_SEQUENCE):
            ang = pose_angles[pose]
            assert FaceEngine._validate_pose_label(pose, ang) is None
            fake_out = {
                "embedding": vec, "dim": 512, "blur_score": 120.0, "brightness": 135.0,
                "liveness_score": 0.92, "model_name": "insightface_buffalo_sc",
                "face_box": [0.2, 0.2, 0.8, 0.8], "bbox_xyxy": (20, 20, 140, 140),
                "image_bgr": img.copy(), "head_pose": ang,
                "diagnostics": {
                    "face_detected": True, "face_count": 1, "yaw": ang["yaw"],
                    "pitch": ang["pitch"], "roll": ang["roll"], "accepted": True, "latency_ms": 85.0,
                },
            }
            with patch.object(face_engine, "extract_embedding", return_value=fake_out):
                res = scan_enrollment_pose(
                    db,
                    enrollment_token=sess.token,
                    pose_label=pose,
                    image_base64=f"unique_pose_frame_{pose}_{i}",
                )
            assert res["accepted"] is True
            assert res["diagnostics"]["yaw"] == ang["yaw"]
            assert res["diagnostics"]["pitch"] == ang["pitch"]
        assert res["all_completed"] is True
        poses_copy, agg, _ = enrollment_store.consume_with_photo(sess.token)
        assert len(poses_copy) == 5 and agg.shape == (512,)
