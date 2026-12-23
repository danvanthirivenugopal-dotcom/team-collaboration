"""
Profile Image Service (Strictly Separated from Biometric Face Templates):
- Validates uploaded JPEG/PNG/WEBP images (magic/content check, dimension limits, size limit)
- Strips EXIF metadata, applies orientation fix, resizes cleanly to 320x320 square JPEG
- Extracts natural front-facing headshot only when explicit profile_photo_consent is granted
- Stores images inside a private storage root using opaque filenames (never exposed publicly)
- Increments profile_image_version on every change for reliable cache invalidation
"""
from datetime import datetime, timezone
import io
import logging
from pathlib import Path
import re
import secrets
from typing import Optional

import cv2
from fastapi import HTTPException, Request, status
import numpy as np
from PIL import Image, ImageOps, UnidentifiedImageError
from sqlalchemy.orm import Session

from backend.config import settings
from backend.database.models import User
from backend.services.audit_service import log_audit

logger = logging.getLogger("faceai.profile_image")

ALLOWED_IMAGE_FORMATS = frozenset({"JPEG", "PNG", "WEBP"})
_SAFE_FILENAME_RE = re.compile(r"^[A-Za-z0-9_.\-]{4,120}$")
_MARKUP_SNIFF_RE = re.compile(rb"^\s*(<\?xml|<svg|<html|<!doctype|<script)", re.IGNORECASE)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def get_storage_root() -> Path:
    root = Path(settings.PROFILE_IMAGES_DIR).resolve()
    root.mkdir(parents=True, exist_ok=True)
    return root


def _resolve_safe_file(filename: Optional[str]) -> Optional[Path]:
    if not filename or not _SAFE_FILENAME_RE.match(filename):
        return None
    root = get_storage_root()
    candidate = (root / filename).resolve()
    if candidate.parent != root:
        return None
    return candidate


def validate_and_normalize_image(raw_bytes: bytes) -> bytes:
    """Verify binary image payload is a safe raster JPEG/PNG/WEBP, strip EXIF, and resize to 320x320 JPEG."""
    if not raw_bytes:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Please choose an image file.")
    max_bytes = int(getattr(settings, "PROFILE_IMAGE_MAX_BYTES", 2 * 1024 * 1024))
    if len(raw_bytes) > max_bytes:
        mb = max_bytes / (1024 * 1024)
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Profile image exceeds maximum allowed size of {mb:.1f} MB.",
        )
    if _MARKUP_SNIFF_RE.match(raw_bytes[:256]):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Unsupported image format. Upload a JPEG, PNG, or WEBP photograph.",
        )

    try:
        with Image.open(io.BytesIO(raw_bytes)) as img:
            fmt = (img.format or "").upper()
            if fmt not in ALLOWED_IMAGE_FORMATS:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Unsupported image format. Allowed formats: JPEG, PNG, WEBP.",
                )
            img.load()
            w, h = img.size
            if w < 48 or h < 48:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Image is too small. Minimum resolution is 48x48 pixels.",
                )
            if w > 6000 or h > 6000 or (w * h) > 25_000_000:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Image dimensions exceed maximum allowed limits.",
                )

            oriented = ImageOps.exif_transpose(img)
            if oriented.mode in ("RGBA", "LA") or (oriented.mode == "P" and "transparency" in oriented.info):
                rgba = oriented.convert("RGBA")
                bg = Image.new("RGB", rgba.size, (255, 255, 255))
                bg.paste(rgba, mask=rgba.split()[3])
                rgb = bg
            else:
                rgb = oriented.convert("RGB")

            rw, rh = rgb.size
            side = min(rw, rh)
            left = (rw - side) // 2
            top = (rh - side) // 2
            cropped = rgb.crop((left, top, left + side, top + side))
            resized = cropped.resize((320, 320), Image.Resampling.LANCZOS)

            out = io.BytesIO()
            resized.save(out, format="JPEG", quality=88, optimize=True)
            return out.getvalue()
    except HTTPException:
        raise
    except (UnidentifiedImageError, OSError, ValueError):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid or corrupted image file. Please upload a valid JPEG, PNG, or WEBP photo.",
        )


