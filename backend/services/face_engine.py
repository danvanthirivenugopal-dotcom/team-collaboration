"""
Real Computer Vision Face Engine:
- Startup model warm-up (loads once at FastAPI startup, never per-frame)
- In-memory frame decoding & preprocessing (no permanent raw photos stored)
- Face Detection & Visibility: YOLOv8-Face -> InsightFace -> OpenCV Haar fallback
- Landmarks & Head Pose: MediaPipe FaceLandmarker / FaceMesh
- Quality & Passive Liveness: Laplacian blur, brightness bounds, chroma/frequency anti-spoof
- 512-D Embeddings: InsightFace / ArcFace normalized vectors + cosine similarity
- Thread-safe TTL cache for active company biometric templates
"""
import base64
from datetime import datetime, timezone
import logging
import math
from pathlib import Path
import threading
import time
from typing import Optional
import cv2
import numpy as np

from backend.config import settings
from backend.database.models import FaceEmbedding, User
from backend.security.crypto import decrypt_embedding
from backend.services.pad_engine import pad_engine

logger = logging.getLogger(__name__)


class FaceEngineUnavailableError(RuntimeError):
    """Raised when the real 512-D embedding engine is not installed/configured."""


class FaceQualityError(ValueError):
    """Raised when an input frame fails face count, visibility, blur, lighting, pose, or liveness checks."""

    def __init__(self, message: str, decision: str = "POOR_QUALITY", category: str = "LOW_QUALITY", metadata: Optional[dict] = None):
        super().__init__(message)
        self.decision = decision
        self.category = category
        self.metadata = metadata or {}


