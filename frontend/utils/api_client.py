"""HTTP API client communicating strictly with FastAPI, with transparent refresh-token renewal."""
import base64
import hashlib
import os
from typing import Any, Optional
import requests
import streamlit as st
from dotenv import load_dotenv

load_dotenv()

_DEFAULT_BACKEND_HOST = os.getenv("BACKEND_HOST", "127.0.0.1").strip() or "127.0.0.1"
_DEFAULT_BACKEND_PORT = os.getenv("BACKEND_PORT", "8000").strip() or "8000"
_FALLBACK_BACKEND_URL = f"http://{_DEFAULT_BACKEND_HOST}:{_DEFAULT_BACKEND_PORT}"

API_BASE_URL = (os.getenv("BACKEND_API_URL") or _FALLBACK_BACKEND_URL).rstrip("/")
PUBLIC_API_BASE_URL = (os.getenv("PUBLIC_BACKEND_API_URL") or API_BASE_URL).rstrip("/")


class ApiError(RuntimeError):
    def __init__(self, status_code: int, message: str):
        super().__init__(message)
        self.status_code = status_code
        self.message = message


def _headers(token: Optional[str] = None, extra: Optional[dict[str, str]] = None) -> dict[str, str]:
    hdrs = {"Accept": "application/json"}
    if token:
        hdrs["Authorization"] = f"Bearer {token}"
    dash_auth = st.session_state.get("dashboard_auth_token")
    if dash_auth:
        hdrs["X-Dashboard-Auth"] = dash_auth
    if extra:
        hdrs.update(extra)
    return hdrs


def _try_refresh_access_token() -> Optional[str]:
    refresh_tok = st.session_state.get("refresh_token")
    if not refresh_tok:
        return None
    try:
        r = requests.post(
            f"{API_BASE_URL}/auth/refresh",
            json={"refresh_token": refresh_tok},
            headers={"Accept": "application/json"},
            timeout=10,
        )
        if r.status_code == 200:
            data = r.json()
            st.session_state["token"] = data["access_token"]
            st.session_state["refresh_token"] = data["refresh_token"]
            return data["access_token"]
    except Exception:
        pass
    return None


def _request_with_refresh(
    method: str,
    path: str,
    token: Optional[str] = None,
    extra_headers: Optional[dict[str, str]] = None,
    **kwargs,
) -> requests.Response:
    try:
        resp = requests.request(method, f"{API_BASE_URL}{path}", headers=_headers(token, extra_headers), **kwargs)
        if resp.status_code == 401 and token and not path.startswith("/auth/"):
            new_tok = _try_refresh_access_token()
            if new_tok:
                resp = requests.request(
                    method, f"{API_BASE_URL}{path}", headers=_headers(new_tok, extra_headers), **kwargs
                )
        return resp
    except requests.ConnectionError:
        raise ApiError(0, "Cannot reach backend API server. Make sure FastAPI is running.")


def _handle_response(resp: requests.Response) -> Any:
    if resp.status_code >= 400:
        try:
            body = resp.json()
            detail = body.get("detail") or str(body)
        except Exception:
            detail = resp.text or f"Request failed ({resp.status_code})"
        raise ApiError(resp.status_code, detail)
    return resp.json()


def api_get(path: str, token: Optional[str] = None, params: Optional[dict] = None, timeout: int = 15) -> Any:
    resp = _request_with_refresh("GET", path, token=token, params=params, timeout=timeout)
    return _handle_response(resp)


def api_post(
    path: str,
    payload: dict,
    token: Optional[str] = None,
    extra_headers: Optional[dict[str, str]] = None,
    timeout: int = 45,
) -> Any:
    resp = _request_with_refresh("POST", path, token=token, extra_headers=extra_headers, json=payload, timeout=timeout)
    return _handle_response(resp)


def api_put(
    path: str,
    payload: dict,
    token: Optional[str] = None,
    params: Optional[dict] = None,
    extra_headers: Optional[dict[str, str]] = None,
    timeout: int = 20,
) -> Any:
    resp = _request_with_refresh("PUT", path, token=token, extra_headers=extra_headers, json=payload, params=params, timeout=timeout)
    return _handle_response(resp)


def api_delete(
    path: str,
    token: Optional[str] = None,
    params: Optional[dict] = None,
    extra_headers: Optional[dict[str, str]] = None,
    timeout: int = 20,
) -> Any:
    resp = _request_with_refresh("DELETE", path, token=token, params=params, extra_headers=extra_headers, timeout=timeout)
    return _handle_response(resp)


def api_download(path: str, token: str, params: Optional[dict] = None, timeout: int = 30) -> bytes:
    resp = _request_with_refresh("GET", path, token=token, params=params, timeout=timeout)
    if resp.status_code >= 400:
        raise ApiError(resp.status_code, f"Report download failed ({resp.status_code}).")
    return resp.content


def api_upload_file(
    path: str,
    field_name: str,
    filename: str,
    content_bytes: bytes,
    content_type: str = "image/jpeg",
    token: Optional[str] = None,
    extra_headers: Optional[dict[str, str]] = None,
    method: str = "PUT",
    timeout: int = 30,
) -> Any:
    resp = _request_with_refresh(
        method,
        path,
        token=token,
        extra_headers=extra_headers,
        files={field_name: (filename or "profile.jpg", content_bytes, content_type or "image/jpeg")},
        timeout=timeout,
    )
    return _handle_response(resp)


def fetch_authenticated_image_data_uri(
    path: Optional[str],
    token: Optional[str],
    version: int = 1,
) -> Optional[str]:
    """
    Fetch an authenticated profile image from FastAPI and return a data URI for inline rendering.
    Caches by (token_fingerprint, clean_path, version) so bumping profile_image_version invalidates cache immediately.
    """
    if not path or not token:
        return None
    clean_path = path.split("?")[0]
    tok_fp = hashlib.sha256(token.encode("utf-8")).hexdigest()[:12]
    cache_key = f"{tok_fp}:{clean_path}:v{int(version)}"
    cache = st.session_state.setdefault("_profile_img_cache", {})
    if cache_key in cache:
        return cache[cache_key]

    try:
        resp = _request_with_refresh(
            "GET",
            clean_path,
            token=token,
            params={"v": int(version)},
            timeout=10,
        )
        if resp.status_code == 200 and resp.content:
            mime = resp.headers.get("Content-Type", "image/jpeg").split(";")[0].strip() or "image/jpeg"
            uri = f"data:{mime};base64,{base64.b64encode(resp.content).decode('ascii')}"
        else:
            uri = None
    except Exception:
        uri = None

    if len(cache) > 150:
        cache.clear()
    cache[cache_key] = uri
    return uri


def invalidate_profile_image_cache() -> None:
    st.session_state.pop("_profile_img_cache", None)
