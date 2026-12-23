"""
Presentation Attack Detection (PAD) Engine:
- Primary Neural PAD: Silent-Face-Anti-Spoofing Multi-Scale ONNX Ensemble
  1. MiniFASNetV2 (scale=2.7, 80x80 BGR) -> 3-class [Print, Live, Replay]
  2. MiniFASNetV1SE (scale=4.0, 80x80 BGR) -> 3-class [Print, Live, Replay]
- Supplementary Passive Screen & Print Spoof Analyzers (OpenCV/NumPy):
  - 2D FFT Moire / Subpixel Screen-Grid Peak Detector
  - Rectangular Screen Bezel / Paper Frame Edge Detector
  - Specular Glass Glare & YCrCb/HSV Chrominance Diversity Analyzer
Loaded once at FastAPI startup via warmup() for predictable low CPU latency.
"""
import logging
from pathlib import Path
import threading
from typing import Optional
import cv2
import numpy as np

from backend.config import settings

logger = logging.getLogger(__name__)

# Precompute 2D FFT Hann window and radial frequency band mask once at module import
# (eliminates repeated allocations on every face on every camera frame).
_HANN_128 = np.outer(np.hanning(128), np.hanning(128)).astype(np.float32)
_YY_128, _XX_128 = np.ogrid[:128, :128]
_DIST_128 = np.sqrt((_YY_128 - 64) ** 2 + (_XX_128 - 64) ** 2)
_FFT_BAND_MASK_128 = (_DIST_128 >= 14.0) & (_DIST_128 <= 58.0)


