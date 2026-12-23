"""Bidirectional Streamlit component for live browser face enrollment, attendance & recovery."""
from pathlib import Path
from typing import Any, Optional
import streamlit.components.v1 as components

_COMPONENT_DIR = Path(__file__).resolve().parent
_live_scanner_func = components.declare_component("live_face_scanner", path=str(_COMPONENT_DIR))


def live_face_scanner(
    mode: str,
    api_base_url: str,
    theme: dict,
    enrollment_token: Optional[str] = None,
    auth_token: Optional[str] = None,
    recovery_session_id: Optional[str] = None,
    initial_challenge: Optional[dict[str, Any]] = None,
    scanner_code: Optional[str] = None,
    scanner_session_id: Optional[str] = None,
    scan_nonce: int = 0,
    key: Optional[str] = None,
) -> Optional[dict[str, Any]]:
    """
    Render the live browser camera scanner component.
    mode: "enroll" | "attendance" | "recovery"
    """
    return _live_scanner_func(
        mode=mode,
        api_base_url=api_base_url,
        theme={
            "mode": theme["name"],
            "primary": theme["primary"],
            "lightBlue": theme["light_blue"],
            "success": theme["success"],
            "error": theme["error"],
            "warning": theme["warning"],
            "bgCard": theme["bg_card"],
            "bgSecondary": theme["bg_secondary"],
            "textPrimary": theme["text_primary"],
            "textSecondary": theme["text_secondary"],
            "border": theme["border"],
        },
        enrollment_token=enrollment_token or "",
        auth_token=auth_token or "",
        recovery_session_id=recovery_session_id or "",
        initial_challenge=initial_challenge or {},
        scanner_code=scanner_code or "",
        scanner_session_id=scanner_session_id or "",
        scan_nonce=scan_nonce,
        default=None,
        key=key,
    )
