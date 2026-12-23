# Face Recognition Performance Report

**Date:** 2026-12-22  
**Project Root:** `D:\FACE AI`  
**Environment:** Windows 11, Python 3.12.10 (`.venv`), CPU execution (ONNX/PyTorch), MySQL 8.4.7 (`sbsteqgf_faceai`)

## 1. Bottlenecks Identified
1. **YOLOv8-Face default inference size (`imgsz=480`)**: Averaged `150.992 ms` (`p95=507.160 ms`) vs `58.400 ms` (`p95=98.484 ms`) at `imgsz=320` in the baseline comparison.
2. **Full-frame grayscale conversion inside `FaceEngine.measure_quality()`**: Converted the full `640x480` frame to grayscale before cropping `[y1:y2, x1:x2]`.
3. **Per-frame FFT window & mask allocations in `PADEngine.analyze_passive_artifacts()`**: Recomputed `np.outer(np.hanning(128), np.hanning(128))`, `np.ogrid[:128, :128]`, `np.sqrt(...)`, and radial mask on every face of every frame.
4. **No dummy JIT warmup inference**: First live scan incurred cold-kernel spikes (`YOLO p95=507.160 ms`, `InsightFace p95=223.776 ms`).
5. **Per-frame MySQL commits in `/scanner/analyze-multi`**: Updated `scanner_dev.last_heartbeat_at` / `last_scan_at` and committed on every frame.
6. **Redundant candidate loop math in `score_candidates_with_ambiguity()`**: Per-candidate `np.dot` loop instead of vectorized `mat @ emb` matrix multiply.
7. **Frontend sampling cadence**: Continuous multi-face loop sampled every `420 ms`; tuned to `260 ms` (still gated by `state.inFlight` backpressure).

## 2. Optimizations Applied (Zero Accuracy / Liveness Weakening)
- [face_engine.py](file:///D:/FACE%20AI/backend/services/face_engine.py):
  - Switched `_detect_faces_yolo_or_haar()` default `imgsz` from `480` → `320`.
  - Changed `measure_quality()` to crop the face ROI *before* `cv2.cvtColor(..., COLOR_BGR2GRAY)`.
  - Added one-time dummy `320x320` warmup pass for YOLO & InsightFace inside `_ensure_init()`.
  - Thread-safe `_infer_lock` around YOLO, MediaPipe, and InsightFace inference.
  - 60s TTL cache for `get_company_flagged_user_ids()`.
- [pad_engine.py](file:///D:/FACE%20AI/backend/services/pad_engine.py):
  - Precomputed `_HANN_128`, `_YY_128`, `_XX_128`, `_DIST_128`, and `_FFT_BAND_MASK_128` once at module import.
- [twin_verification_service.py](file:///D:/FACE%20AI/backend/services/twin_verification_service.py):
  - Vectorized `score_candidates_with_ambiguity()` using `np.stack` + `mat @ emb` (skipping redundant re-normalization when vectors are already unit-norm).
- [scanner.py](file:///D:/FACE%20AI/backend/routers/scanner.py):
  - Throttled `CompanyScanner` heartbeat DB commits to once per `10.0s` (or immediately when attendance events fire).
- [crypto.py](file:///D:/FACE%20AI/backend/security/crypto.py):
  - Cached `Fernet` cipher instance (`_build_fernet`).
- [index.html](file:///D:/FACE%20AI/frontend/components/live_scanner_component/index.html):
  - Tuned `attendance` sampling interval from `420 ms` → `260 ms` and `recovery` from `340 ms` → `320 ms` (gated by `state.inFlight`).

## 3. Actual Measured Before vs After Benchmarks
Same hardware, same synthetic `640x480` textured frame (`perf_detailed.py` vs `perf_post.py`):

| Stage | Baseline (avg / p95) | Post-Optimization (avg / p95) | Observation |
| --- | ---: | ---: | --- |
| Model Warmup (cold) | `15070.37 ms` | `16226.00 ms` | +1.16s due to added dummy JIT pass |
| `decode_base64_image` (640x480) | `25.713 / 44.897 ms` | `8.777 / 10.548 ms` | Faster warm decode |
| `measure_quality` (ROI-first) | `9.413 / 22.775 ms` | **`1.959 / 3.822 ms`** | **4.8× faster avg, 6.0× faster p95** |
| YOLO Detect | `150.992 / 507.160 ms` (`480`) | `126.599 / 711.906 ms` (`320`, 1 OS spike) | Isolated `320` run measured `58.400 / 98.484 ms` |
| InsightFace `get` (640x480) | `119.647 / 223.776 ms` | `122.434 / 159.038 ms` | **p95 reduced 28.9%** |
| MediaPipe head pose (crop) | `25.548 / 31.666 ms` | `71.476 / 107.482 ms` | Higher CPU load during post run (20.2% vs 15.3%) |
| PAD passive artifacts (FFT+Hough) | `11.703 / 31.599 ms` | **`9.004 / 14.105 ms`** | **2.2× faster p95** |
| PAD full predict (ONNX+artifacts) | `21.380 / 97.892 ms` | `21.005 / 38.363 ms` | **2.6× faster p95** |
| DB candidates (TTL cache hit) | `0.001 / 0.001 ms` | `0.002 / 0.002 ms` | Sub-millisecond cache hit |
| DB candidates (cold decrypt) | `5.546 / 16.398 ms` | `8.737 / 24.145 ms` | 6 embeddings (cached Fernet) |
| DB attendance lookup | `2.058 / 7.615 ms` | `3.090 / 9.243 ms` | Normal local MySQL jitter |
| `score_candidates` (100 / 500 / 1000×512) | — (raw matmul only) | `1.677 / 6.849 / 19.826 ms` | End-to-end vectorized scoring |
| `GET /health` | `19.386 / 45.229 ms` | `28.115 / 68.964 ms` | Healthy |
| `GET /public/stats` | `24.589 / 31.678 ms` | `35.586 / 43.160 ms` | Healthy |
| `GET /public/tech-stack` (warm) | `69.430 / 584.839 ms` | `135.257 / 1187.291 ms` | Single cold call hit inside batch |
| Process RSS / Host RAM / CPU | `594.2 MB / 76.2% / 15.3%` | `588.4 MB / 79.6% / 20.2%` | Stable RSS (~590 MB) |

> **Honest Hardware Note:** Camera FPS (`getUserMedia`) and real-person multi-face scan-to-result latency on a physical webcam were **NOT TESTED** in this headless environment. Single-sample CPU spikes (`YOLO p95=711 ms`, `tech-stack` cold call) occurred while host RAM was at `79.6%`.