class PADEngine:
    MODEL_VERSION = "Silent-Face-Anti-Spoofing MiniFASNetV2+V1SE (ONNX)"

    def __init__(self) -> None:
        self._init_lock = threading.Lock()
        self._initialized = False
        self._sessions: list[tuple[str, float, object, str, str, tuple[int, int]]] = []
        self._load_errors: list[str] = []

    def warmup(self) -> dict:
        self._ensure_init()
        return self.get_status()

    def _ensure_init(self) -> None:
        if self._initialized:
            return
        with self._init_lock:
            if self._initialized:
                return
            self._initialized = True
            try:
                import onnxruntime as ort
            except ImportError as exc:
                self._load_errors.append(f"onnxruntime not installed: {exc}")
                return

            specs = [
                ("MiniFASNetV2", 2.7, Path(settings.ANTISPOOF_V2_MODEL_PATH)),
                ("MiniFASNetV1SE", 4.0, Path(settings.ANTISPOOF_V1SE_MODEL_PATH)),
            ]
            opts = ort.SessionOptions()
            opts.intra_op_num_threads = 2
            opts.inter_op_num_threads = 1
            for name, scale, model_path in specs:
                if not model_path.exists():
                    self._load_errors.append(f"{name} weights missing at {model_path}")
                    continue
                try:
                    sess = ort.InferenceSession(str(model_path), sess_options=opts, providers=["CPUExecutionProvider"])
                    inp = sess.get_inputs()[0]
                    out = sess.get_outputs()[0]
                    in_h = int(inp.shape[2]) if len(inp.shape) >= 4 and isinstance(inp.shape[2], int) else 80
                    in_w = int(inp.shape[3]) if len(inp.shape) >= 4 and isinstance(inp.shape[3], int) else 80
                    self._sessions.append((name, scale, sess, inp.name, out.name, (in_w, in_h)))
                except Exception as exc:
                    self._load_errors.append(f"{name} load failed: {type(exc).__name__}: {exc}")

    def get_status(self) -> dict:
        self._ensure_init()
        return {
            "available": len(self._sessions) > 0,
            "model_version": self.MODEL_VERSION,
            "loaded_models": [s[0] for s in self._sessions],
            "errors": self._load_errors,
            "detail": "ready (" + ", ".join(s[0] for s in self._sessions) + ")" if self._sessions else "; ".join(self._load_errors),
        }

    @staticmethod
    def _crop_scaled_region(image: np.ndarray, bbox_xyxy: tuple[int, int, int, int], scale: float, out_wh: tuple[int, int]) -> np.ndarray:
        src_h, src_w = image.shape[:2]
        x1, y1, x2, y2 = bbox_xyxy
        box_w = max(1, x2 - x1)
        box_h = max(1, y2 - y1)
        eff_scale = min((src_h - 1) / box_h, (src_w - 1) / box_w, scale)
        new_w = box_w * eff_scale
        new_h = box_h * eff_scale
        cx = x1 + box_w / 2.0
        cy = y1 + box_h / 2.0
        cx1 = max(0, int(cx - new_w / 2.0))
        cy1 = max(0, int(cy - new_h / 2.0))
        cx2 = min(src_w - 1, int(cx + new_w / 2.0))
        cy2 = min(src_h - 1, int(cy + new_h / 2.0))
        crop = image[cy1 : cy2 + 1, cx1 : cx2 + 1]
        if crop.size == 0:
            crop = image
        return cv2.resize(crop, out_wh)

    @staticmethod
    def _softmax(logits: np.ndarray) -> np.ndarray:
        shifted = logits - np.max(logits, axis=1, keepdims=True)
        ex = np.exp(shifted)
        return ex / np.sum(ex, axis=1, keepdims=True)

    @staticmethod
    def analyze_passive_artifacts(img_bgr: np.ndarray, bbox_xyxy: tuple[int, int, int, int]) -> dict:
        """
        Detect screen-replay and printed-photo physical artifacts:
        - 2D FFT periodic moire / RGB subpixel grid spikes
        - Rectangular screen bezel / paper edge boundaries around face
        - Specular screen glare & chrominance flatness
        """
        h, w = img_bgr.shape[:2]
        x1, y1, x2, y2 = [max(0, v) for v in bbox_xyxy]
        x2, y2 = min(w, x2), min(h, y2)
        if x2 - x1 < 36 or y2 - y1 < 36:
            return {"moire_score": 0.0, "bezel_score": 0.0, "glare_ratio": 0.0, "chroma_score": 0.0, "sharp_norm": 0.0}

        face_crop = img_bgr[y1:y2, x1:x2]
        gray = cv2.cvtColor(face_crop, cv2.COLOR_BGR2GRAY)
        lap_var = float(cv2.Laplacian(gray, cv2.CV_64F).var())
        sharp_norm = min(1.0, lap_var / 220.0)

        # YCrCb chrominance + HSV saturation & glare
        ycrcb = cv2.cvtColor(face_crop, cv2.COLOR_BGR2YCrCb)
        chroma_std = float(np.std(ycrcb[:, :, 1]) + np.std(ycrcb[:, :, 2]))
        chroma_score = min(1.0, chroma_std / 26.0)
        hsv = cv2.cvtColor(face_crop, cv2.COLOR_BGR2HSV)
        glare_mask = (hsv[:, :, 2] > 246) & (hsv[:, :, 1] < 28)
        glare_ratio = float(np.mean(glare_mask))

        # 2D FFT Moire / Screen Subpixel Grid Peak Analysis on normalized 128x128 crop
        roi_fft = cv2.resize(gray, (128, 128)).astype(np.float32)
        roi_fft -= float(np.mean(roi_fft))
        mag = np.abs(np.fft.fftshift(np.fft.fft2(roi_fft * _HANN_128)))
        mid_high_band = mag[_FFT_BAND_MASK_128]
        if mid_high_band.size > 0:
            med_e = float(np.median(mid_high_band)) + 1e-6
            p995_e = float(np.percentile(mid_high_band, 99.6))
            spike_ratio = p995_e / med_e
            moire_score = float(max(0.0, min(1.0, (spike_ratio - 6.0) / 14.0)))
        else:
            moire_score = 0.0

        # Screen bezel / printed paper rectangular frame around expanded 2.8x ROI
        bw, bh = x2 - x1, y2 - y1
        ex1 = max(0, int(x1 - bw * 0.85))
        ey1 = max(0, int(y1 - bh * 0.85))
        ex2 = min(w, int(x2 + bw * 0.85))
        ey2 = min(h, int(y2 + bh * 0.85))
        outer = cv2.resize(cv2.cvtColor(img_bgr[ey1:ey2, ex1:ex2], cv2.COLOR_BGR2GRAY), (160, 160))
        edges = cv2.Canny(outer, 70, 170)
        # Mask out central face oval so only surrounding border edges count
        edges[40:120, 42:118] = 0
        lines = cv2.HoughLinesP(edges, 1, np.pi / 180, threshold=42, minLineLength=48, maxLineGap=8)
        horiz_vert_lines = 0
        if lines is not None:
            for ln in lines.reshape(-1, 4):
                lx1, ly1, lx2, ly2 = int(ln[0]), int(ln[1]), int(ln[2]), int(ln[3])
                dx, dy = abs(lx2 - lx1), abs(ly2 - ly1)
                if dx > 42 and dy <= 5:
                    horiz_vert_lines += 1
                elif dy > 42 and dx <= 5:
                    horiz_vert_lines += 1
        bezel_score = float(min(1.0, horiz_vert_lines / 4.0))

        return {
            "moire_score": round(moire_score, 3),
            "bezel_score": round(bezel_score, 3),
            "glare_ratio": round(glare_ratio, 4),
            "chroma_score": round(chroma_score, 3),
            "sharp_norm": round(sharp_norm, 3),
        }

    def predict(self, img_bgr: np.ndarray, bbox_xyxy: tuple[int, int, int, int]) -> dict:
        """
        Evaluate a face crop with MiniFASNetV2 + MiniFASNetV1SE ONNX ensemble and passive artifacts.
        Returns normalized probabilities, attack category, and calibrated verdict.
        """
        self._ensure_init()
        artifacts = self.analyze_passive_artifacts(img_bgr, bbox_xyxy)

        if not self._sessions:
            # Fallback if ONNX weights are absent (should not happen in normal setup)
            heur = 0.45 * artifacts["sharp_norm"] + 0.35 * artifacts["chroma_score"] + 0.20 * (1.0 - artifacts["moire_score"])
            return {
                "model_available": False,
                "model_version": "OpenCV passive fallback (ONNX weights missing)",
                "print_prob": round(max(0.0, 0.5 - 0.4 * artifacts["chroma_score"]), 4),
                "live_prob": round(heur, 4),
                "replay_prob": round(max(artifacts["moire_score"], artifacts["bezel_score"]) * 0.6, 4),
                "adjusted_live_prob": round(heur, 4),
                "verdict": "LIVE" if heur >= settings.LIVENESS_MIN_SCORE else "UNCERTAIN",
                "attack_category": None,
                "artifacts": artifacts,
            }

        probs_list = []
        per_model = {}
        for name, scale, sess, in_name, out_name, out_wh in self._sessions:
            crop = self._crop_scaled_region(img_bgr, bbox_xyxy, scale, out_wh)
            tensor = np.expand_dims(np.transpose(crop.astype(np.float32), (2, 0, 1)), axis=0)
            logits = sess.run([out_name], {in_name: tensor})[0]
            probs = self._softmax(np.asarray(logits, dtype=np.float32))[0]
            # Silent-Face-Anti-Spoofing classes: 0 = print spoof, 1 = real/live, 2 = replay spoof
            p_print, p_live, p_replay = float(probs[0]), float(probs[1]), float(probs[2])
            probs_list.append((p_print, p_live, p_replay))
            per_model[name] = {
                "print": round(p_print, 4),
                "live": round(p_live, 4),
                "replay": round(p_replay, 4),
            }

        mean_print = float(np.mean([p[0] for p in probs_list]))
        mean_live = float(np.mean([p[1] for p in probs_list]))
        mean_replay = float(np.mean([p[2] for p in probs_list]))

        # Penalize live score when strong screen moire + bezel OR heavy screen glare appear simultaneously
        artifact_penalty = 0.0
        if artifacts["moire_score"] >= 0.45:
            artifact_penalty += 0.22 * artifacts["moire_score"]
        if artifacts["bezel_score"] >= 0.50:
            artifact_penalty += 0.18 * artifacts["bezel_score"]
        if artifacts["glare_ratio"] >= 0.12:
            artifact_penalty += 0.15

        adjusted_live = float(max(0.0, min(1.0, mean_live - artifact_penalty)))
        attack_prob = float(max(mean_print, mean_replay, mean_print + mean_replay if artifact_penalty > 0.15 else 0.0))

        attack_category: Optional[str] = None
        if attack_prob >= settings.PAD_ATTACK_THRESHOLD or adjusted_live < 0.36:
            verdict = "POSSIBLE_PRESENTATION_ATTACK"
            if mean_replay + 0.3 * artifacts["moire_score"] + 0.25 * artifacts["bezel_score"] >= mean_print:
                attack_category = "SCREEN_REPLAY_ATTACK"
            else:
                attack_category = "PRINT_ATTACK"
        elif adjusted_live >= settings.PAD_LIVE_THRESHOLD:
            verdict = "LIVE"
        else:
            verdict = "UNCERTAIN"

        return {
            "model_available": True,
            "model_version": self.MODEL_VERSION,
            "print_prob": round(mean_print, 4),
            "live_prob": round(mean_live, 4),
            "replay_prob": round(mean_replay, 4),
            "adjusted_live_prob": round(adjusted_live, 4),
            "verdict": verdict,
            "attack_category": attack_category,
            "per_model": per_model,
            "artifacts": artifacts,
        }


pad_engine = PADEngine()