def prepare_front_scan_profile_image(img_bgr: np.ndarray, bbox_xyxy: tuple[int, int, int, int]) -> bytes:
    """
    Create a natural, proportional headshot JPEG in memory from the live front-facing camera frame.
    Never reads or stores ArcFace embeddings or biometric feature data.
    """
    ih, iw = img_bgr.shape[:2]
    x1, y1, x2, y2 = bbox_xyxy
    bw = max(1, x2 - x1)
    bh = max(1, y2 - y1)
    cx = (x1 + x2) // 2
    cy = int((y1 + y2) * 0.5 - bh * 0.06)
    half_side = max(int(max(bw, bh) * 0.95), 96)

    left = max(0, cx - half_side)
    top = max(0, cy - half_side)
    right = min(iw, cx + half_side)
    bottom = min(ih, cy + half_side)
    headshot_bgr = img_bgr[top:bottom, left:right]
    if headshot_bgr.size == 0:
        headshot_bgr = img_bgr

    headshot_rgb = cv2.cvtColor(headshot_bgr, cv2.COLOR_BGR2RGB)
    pil_img = Image.fromarray(headshot_rgb)
    out = io.BytesIO()
    pil_img.save(out, format="JPEG", quality=92)
    return validate_and_normalize_image(out.getvalue())


def save_user_profile_image(
    db: Session,
    user: User,
    raw_bytes: bytes,
    *,
    is_initial_scan: bool = False,
    actor: Optional[User] = None,
    request: Optional[Request] = None,
) -> User:
    """Validate, store, and version-bump a user's separate profile image without touching biometrics or attendance."""
    clean_jpeg = validate_and_normalize_image(raw_bytes)
    root = get_storage_root()
    new_filename = f"u_{int(user.id)}_{secrets.token_hex(8)}.jpg"
    dest_path = (root / new_filename).resolve()
    if dest_path.parent != root:
        raise HTTPException(status_code=500, detail="Invalid storage destination.")

    old_filename = user.profile_image_path
    dest_path.write_bytes(clean_jpeg)

    if old_filename and old_filename != new_filename:
        old_path = _resolve_safe_file(old_filename)
        if old_path and old_path.exists():
            try:
                old_path.unlink(missing_ok=True)
            except OSError as exc:
                logger.warning("Could not remove superseded profile image for user_id=%s: %s", user.id, type(exc).__name__)

    user.profile_image_path = new_filename
    user.profile_image_version = int(user.profile_image_version or 1) + 1
    user.profile_image_updated_at = _utc_now()

    log_audit(
        db,
        action="PROFILE_PHOTO_INITIALIZED" if is_initial_scan else "PROFILE_PHOTO_UPDATED",
        details=(
            f"Initial front-scan profile image stored for user #{user.id} (v{user.profile_image_version})"
            if is_initial_scan
            else f"Profile photo updated for user #{user.id} (v{user.profile_image_version})"
        ),
        actor_user_id=actor.id if actor else user.id,
        company_id=user.company_id,
        target_user_id=user.id,
        request=request,
    )
    return user


def delete_user_profile_image(
    db: Session,
    user: User,
    *,
    actor: Optional[User] = None,
    request: Optional[Request] = None,
) -> User:
    old_filename = user.profile_image_path
    if old_filename:
        old_path = _resolve_safe_file(old_filename)
        if old_path and old_path.exists():
            try:
                old_path.unlink(missing_ok=True)
            except OSError as exc:
                logger.warning("Could not delete profile image for user_id=%s: %s", user.id, type(exc).__name__)
    user.profile_image_path = None
    user.profile_image_version = int(user.profile_image_version or 1) + 1
    user.profile_image_updated_at = _utc_now()
    log_audit(
        db,
        action="PROFILE_PHOTO_DELETED",
        details=f"Profile photo removed for user #{user.id}",
        actor_user_id=actor.id if actor else user.id,
        company_id=user.company_id,
        target_user_id=user.id,
        request=request,
    )
    return user


def read_user_profile_image_bytes(user: User) -> Optional[bytes]:
    if not user.profile_image_path:
        return None
    p = _resolve_safe_file(user.profile_image_path)
    if not p or not p.is_file():
        logger.warning("Profile image missing or invalid reference for user_id=%s", user.id)
        return None
    try:
        return p.read_bytes()
    except OSError as exc:
        logger.warning("Failed to read profile image for user_id=%s: %s", user.id, type(exc).__name__)
        return None


def user_profile_image_meta(user: User, *, use_self_url: bool = False) -> dict:
    has_img = bool(getattr(user, "profile_image_path", None))
    ver = int(getattr(user, "profile_image_version", 1) or 1)
    if not has_img:
        url = None
    elif use_self_url:
        url = f"/auth/me/profile-image?v={ver}"
    else:
        url = f"/dashboard/users/{user.id}/profile-image?v={ver}"
    return {
        "has_profile_image": has_img,
        "profile_image_version": ver,
        "profile_image_url": url,
    }
