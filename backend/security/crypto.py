"""Biometric embedding encryption at rest using Fernet (AES-128-CBC + HMAC-SHA256)."""
from functools import lru_cache
from cryptography.fernet import Fernet, InvalidToken
import numpy as np

from backend.config import settings


@lru_cache(maxsize=4)
def _build_fernet(key: str) -> Fernet:
    return Fernet(key.encode("utf-8"))


def _get_fernet() -> Fernet:
    key = settings.BIOMETRIC_ENCRYPTION_KEY
    if not key or key.startswith("REPLACE_"):
        raise RuntimeError(
            "BIOMETRIC_ENCRYPTION_KEY is not configured in environment/.env. "
            "Generate one with Fernet.generate_key()."
        )
    return _build_fernet(key)


def encrypt_embedding(embedding: np.ndarray) -> bytes:
    """Serialize float32 vector and encrypt with Fernet before storing in MySQL."""
    vec = np.asarray(embedding, dtype=np.float32).ravel()
    norm = np.linalg.norm(vec)
    if norm > 0:
        vec = vec / norm
    return _get_fernet().encrypt(vec.tobytes())


def decrypt_embedding(payload: bytes, expected_dim: int = 512) -> np.ndarray:
    """Decrypt stored biometric template back to normalized float32 numpy vector."""
    try:
        raw = _get_fernet().decrypt(payload)
    except InvalidToken as exc:
        raise ValueError("Unable to decrypt biometric template (key mismatch or corrupted data).") from exc
    vec = np.frombuffer(raw, dtype=np.float32)
    if expected_dim and vec.size != expected_dim:
        raise ValueError(f"Unexpected embedding dimension: {vec.size} (expected {expected_dim}).")
    norm = np.linalg.norm(vec)
    return vec / norm if norm > 0 else vec


def encrypt_secret(plain_text: str) -> bytes:
    """Encrypt sensitive application secret (e.g., TOTP MFA seed) at rest."""
    return _get_fernet().encrypt(plain_text.encode("utf-8"))


def decrypt_secret(payload: bytes) -> str:
    """Decrypt sensitive secret at rest."""
    try:
        return _get_fernet().decrypt(payload).decode("utf-8")
    except InvalidToken as exc:
        raise ValueError("Unable to decrypt stored secret.") from exc