class FaceEngine:
    def __init__(self) -> None:
        self._insight_app = None
        self._insight_error: Optional[str] = None
        self._yolo_model = None
        self._yolo_error: Optional[str] = None
        self._mp_mesh = None
        self._mp_landmarker = None
        self._mp_error: Optional[str] = None
        self._haar = None
        self._initialized = False
        self._init_lock = threading.Lock()
        self._infer_lock = threading.Lock()
        self._cache_lock = threading.Lock()
        self._company_cache: dict[int, tuple[float, list[tuple[int, str, str, np.ndarray]]]] = {}
        self._flagged_cache: dict[int, tuple[float, set[int]]] = {}
        self._cache_ttl_seconds = 60.0

    def warmup(self) -> dict:
        """Eagerly load CV models once on service startup."""
        self._ensure_init()
        return self.get_status()

    def _ensure_init(self) -> None:
        if self._initialized:
            return
        with self._init_lock:
            if self._initialized:
                return

            # YOLOv8-Face detector
            try:
                yolo_path = Path(settings.YOLO_FACE_MODEL_PATH)
                if yolo_path.exists():
                    from ultralytics import YOLO
                    self._yolo_model = YOLO(str(yolo_path))
                else:
                    self._yolo_error = f"Model weights not found at {yolo_path}"
            except ImportError:
                self._yolo_error = "ultralytics package not installed"
            except Exception as exc:
                self._yolo_error = f"{type(exc).__name__}: {exc}"

            # MediaPipe FaceLandmarker (Tasks API or legacy FaceMesh)
            try:
                import mediapipe as mp
                mp_task_path = Path(settings.MEDIAPIPE_MODEL_PATH)
                if hasattr(mp, "tasks") and mp_task_path.exists():
                    from mediapipe.tasks.python import BaseOptions
                    from mediapipe.tasks.python.vision import FaceLandmarker, FaceLandmarkerOptions, RunningMode
                    opts = FaceLandmarkerOptions(
                        base_options=BaseOptions(model_asset_path=str(mp_task_path)),
                        running_mode=RunningMode.IMAGE,
                        num_faces=2,
                    )
                    self._mp_landmarker = FaceLandmarker.create_from_options(opts)
                    self._mp_error = None
                elif hasattr(mp, "solutions") and hasattr(mp.solutions, "face_mesh"):
                    self._mp_mesh = mp.solutions.face_mesh.FaceMesh(
                        static_image_mode=True,
                        max_num_faces=2,
                        refine_landmarks=True,
                        min_detection_confidence=0.5,
                    )
                    self._mp_error = None
                else:
                    self._mp_error = f"Model file not found at {mp_task_path}"
            except ImportError:
                self._mp_error = "mediapipe package not installed"
            except Exception as exc:
                self._mp_error = f"{type(exc).__name__}: {exc}"

            # InsightFace / ArcFace 512-D embedding engine
            try:
                from insightface.app import FaceAnalysis
                root_dir = Path(settings.INSIGHTFACE_ROOT)
                root_dir.mkdir(parents=True, exist_ok=True)
                app = FaceAnalysis(
                    name=settings.INSIGHTFACE_MODEL_NAME,
                    root=str(root_dir),
                    providers=["CPUExecutionProvider"],
                )
                app.prepare(ctx_id=-1, det_size=(640, 640))
                self._insight_app = app
                self._insight_error = None
            except ImportError:
                self._insight_error = (
                    "insightface / onnxruntime not installed. Install with: "
                    "pip install insightface onnxruntime"
                )
            except Exception as exc:
                self._insight_error = f"{type(exc).__name__}: {exc}"

            # Silent-Face-Anti-Spoofing ONNX PAD ensemble
            pad_engine.warmup()
            # Run one lightweight synthetic warmup pass so the first real scan avoids cold JIT latency spikes
            try:
                dummy = np.zeros((320, 320, 3), dtype=np.uint8)
                if self._yolo_model is not None:
                    with self._infer_lock:
                        self._yolo_model.predict(dummy, conf=0.5, imgsz=320, max_det=1, verbose=False)
                if self._insight_app is not None:
                    with self._infer_lock:
                        self._insight_app.get(dummy)
            except Exception:
                pass
            self._initialized = True

    def get_status(self) -> dict:
        self._ensure_init()
        mp_ready = (self._mp_landmarker is not None) or (self._mp_mesh is not None)
        pad_info = pad_engine.get_status()
        return {
            "opencv": {"available": True, "version": cv2.__version__},
            "yolov8_face": {"available": self._yolo_model is not None, "detail": "ready" if self._yolo_model else self._yolo_error},
            "mediapipe": {"available": mp_ready, "detail": "ready" if mp_ready else self._mp_error},
            "insightface_arcface": {
                "available": self._insight_app is not None,
                "model": settings.INSIGHTFACE_MODEL_NAME,
                "embedding_dim": 512,
                "detail": "ready" if self._insight_app else self._insight_error,
            },
            "anti_spoofing_pad": pad_info,
            "recognition_ready": self._insight_app is not None,
        }

    def invalidate_company_cache(self, company_id: Optional[int] = None) -> None:
        with self._cache_lock:
            if company_id is None:
                self._company_cache.clear()
                self._flagged_cache.clear()
            else:
                self._company_cache.pop(company_id, None)
                self._flagged_cache.pop(company_id, None)

    def get_company_flagged_user_ids(self, db, company_id: int) -> set[int]:
        """Return TTL-cached set of user IDs flagged for secondary identity verification."""
        now = time.monotonic()
        with self._cache_lock:
            cached = self._flagged_cache.get(company_id)
            if cached and (now - cached[0]) < self._cache_ttl_seconds:
                return cached[1]
        rows = (
            db.query(User.id)
            .filter(
                User.company_id == company_id,
                User.is_active == True,
                User.approval_status == "Approved",
                User.require_secondary_verification == True,
            )
            .all()
        )
        flagged = {int(r[0]) for r in rows}
        with self._cache_lock:
            self._flagged_cache[company_id] = (now, flagged)
        return flagged

    def get_company_candidates(self, db, company_id: int) -> list[tuple[int, str, str, np.ndarray]]:
        """Return cached (user_id, full_name, employee_code, normalized_512d_vec) for active approved enrolled employees."""
        now = time.monotonic()
        with self._cache_lock:
            cached = self._company_cache.get(company_id)
            if cached and (now - cached[0]) < self._cache_ttl_seconds:
                return cached[1]

        rows = (
            db.query(FaceEmbedding, User)
            .join(User, User.id == FaceEmbedding.user_id)
            .filter(
                User.company_id == company_id,
                User.is_active == True,
                User.approval_status == "Approved",
                User.face_enrolled == True,
                FaceEmbedding.pose_label == "aggregate",
                FaceEmbedding.status == "Active",
            )
            .all()
        )
        entries: list[tuple[int, str, str, np.ndarray]] = []
        for emb_row, user in rows:
            try:
                vec = decrypt_embedding(emb_row.embedding_encrypted, emb_row.embedding_dim)
                entries.append((user.id, user.full_name, user.employee_code or f"EMP-{user.id}", vec))
            except Exception:
                continue

        with self._cache_lock:
            self._company_cache[company_id] = (now, entries)
        return entries

    @staticmethod
    def decode_base64_image(image_base64: str) -> np.ndarray:
        """Decode base64 data URL or raw base64 into bounded BGR numpy image in memory."""
        data = image_base64.strip()
        if "," in data and data.startswith("data:image"):
            data = data.split(",", 1)[1]
        try:
            raw_bytes = base64.b64decode(data, validate=False)
        except Exception as exc:
            raise FaceQualityError("Invalid image payload.") from exc
        if len(raw_bytes) < 512:
            raise FaceQualityError("Camera frame is empty or too small.")
        if len(raw_bytes) > 8 * 1024 * 1024:
            raise FaceQualityError("Frame exceeds 8 MB limit.")
        arr = np.frombuffer(raw_bytes, dtype=np.uint8)
        img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
        if img is None or img.size == 0:
            raise FaceQualityError("Unable to decode camera frame.")

        # Resize oversized mobile/4K frames while preserving aspect ratio for predictable CPU/RAM usage
        h, w = img.shape[:2]
        max_side = max(h, w)
        if max_side > 960:
            scale = 960.0 / max_side
            img = cv2.resize(img, (int(w * scale), int(h * scale)), interpolation=cv2.INTER_AREA)
        return img

    @staticmethod
    def _normalize_box(bbox: tuple[int, int, int, int], img_shape: tuple[int, ...]) -> list[float]:
        h, w = img_shape[:2]
        x1, y1, x2, y2 = bbox
        return [
            round(max(0.0, min(1.0, x1 / max(1, w))), 4),
            round(max(0.0, min(1.0, y1 / max(1, h))), 4),
            round(max(0.0, min(1.0, x2 / max(1, w))), 4),
            round(max(0.0, min(1.0, y2 / max(1, h))), 4),
        ]

    @staticmethod
    def measure_quality(img_bgr: np.ndarray, face_bbox: Optional[tuple[int, int, int, int]] = None) -> dict:
        if face_bbox:
            x1, y1, x2, y2 = face_bbox
            h, w = img_bgr.shape[:2]
            x1, y1 = max(0, x1), max(0, y1)
            x2, y2 = min(w, x2), min(h, y2)
            crop = img_bgr[y1:y2, x1:x2] if (x2 > x1 and y2 > y1) else img_bgr
        else:
            crop = img_bgr
        roi = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
        blur_score = float(cv2.Laplacian(roi, cv2.CV_64F).var())
        brightness = float(np.mean(roi))
        return {"blur_score": round(blur_score, 2), "brightness": round(brightness, 2)}

    @staticmethod
    def compute_passive_liveness(img_bgr: np.ndarray, face_bbox: tuple[int, int, int, int]) -> float:
        """Passive anti-spoof heuristic combining sharpness, YCrCb chrominance variance, and HSV saturation spread."""
        h, w = img_bgr.shape[:2]
        x1, y1, x2, y2 = [max(0, v) for v in face_bbox]
        x2, y2 = min(w, x2), min(h, y2)
        if x2 - x1 < 40 or y2 - y1 < 40:
            return 0.0
        crop = img_bgr[y1:y2, x1:x2]
        gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
        lap_var = float(cv2.Laplacian(gray, cv2.CV_64F).var())
        sharp_norm = min(1.0, lap_var / 220.0)

        ycrcb = cv2.cvtColor(crop, cv2.COLOR_BGR2YCrCb)
        cr_std = float(np.std(ycrcb[:, :, 1]))
        cb_std = float(np.std(ycrcb[:, :, 2]))
        chroma_norm = min(1.0, (cr_std + cb_std) / 28.0)

        hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
        sat_std = float(np.std(hsv[:, :, 1]))
        sat_norm = min(1.0, sat_std / 55.0)

        mean_y = float(np.mean(ycrcb[:, :, 0]))
        exp_penalty = 1.0 if 45.0 <= mean_y <= 225.0 else 0.5

        score = (0.45 * sharp_norm + 0.35 * chroma_norm + 0.20 * sat_norm) * exp_penalty
        return round(float(max(0.0, min(1.0, score))), 3)

    def _detect_faces_yolo_or_haar(
        self, img_bgr: np.ndarray, conf: float = 0.45, max_det: int = 15, imgsz: int = 320
    ) -> Optional[list[tuple[int, int, int, int]]]:
        """Fast primary face check via YOLOv8-Face when available."""
        if self._yolo_model is not None:
            with self._infer_lock:
                results = self._yolo_model.predict(img_bgr, conf=conf, iou=0.45, max_det=max_det, imgsz=imgsz, verbose=False)
            boxes = []
            for r in results:
                for b in r.boxes:
                    x1, y1, x2, y2 = [int(v) for v in b.xyxy[0].tolist()]
                    boxes.append((x1, y1, x2, y2))
            return boxes
        return None

    @staticmethod
    def _bbox_iou(a: tuple[int, int, int, int], b: tuple[int, int, int, int]) -> float:
        ax1, ay1, ax2, ay2 = a
        bx1, by1, bx2, by2 = b
        ix1, iy1 = max(ax1, bx1), max(ay1, by1)
        ix2, iy2 = min(ax2, bx2), min(ay2, by2)
        iw, ih = max(0, ix2 - ix1), max(0, iy2 - iy1)
        inter = iw * ih
        if inter <= 0:
            return 0.0
        area_a = max(1, (ax2 - ax1) * (ay2 - ay1))
        area_b = max(1, (bx2 - bx1) * (by2 - by1))
        return float(inter / (area_a + area_b - inter))

    def estimate_head_pose(
        self, img_bgr: np.ndarray, allow_multiple: bool = False, select_largest: bool = False
    ) -> Optional[dict]:
        """Estimate wrap-free yaw/pitch/roll (degrees) using MediaPipe FaceLandmarker / FaceMesh."""
        self._ensure_init()
        lms = None
        if self._mp_landmarker is not None:
            import mediapipe as mp
            rgb = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2RGB)
            mp_img = mp.Image(image_format=mp.ImageFormat.SRGB, data=rgb)
            with self._infer_lock:
                res = self._mp_landmarker.detect(mp_img)
            if not allow_multiple and len(res.face_landmarks) > 1:
                raise FaceQualityError("Multiple faces detected. Only one person may appear in the frame.")
            if res.face_landmarks:
                if select_largest and len(res.face_landmarks) > 1:
                    lms = max(
                        res.face_landmarks,
                        key=lambda fl: (max(p.x for p in fl) - min(p.x for p in fl)) * (max(p.y for p in fl) - min(p.y for p in fl)),
                    )
                else:
                    lms = res.face_landmarks[0]
        elif self._mp_mesh is not None:
            rgb = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2RGB)
            with self._infer_lock:
                res = self._mp_mesh.process(rgb)
            if not allow_multiple and res.multi_face_landmarks and len(res.multi_face_landmarks) > 1:
                raise FaceQualityError("Multiple faces detected. Only one person may appear in the frame.")
            if res.multi_face_landmarks:
                if select_largest and len(res.multi_face_landmarks) > 1:
                    lms = max(
                        res.multi_face_landmarks,
                        key=lambda fl: (max(p.x for p in fl.landmark) - min(p.x for p in fl.landmark)) * (max(p.y for p in fl.landmark) - min(p.y for p in fl.landmark)),
                    ).landmark
                else:
                    lms = res.multi_face_landmarks[0].landmark
        if not lms:
            return None

        return self._solve_head_pose_from_landmarks(lms, img_bgr.shape[1], img_bgr.shape[0])

    @staticmethod
    def _solve_head_pose_from_landmarks(lms, w: int, h: int) -> Optional[dict]:
        """
        Compute canonical yaw/pitch/roll from 6 MediaPipe landmarks in OpenCV camera coords
        (+X right, +Y down, +Z forward into scene) without RQDecomp3x3 +/-180 branch flips.
        """
        image_points = np.array([
            (lms[1].x * w, lms[1].y * h),     # nose tip
            (lms[152].x * w, lms[152].y * h), # chin
            (lms[33].x * w, lms[33].y * h),   # left eye corner
            (lms[263].x * w, lms[263].y * h), # right eye corner
            (lms[61].x * w, lms[61].y * h),   # left mouth corner
            (lms[291].x * w, lms[291].y * h), # right mouth corner
        ], dtype=np.float64)
        model_points = np.array([
            (0.0, 0.0, 0.0),          # nose tip
            (0.0, 330.0, 65.0),       # chin (+Y down, +Z back)
            (-225.0, -170.0, 135.0),  # left eye (-X, -Y up, +Z back)
            (225.0, -170.0, 135.0),   # right eye (+X, -Y up, +Z back)
            (-150.0, 150.0, 125.0),   # left mouth (-X, +Y down, +Z back)
            (150.0, 150.0, 125.0),    # right mouth (+X, +Y down, +Z back)
        ], dtype=np.float64)
        cam_matrix = np.array([[w, 0, w / 2], [0, w, h / 2], [0, 0, 1]], dtype=np.float64)
        rvec_init = np.zeros((3, 1), dtype=np.float64)
        tvec_init = np.array([[0.0], [0.0], [1000.0]], dtype=np.float64)
        ok, rvec, _ = cv2.solvePnP(
            model_points,
            image_points,
            cam_matrix,
            np.zeros((4, 1)),
            rvec=rvec_init,
            tvec=tvec_init,
            useExtrinsicGuess=True,
            flags=cv2.SOLVEPNP_ITERATIVE,
        )
        if not ok:
            return None
        rmat, _ = cv2.Rodrigues(rvec)
        sy = math.sqrt(rmat[0, 0] * rmat[0, 0] + rmat[1, 0] * rmat[1, 0])
        pitch = math.degrees(math.atan2(rmat[2, 1], rmat[2, 2]))
        yaw = math.degrees(math.atan2(-rmat[2, 0], sy))
        roll = math.degrees(math.atan2(rmat[1, 0], rmat[0, 0]))

        # 3D-parallax landmark geometry ratios for planar-vs-3D active liveness verification
        le = np.array([lms[33].x * w, lms[33].y * h])
        re = np.array([lms[263].x * w, lms[263].y * h])
        nose = np.array([lms[1].x * w, lms[1].y * h])
        eye_mid = (le + re) * 0.5
        interocular = max(1.0, float(np.linalg.norm(re - le)))
        nose_x_ratio = float((nose[0] - eye_mid[0]) / interocular)
        nose_y_ratio = float((nose[1] - eye_mid[1]) / interocular)

        return {
            "pitch": round(float(pitch), 1),
            "yaw": round(float(yaw), 1),
            "roll": round(float(roll), 1),
            "interocular_px": round(interocular, 2),
            "nose_x_ratio": round(nose_x_ratio, 4),
            "nose_y_ratio": round(nose_y_ratio, 4),
        }

    @staticmethod
    def _validate_pose_label(pose_label: str, angles: Optional[dict]) -> Optional[str]:
        """Verify live head pose aligns with the requested enrollment step."""
        if not angles:
            return None
        yaw = float(angles["yaw"])
        pitch = float(angles["pitch"])
        roll = float(angles.get("roll", 0.0))
        if pose_label == "front":
            if abs(yaw) > 22.0 or abs(pitch) > 22.0 or abs(roll) > 22.0:
                return f"Look straight at the camera (yaw={yaw:.1f}°, pitch={pitch:.1f}°, roll={roll:.1f}°)."
            return None
        if pose_label == "left" and abs(yaw) < 10.0:
            return f"Turn your head slightly to the left (current yaw={yaw:.1f}°)."
        if pose_label == "right" and abs(yaw) < 10.0:
            return f"Turn your head slightly to the right (current yaw={yaw:.1f}°)."
        if pose_label == "up" and abs(pitch) < 8.0:
            return f"Look slightly upward (current pitch={pitch:.1f}°)."
        if pose_label == "down" and abs(pitch) < 8.0:
            return f"Look slightly downward (current pitch={pitch:.1f}°)."
        return None

    @staticmethod
    def _select_primary_box(
        boxes: list[tuple[int, int, int, int]], iw: int, ih: int, allow_background_ignore: bool
    ) -> tuple[Optional[tuple[int, int, int, int]], Optional[str]]:
        """
        Return (primary_box, error_code).
        When allow_background_ignore=True (registration only), safely ignores tiny distant background
        faces (< 4% frame area and <= 45% of foreground subject area). Two similarly sized people are rejected.
        """
        if not boxes:
            return None, "NO_FACE"
        if len(boxes) == 1:
            return boxes[0], None
        if not allow_background_ignore:
            return None, "MULTIPLE_FACES"
        ranked = sorted(boxes, key=lambda b: max(0, b[2] - b[0]) * max(0, b[3] - b[1]), reverse=True)
        a0 = max(1, (ranked[0][2] - ranked[0][0]) * (ranked[0][3] - ranked[0][1]))
        a1 = max(1, (ranked[1][2] - ranked[1][0]) * (ranked[1][3] - ranked[1][1]))
        frame_area = max(1, iw * ih)
        if a0 >= 2.2 * a1 and a1 < 0.04 * frame_area:
            return ranked[0], None
        return None, "MULTIPLE_FACES"

    def extract_embedding(
        self,
        image_base64: str,
        require_liveness: bool = True,
        expected_pose: Optional[str] = None,
        return_image: bool = False,
        allow_background_ignore: bool = False,
        include_diagnostics: bool = False,
    ) -> dict:
        """
        Validate live frame and extract 512-D normalized ArcFace embedding in memory.
        Fast-fail order: YOLO count/primary -> size & centering -> ROI quality -> MediaPipe pose -> PAD liveness -> ArcFace embedding.
        """
        t0 = time.perf_counter()
        self._ensure_init()
        if self._insight_app is None:
            raise FaceEngineUnavailableError(
                f"Real face recognition model (InsightFace/ArcFace) is not available: {self._insight_error}"
            )

        diag: dict = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "face_detected": False,
            "face_count": 0,
            "bbox_xyxy": None,
            "face_box": None,
            "centering_ok": False,
            "yaw": None,
            "pitch": None,
            "roll": None,
            "landmark_status": "not_checked",
            "blur_score": None,
            "brightness": None,
            "quality_ok": False,
            "liveness_score": None,
            "liveness_status": "not_checked",
            "current_pose": expected_pose,
            "accepted": False,
            "rejection_reason": None,
        }

        def _fail(msg: str, decision: str = "POOR_QUALITY", category: str = "LOW_QUALITY", extra: Optional[dict] = None):
            diag["rejection_reason"] = msg
            diag["latency_ms"] = round((time.perf_counter() - t0) * 1000.0, 2)
            meta = dict(extra or {})
            if include_diagnostics:
                meta["diagnostics"] = dict(diag)
                meta["face_box"] = diag["face_box"]
            raise FaceQualityError(msg, decision=decision, category=category, metadata=meta)

        img = self.decode_base64_image(image_base64)
        ih, iw = img.shape[:2]

        # 1. Fast YOLOv8-Face pre-check (with safe foreground-subject selection during registration)
        primary_yolo_box = None
        yolo_boxes = self._detect_faces_yolo_or_haar(img)
        if yolo_boxes is not None:
            diag["face_count"] = len(yolo_boxes)
            primary_yolo_box, err = self._select_primary_box(yolo_boxes, iw, ih, allow_background_ignore)
            if err == "NO_FACE":
                _fail("No face detected. Position your face inside the scanning frame.")
            if err == "MULTIPLE_FACES":
                _fail("Multiple faces detected. Ensure only one person is in front of the camera.", decision="MULTIPLE_FACES", category="MULTIPLE_FACES")
            diag["face_detected"] = True
            diag["bbox_xyxy"] = list(primary_yolo_box)
            diag["face_box"] = self._normalize_box(primary_yolo_box, img.shape)

            # Fast pre-checks on YOLO box BEFORE expensive InsightFace ArcFace embedding!
            px1, py1, px2, py2 = primary_yolo_box
            pbw, pbh = px2 - px1, py2 - py1
            if pbw < 64 or pbh < 64 or (pbw * pbh) < (0.015 * iw * ih):
                _fail("Face is too far or partially hidden. Move closer to the camera.")
            cx_n = ((px1 + px2) * 0.5) / max(1, iw)
            cy_n = ((py1 + py2) * 0.5) / max(1, ih)
            diag["centering_ok"] = (0.18 <= cx_n <= 0.82) and (0.15 <= cy_n <= 0.85)
            if expected_pose == "front" and not diag["centering_ok"]:
                _fail("Center your face inside the oval guide.")

            q_pre = self.measure_quality(img, primary_yolo_box)
            diag["blur_score"] = q_pre["blur_score"]
            diag["brightness"] = q_pre["brightness"]
            if q_pre["blur_score"] < settings.MIN_BLUR_LAPLACIAN:
                _fail(f"Frame is blurry (sharpness {q_pre['blur_score']:.1f}). Hold steady for a moment.")
            if q_pre["brightness"] < settings.MIN_BRIGHTNESS:
                _fail("Lighting is too dark. Increase front lighting.")
            if q_pre["brightness"] > settings.MAX_BRIGHTNESS:
                _fail("Lighting is too bright / overexposed. Avoid direct glare.")
            diag["quality_ok"] = True

            if allow_background_ignore and len(yolo_boxes) > 1:
                pad_x, pad_y = int(pbw * 0.35), int(pbh * 0.35)
                pose_img = img[max(0, py1 - pad_y):min(ih, py2 + pad_y), max(0, px1 - pad_x):min(iw, px2 + pad_x)]
                angles = self.estimate_head_pose(pose_img if pose_img.size else img, allow_multiple=True, select_largest=True)
            else:
                angles = self.estimate_head_pose(img, allow_multiple=allow_background_ignore, select_largest=allow_background_ignore)

            if angles:
                diag["landmark_status"] = "ok"
                diag["yaw"] = angles["yaw"]
                diag["pitch"] = angles["pitch"]
                diag["roll"] = angles["roll"]
            else:
                diag["landmark_status"] = "not_detected"
            if expected_pose:
                pose_msg = self._validate_pose_label(expected_pose, angles)
                if pose_msg:
                    _fail(pose_msg, decision="POOR_QUALITY", category="POSE_MISMATCH")

            pad_res = pad_engine.predict(img, primary_yolo_box)
            liveness = float(pad_res["adjusted_live_prob"])
            diag["liveness_score"] = round(liveness, 4)
            diag["liveness_status"] = pad_res["verdict"]
            if require_liveness:
                if pad_res["verdict"] == "POSSIBLE_PRESENTATION_ATTACK":
                    _fail(
                        "Possible presentation attack detected (printed photograph or screen replay). Present a live face.",
                        decision="POSSIBLE_PRESENTATION_ATTACK",
                        category=pad_res.get("attack_category") or "PRESENTATION_ATTACK",
                        extra=pad_res,
                    )
                if pad_res["verdict"] == "UNCERTAIN" and liveness < settings.LIVENESS_MIN_SCORE:
                    _fail(
                        "Liveness verification uncertain. Adjust lighting and present a steady live face.",
                        decision="VERIFICATION_UNCERTAIN",
                        category="VERIFICATION_UNCERTAIN",
                        extra=pad_res,
                    )

        # 2. InsightFace ArcFace alignment & 512-D embedding extraction (only after fast gates pass!)
        with self._infer_lock:
            faces = self._insight_app.get(img)
        if len(faces) == 0:
            _fail("No face detected. Move closer and look toward the camera.")
        if len(faces) > 1:
            f_boxes = [tuple(int(v) for v in f.bbox.tolist()) for f in faces]
            chosen_box, err = self._select_primary_box(f_boxes, iw, ih, allow_background_ignore)
            if err == "MULTIPLE_FACES":
                _fail("Multiple faces detected. Only one person may scan at a time.", decision="MULTIPLE_FACES", category="MULTIPLE_FACES")
            face = next(f for f, b in zip(faces, f_boxes) if b == chosen_box)
        else:
            face = faces[0]

        bbox = tuple(int(v) for v in face.bbox.tolist())
        bw, bh = bbox[2] - bbox[0], bbox[3] - bbox[1]
        diag["face_detected"] = True
        diag["bbox_xyxy"] = list(bbox)
        diag["face_box"] = self._normalize_box(bbox, img.shape)
        if primary_yolo_box is None:
            diag["face_count"] = len(faces)
            if bw < 64 or bh < 64 or (bw * bh) < (0.015 * iw * ih):
                _fail("Face is too far or partially hidden. Move closer to the camera.")
            cx_n = ((bbox[0] + bbox[2]) * 0.5) / max(1, iw)
            cy_n = ((bbox[1] + bbox[3]) * 0.5) / max(1, ih)
            diag["centering_ok"] = (0.18 <= cx_n <= 0.82) and (0.15 <= cy_n <= 0.85)
            q = self.measure_quality(img, bbox)
            diag["blur_score"] = q["blur_score"]
            diag["brightness"] = q["brightness"]
            if q["blur_score"] < settings.MIN_BLUR_LAPLACIAN:
                _fail(f"Frame is blurry (sharpness {q['blur_score']:.1f}). Hold steady for a moment.")
            if q["brightness"] < settings.MIN_BRIGHTNESS:
                _fail("Lighting is too dark. Increase front lighting.")
            if q["brightness"] > settings.MAX_BRIGHTNESS:
                _fail("Lighting is too bright / overexposed. Avoid direct glare.")
            diag["quality_ok"] = True
            angles = self.estimate_head_pose(img, allow_multiple=allow_background_ignore, select_largest=allow_background_ignore)
            if angles:
                diag["landmark_status"] = "ok"
                diag["yaw"] = angles["yaw"]
                diag["pitch"] = angles["pitch"]
                diag["roll"] = angles["roll"]
            else:
                diag["landmark_status"] = "not_detected"
            if expected_pose:
                pose_msg = self._validate_pose_label(expected_pose, angles)
                if pose_msg:
                    _fail(pose_msg, decision="POOR_QUALITY", category="POSE_MISMATCH")
            pad_res = pad_engine.predict(img, bbox)
            liveness = float(pad_res["adjusted_live_prob"])
            diag["liveness_score"] = round(liveness, 4)
            diag["liveness_status"] = pad_res["verdict"]
            if require_liveness:
                if pad_res["verdict"] == "POSSIBLE_PRESENTATION_ATTACK":
                    _fail(
                        "Possible presentation attack detected (printed photograph or screen replay). Present a live face.",
                        decision="POSSIBLE_PRESENTATION_ATTACK",
                        category=pad_res.get("attack_category") or "PRESENTATION_ATTACK",
                        extra=pad_res,
                    )
                if pad_res["verdict"] == "UNCERTAIN" and liveness < settings.LIVENESS_MIN_SCORE:
                    _fail(
                        "Liveness verification uncertain. Adjust lighting and present a steady live face.",
                        decision="VERIFICATION_UNCERTAIN",
                        category="VERIFICATION_UNCERTAIN",
                        extra=pad_res,
                    )
        else:
            q = {"blur_score": diag["blur_score"], "brightness": diag["brightness"]}

        emb = np.asarray(
            face.normed_embedding
            if hasattr(face, "normed_embedding") and face.normed_embedding is not None
            else face.embedding,
            dtype=np.float32,
        )
        norm = np.linalg.norm(emb)
        if norm == 0:
            _fail("Could not generate a valid 512-D facial embedding.")
        emb = emb / norm
        diag["accepted"] = True
        diag["latency_ms"] = round((time.perf_counter() - t0) * 1000.0, 2)

        res = {
            "embedding": emb,
            "dim": int(emb.size),
            "bbox_xyxy": bbox,
            "face_box": self._normalize_box(bbox, img.shape),
            "blur_score": q["blur_score"],
            "brightness": q["brightness"],
            "liveness_score": liveness,
            "pad": pad_res,
            "head_pose": angles,
            "model_name": f"insightface_{settings.INSIGHTFACE_MODEL_NAME}",
        }
        if include_diagnostics:
            res["diagnostics"] = diag
        if return_image:
            res["image_bgr"] = img
        return res

    def detect_multi_face_boxes(
        self, img_bgr: np.ndarray, max_faces: int = 12, run_insight: bool = True
    ) -> tuple[list[tuple[int, int, int, int]], list, str]:
        """
        Detect all visible faces in a frame using YOLOv8-Face (primary) + InsightFace fallback/supplement.
        When YOLOv8-Face detects 0 faces, falls back to InsightFace det_500m (~140ms) so close/tilted faces
        are never missed.
        """
        self._ensure_init()
        ih, iw = img_bgr.shape[:2]
        yolo_boxes = self._detect_faces_yolo_or_haar(img_bgr, conf=0.28, max_det=max_faces)

        raw_boxes: list[tuple[int, int, int, int]] = []
        insight_faces: list = []
        detector = "insightface"
        if yolo_boxes is not None:
            if yolo_boxes:
                detector = "yolov8_face"
                raw_boxes.extend(yolo_boxes)
                if run_insight and self._insight_app is not None:
                    with self._infer_lock:
                        insight_faces = self._insight_app.get(img_bgr)
                    for inf in insight_faces:
                        ib = tuple(int(v) for v in inf.bbox.tolist())
                        if not any(self._bbox_iou(ib, yb) >= 0.30 for yb in raw_boxes):
                            raw_boxes.append(ib)
            else:
                # Fallback to InsightFace SCRFD detector if YOLO missed close/tilted face
                if self._insight_app is not None:
                    with self._infer_lock:
                        insight_faces = self._insight_app.get(img_bgr)
                else:
                    insight_faces = []
                if insight_faces:
                    detector = "insightface_fallback"
                    raw_boxes.extend(tuple(int(v) for v in inf.bbox.tolist()) for inf in insight_faces)
                else:
                    detector = "yolov8_face"
        else:
            if self._insight_app is not None:
                with self._infer_lock:
                    insight_faces = self._insight_app.get(img_bgr)
            else:
                insight_faces = []
            raw_boxes.extend(tuple(int(v) for v in inf.bbox.tolist()) for inf in insight_faces)

        # Clamp and deduplicate only near-identical boxes (IoU >= 0.68), preserving adjacent/overlapping people
        clean_boxes: list[tuple[int, int, int, int]] = []
        for x1, y1, x2, y2 in raw_boxes:
            cx1, cy1 = max(0, x1), max(0, y1)
            cx2, cy2 = min(iw, x2), min(ih, y2)
            if (cx2 - cx1) < 28 or (cy2 - cy1) < 28:
                continue
            cand = (cx1, cy1, cx2, cy2)
            if not any(self._bbox_iou(cand, prev) >= 0.68 for prev in clean_boxes):
                clean_boxes.append(cand)
        clean_boxes.sort(key=lambda b: (b[0], b[1]))
        return clean_boxes[:max_faces], insight_faces, detector

    def extract_face_features_for_box(
        self,
        img_bgr: np.ndarray,
        bbox: tuple[int, int, int, int],
        insight_faces: Optional[list] = None,
        compute_embedding: bool = True,
    ) -> dict:
        """Extract individual crop quality, PAD score, head pose, 48x48 gray diff thumbnail, and optional 512-D embedding."""
        ih, iw = img_bgr.shape[:2]
        x1, y1, x2, y2 = bbox
        bw, bh = x2 - x1, y2 - y1

        q = self.measure_quality(img_bgr, bbox)
        pad_res = pad_engine.predict(img_bgr, bbox)

        # Individual padded crop for isolated MediaPipe head pose & fallback ArcFace extraction
        pad_x, pad_y = int(bw * 0.35), int(bh * 0.35)
        rx1, ry1 = max(0, x1 - pad_x), max(0, y1 - pad_y)
        rx2, ry2 = min(iw, x2 + pad_x), min(ih, y2 + pad_y)
        crop_bgr = img_bgr[ry1:ry2, rx1:rx2]
        if crop_bgr.size == 0:
            crop_bgr = img_bgr

        gray_crop = cv2.resize(cv2.cvtColor(img_bgr[y1:y2, x1:x2], cv2.COLOR_BGR2GRAY), (48, 48))
        angles = self.estimate_head_pose(crop_bgr, allow_multiple=True)

        emb = None
        if compute_embedding:
            matched_inf = None
            best_iou = 0.0
            cx, cy = (x1 + x2) * 0.5, (y1 + y2) * 0.5
            for inf in (insight_faces or []):
                ib = tuple(int(v) for v in inf.bbox.tolist())
                iou = self._bbox_iou(bbox, ib)
                center_in = ib[0] <= cx <= ib[2] and ib[1] <= cy <= ib[3]
                if (iou >= 0.30 or center_in) and iou >= best_iou:
                    best_iou = iou
                    matched_inf = inf

            if matched_inf is None and self._insight_app is not None:
                work_crop = crop_bgr
                ch, cw = work_crop.shape[:2]
                if min(ch, cw) < 160 and min(ch, cw) > 0:
                    sc = 160.0 / min(ch, cw)
                    work_crop = cv2.resize(work_crop, (int(cw * sc), int(ch * sc)), interpolation=cv2.INTER_LINEAR)
                with self._infer_lock:
                    sub_faces = self._insight_app.get(work_crop)
                if sub_faces:
                    # Pick face closest to center of the crop
                    wc_h, wc_w = work_crop.shape[:2]
                    matched_inf = min(
                        sub_faces,
                        key=lambda sf: abs(((sf.bbox[0] + sf.bbox[2]) * 0.5) - wc_w * 0.5)
                        + abs(((sf.bbox[1] + sf.bbox[3]) * 0.5) - wc_h * 0.5),
                    )

            if matched_inf is not None:
                raw_emb = np.asarray(
                    matched_inf.normed_embedding
                    if hasattr(matched_inf, "normed_embedding") and matched_inf.normed_embedding is not None
                    else matched_inf.embedding,
                    dtype=np.float32,
                )
                nrm = np.linalg.norm(raw_emb)
                if nrm > 0:
                    emb = raw_emb / nrm

        quality_ok = (
            bw >= 38
            and bh >= 38
            and q["blur_score"] >= max(28.0, settings.MIN_BLUR_LAPLACIAN * 0.72)
            and settings.MIN_BRIGHTNESS <= q["brightness"] <= settings.MAX_BRIGHTNESS
        )

        return {
            "bbox_xyxy": bbox,
            "face_box": self._normalize_box(bbox, img_bgr.shape),
            "blur_score": q["blur_score"],
            "brightness": q["brightness"],
            "quality_ok": quality_ok,
            "pad": pad_res,
            "liveness_score": float(pad_res["adjusted_live_prob"]),
            "head_pose": angles,
            "gray_48": gray_crop,
            "embedding": emb,
        }

    def extract_all_faces(
        self, image_base64: str, max_faces: int = 12, skip_embedding_indices: Optional[set[int]] = None
    ) -> dict:
        """Detect all faces in a frame and extract per-face quality, PAD, pose, and 512-D embeddings."""
        self._ensure_init()
        if self._insight_app is None:
            raise FaceEngineUnavailableError(
                f"Real face recognition model (InsightFace/ArcFace) is not available: {self._insight_error}"
            )
        img = self.decode_base64_image(image_base64)
        boxes, insight_faces, detector = self.detect_multi_face_boxes(img, max_faces=max_faces)
        skip = skip_embedding_indices or set()
        extracted = [
            self.extract_face_features_for_box(img, b, insight_faces=insight_faces, compute_embedding=(i not in skip))
            for i, b in enumerate(boxes)
        ]
        return {
            "image_shape": img.shape[:2],
            "detector": detector,
            "faces": extracted,
        }

    @staticmethod
    def cosine_similarity(vec_a: np.ndarray, vec_b: np.ndarray) -> float:
        a = np.asarray(vec_a, dtype=np.float32).ravel()
        b = np.asarray(vec_b, dtype=np.float32).ravel()
        na = np.linalg.norm(a)
        nb = np.linalg.norm(b)
        if na == 0 or nb == 0:
            return 0.0
        return float(np.dot(a, b) / (na * nb))


face_engine = FaceEngine()
