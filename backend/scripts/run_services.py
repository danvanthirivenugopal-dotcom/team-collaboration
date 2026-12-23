"""
Windows-safe service launcher & port-conflict guard for Face AI Attendance System.
Prevents WinError 10013 (Windows SO_REUSEADDR collision on occupied ports) and duplicate
backend/frontend instances by performing preflight port, excluded-range, PID, and health checks.
"""
import argparse
import errno
import os
from pathlib import Path
import re
import signal
import socket
import subprocess
import sys
import time
from typing import Optional
from urllib.error import URLError
from urllib.request import urlopen

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend.config import settings


def get_windows_excluded_ranges(protocol: str = "tcp") -> list[tuple[int, int]]:
    """Return Windows TCP excluded port ranges via netsh (empty list on non-Windows)."""
    if os.name != "nt":
        return []
    ranges: list[tuple[int, int]] = []
    for ip_ver in ("ipv4", "ipv6"):
        try:
            proc = subprocess.run(
                ["netsh", "interface", ip_ver, "show", "excludedportrange", f"protocol={protocol}"],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            for line in proc.stdout.splitlines():
                m = re.match(r"^\s*(\d+)\s+(\d+)\b", line)
                if m:
                    ranges.append((int(m.group(1)), int(m.group(2))))
        except Exception:
            continue
    return ranges


def is_port_in_excluded_range(port: int) -> Optional[tuple[int, int]]:
    for start_p, end_p in get_windows_excluded_ranges("tcp"):
        if start_p <= port <= end_p:
            return (start_p, end_p)
    return None


def find_listening_pids(port: int) -> list[int]:
    """Discover PIDs currently LISTENING on `port` using netstat (Windows/cross-platform safe)."""
    pids: list[int] = []
    seen: set[int] = set()
    try:
        args = ["netstat", "-ano"] if os.name == "nt" else ["ss", "-lntp"]
        proc = subprocess.run(args, capture_output=True, text=True, timeout=5, check=False)
        pattern = re.compile(rf":{port}\s+.*LISTENING\s+(\d+)", re.IGNORECASE)
        for line in proc.stdout.splitlines():
            m = pattern.search(line)
            if m:
                pid = int(m.group(1))
                if pid > 0 and pid not in seen:
                    seen.add(pid)
                    pids.append(pid)
    except Exception:
        pass
    return pids


def describe_pid(pid: int) -> str:
    """Return executable / command summary for a running PID."""
    if os.name == "nt":
        try:
            proc = subprocess.run(
                ["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            line = proc.stdout.strip().splitlines()[0] if proc.stdout.strip() else ""
            if line and not line.startswith("INFO:"):
                name = line.split(",")[0].strip().strip('"')
                return f"{name} (PID {pid})"
        except Exception:
            pass
    return f"PID {pid}"


def probe_socket_bind(host: str, port: int) -> tuple[bool, Optional[OSError]]:
    """
    Reproduce Uvicorn's exact socket bind semantics on Windows (with SO_REUSEADDR=1)
    plus a connect probe to verify whether `host:port` can actually be bound cleanly.
    """
    # Check active TCP listener first
    connect_host = "127.0.0.1" if host in ("0.0.0.0", "::", "") else host
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    probe.settimeout(0.6)
    try:
        if probe.connect_ex((connect_host, port)) == 0:
            return False, OSError(errno.EADDRINUSE, f"Port {port} is already accepting connections on {connect_host}.")
    finally:
        probe.close()

    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    sock = socket.socket(family=family, type=socket.SOCK_STREAM, proto=socket.IPPROTO_TCP)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        sock.bind((host, port))
        return True, None
    except OSError as exc:
        return False, exc
    finally:
        sock.close()


def check_existing_service_health(service: str, host: str, port: int) -> bool:
    check_host = "127.0.0.1" if host in ("0.0.0.0", "::", "") else host
    path = "/health" if service == "backend" else "/_stcore/health"
    url = f"http://{check_host}:{port}{path}"
    try:
        with urlopen(url, timeout=2.0) as resp:
            if resp.status != 200:
                return False
            body = resp.read(1024).decode("utf-8", errors="ignore")
            if service == "backend":
                return "face-ai-attendance-api" in body
            return "ok" in body.lower()
    except (URLError, OSError, ValueError):
        return False


def stop_pids(pids: list[int], port: Optional[int] = None, timeout_s: float = 5.0) -> None:
    """Gracefully terminate existing local Face AI listener processes before restart."""
    for pid in pids:
        try:
            if os.name == "nt":
                subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, timeout=5, check=False)
            else:
                os.kill(pid, signal.SIGTERM)
        except Exception:
            pass
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        time.sleep(0.25)
        still_listening = bool(find_listening_pids(port)) if port is not None else bool(find_listening_pids_all(pids))
        if not still_listening:
            break


def find_listening_pids_all(target_pids: list[int]) -> set[int]:
    if os.name != "nt":
        return set()
    alive: set[int] = set()
    for pid in target_pids:
        desc = describe_pid(pid)
        if "(" in desc:
            alive.add(pid)
    return alive


def ensure_port_ready(service: str, host: str, port: int, restart: bool = False) -> str:
    """
    Validate port availability before launching backend/frontend.
    Returns:
      - 'start' if port is free to bind
      - 'already_running' if the healthy Face AI service already owns the port (and restart=False)
    Raises RuntimeError with actionable diagnostic guidance if blocked by excluded range or another app.
    """
    excluded = is_port_in_excluded_range(port)
    pids = find_listening_pids(port)
    already_healthy = check_existing_service_health(service, host, port) if pids or excluded is None else False

    if already_healthy and not restart:
        holders = ", ".join(describe_pid(p) for p in pids) if pids else f"{host}:{port}"
        print(
            f"[Face AI] {service.capitalize()} is already running cleanly on http://{host}:{port} ({holders}). "
            "Skipping duplicate launch to prevent WinError 10013."
        )
        return "already_running"

    if pids and restart and already_healthy:
        print(f"[Face AI] Restarting existing {service} on {host}:{port} (stopping PIDs: {pids})...")
        stop_pids(pids, port=port)
        time.sleep(0.4)
        pids = find_listening_pids(port)

    can_bind, bind_err = probe_socket_bind(host, port)
    if can_bind:
        return "start"

    err_num = getattr(bind_err, "winerror", None) or getattr(bind_err, "errno", None)
    holders = ", ".join(describe_pid(p) for p in pids) if pids else "unknown process or Windows reservation"
    if excluded:
        raise RuntimeError(
            f"Port {port} falls inside Windows TCP excluded port range {excluded[0]}-{excluded[1]}. "
            f"Set {'BACKEND_PORT' if service == 'backend' else 'FRONTEND_PORT'} to a free port in .env "
            "(and update BACKEND_API_URL / PUBLIC_BACKEND_API_URL if changing backend port)."
        )
    if pids:
        raise RuntimeError(
            f"Cannot start {service} on {host}:{port} — port is already in use by {holders} "
            f"(Windows returns WinError 10013 when SO_REUSEADDR binds an occupied port). "
            f"Stop that process or re-run with `--restart` / a different port in .env."
        )
    raise RuntimeError(
        f"Cannot bind {service} socket on {host}:{port} ({bind_err}, code={err_num}). "
        "Verify host/port configuration in .env or choose an available port."
    )


def run_backend(host: str, port: int, reload: bool = False, restart: bool = False) -> int:
    try:
        state = ensure_port_ready("backend", host, port, restart=restart)
    except RuntimeError as exc:
        print(f"[Face AI Startup Error] {exc}", file=sys.stderr)
        return 1
    if state == "already_running":
        return 0

    import uvicorn

    os.chdir(PROJECT_ROOT)
    print(f"[Face AI] Starting FastAPI Backend on http://{host}:{port} (reload={reload}) ...")
    try:
        uvicorn.run("backend.main:app", host=host, port=port, reload=reload)
        return 0
    except OSError as exc:
        win_code = getattr(exc, "winerror", None) or exc.errno
        if win_code in (10013, errno.EACCES, 10048, errno.EADDRINUSE):
            print(
                f"[Face AI Startup Error] Socket permission/address conflict on {host}:{port} ({exc}). "
                "Another process may be using this port or Windows reserved it.",
                file=sys.stderr,
            )
            return 1
        raise


def run_frontend(host: str, port: int, restart: bool = False) -> int:
    try:
        state = ensure_port_ready("frontend", host, port, restart=restart)
    except RuntimeError as exc:
        print(f"[Face AI Startup Error] {exc}", file=sys.stderr)
        return 1
    if state == "already_running":
        return 0

    os.chdir(PROJECT_ROOT)
    print(f"[Face AI] Starting Streamlit Frontend on http://{host}:{port} ...")
    cmd = [
        sys.executable,
        "-m",
        "streamlit",
        "run",
        str(PROJECT_ROOT / "frontend" / "app.py"),
        "--server.port",
        str(port),
        "--server.address",
        host,
    ]
    return subprocess.call(cmd, cwd=str(PROJECT_ROOT))


def main() -> int:
    parser = argparse.ArgumentParser(description="Face AI Attendance System Windows-safe launcher")
    parser.add_argument("service", choices=["backend", "frontend", "status"], help="Service to start or inspect")
    parser.add_argument("--host", default=None, help="Override host address")
    parser.add_argument("--port", type=int, default=None, help="Override port number")
    parser.add_argument("--reload", action="store_true", help="Enable Uvicorn auto-reload (backend only)")
    parser.add_argument("--restart", action="store_true", help="Stop an existing Face AI instance on this port before starting")
    args = parser.parse_args()

    if args.service == "status":
        b_ok = check_existing_service_health("backend", settings.BACKEND_HOST, settings.BACKEND_PORT)
        f_ok = check_existing_service_health("frontend", settings.FRONTEND_HOST, settings.FRONTEND_PORT)
        print(f"Backend  http://{settings.BACKEND_HOST}:{settings.BACKEND_PORT} -> {'RUNNING' if b_ok else 'STOPPED'} (PIDs: {find_listening_pids(settings.BACKEND_PORT)})")
        print(f"Frontend http://{settings.FRONTEND_HOST}:{settings.FRONTEND_PORT} -> {'RUNNING' if f_ok else 'STOPPED'} (PIDs: {find_listening_pids(settings.FRONTEND_PORT)})")
        return 0

    if args.service == "backend":
        return run_backend(
            host=args.host or settings.BACKEND_HOST,
            port=args.port or settings.BACKEND_PORT,
            reload=args.reload,
            restart=args.restart,
        )
    return run_frontend(
        host=args.host or settings.FRONTEND_HOST,
        port=args.port or settings.FRONTEND_PORT,
        restart=args.restart,
    )


if __name__ == "__main__":
    raise SystemExit(main())
