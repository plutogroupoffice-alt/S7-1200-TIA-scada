"""PLUTO SCADA — Professional Windows Runtime Control Center (entry point of PLUTO SCADA.exe).

Industrial desktop host for the local SCADA/MES server:
  * Data, backups, and logs live in ``%LOCALAPPDATA%\\PLUTO_SCADA`` so upgrades never
    touch factory records.
  * Single-instance Windows named mutex prevents two writers on the same SQLite DB.
  * Self-healing supervisor loop automatically restarts the server on unexpected crashes
    with exponential backoff and full crash tracing.
  * Secure local control-token file allows graceful ``--stop`` shutdown from the
    Windows installer/uninstaller or ``STOP_PLUTO_SCADA.bat`` before falling back to kill.
  * Modern dark industrial Control Station UI with live status cards, uptime, PID,
    DB size, LAN URL copy, embedded live log viewer, and System Tray integration
    (when ``pystray``/``Pillow`` are bundled, with graceful fallback).
  * Opens the operator UI in a clean dedicated Edge/Chrome ``--app`` window without
    browser first-run prompts or translation bars.
"""

from __future__ import annotations

import argparse
import ctypes
import json
import os
import secrets
import shutil
import socket
import subprocess
import sys
import threading
import time
import traceback
import urllib.request
import webbrowser
from pathlib import Path

APP_NAME = "Pluto Group SCADA System"
APP_TITLE_AR = "محطة تشغيل Pluto Group SCADA"
DEFAULT_PORT = 8095
CONTROL_TOKEN_FILE = "runtime_control.json"
STOP_FLAG_FILE = "runtime_stop.flag"
MAX_LOG_BYTES = 5 * 1024 * 1024  # 5 MB rotating log threshold
MAX_LOG_TAIL_LINES = 80


# --------------------------------------------------------------------------- #
# Frozen-build plumbing (must run BEFORE importing pluto_scada.*)
# --------------------------------------------------------------------------- #
def _prepare_runtime_environment() -> Path:
    """Point every writable path at %LOCALAPPDATA% and return that folder."""
    if getattr(sys, "frozen", False):
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        home = Path(base) / "PLUTO_SCADA"
        os.environ.setdefault("PLUTO_DATA_DIR", str(home / "data"))
        os.environ.setdefault("PLUTO_BACKUP_DIR", str(home / "backups"))
        os.environ.setdefault("PLUTO_LOG_DIR", str(home / "logs"))
        for var in ("PLUTO_DATA_DIR", "PLUTO_BACKUP_DIR", "PLUTO_LOG_DIR"):
            Path(os.environ[var]).mkdir(parents=True, exist_ok=True)
        return home
    return Path(__file__).resolve().parent


def _log_file_path() -> Path:
    log_dir = Path(os.environ.get("PLUTO_LOG_DIR", str(Path.cwd() / "logs")))
    log_dir.mkdir(parents=True, exist_ok=True)
    return log_dir / "desktop_launcher.log"


def _rotate_if_large(path: Path, max_bytes: int = MAX_LOG_BYTES) -> None:
    try:
        if path.exists() and path.stat().st_size > max_bytes:
            backup = path.with_suffix(path.suffix + ".1")
            if backup.exists():
                backup.unlink()
            path.rename(backup)
    except OSError:
        pass


def _trace(message: str) -> None:
    """Append a timestamped breadcrumb to desktop_launcher.log (with simple rotation)."""
    try:
        log_path = _log_file_path()
        _rotate_if_large(log_path)
        with open(log_path, "a", encoding="utf-8") as fh:
            fh.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')}  {message}\n")
    except OSError:
        pass


def _adopt_null_std_streams() -> None:
    """A windowed .exe starts with sys.stdout/stderr set to None.

    Libraries such as uvicorn call ``sys.stdout.isatty()`` while configuring logging.
    Provide a real UTF-8 file stream before importing the app.
    """
    if sys.stdout is not None and sys.stderr is not None:
        return
    log_dir = Path(os.environ.get("PLUTO_LOG_DIR", str(Path.cwd() / "logs")))
    try:
        log_dir.mkdir(parents=True, exist_ok=True)
        log_path = log_dir / "pluto_scada.log"
        _rotate_if_large(log_path)
        stream = open(log_path, "a", encoding="utf-8", buffering=1)
    except OSError:
        try:
            stream = open(os.devnull, "w", encoding="utf-8")
        except OSError:
            return
    if sys.stdout is None:
        sys.stdout = stream
    if sys.stderr is None:
        sys.stderr = stream


APP_HOME = _prepare_runtime_environment()
_adopt_null_std_streams()
_trace(f"launcher start — frozen={getattr(sys, 'frozen', False)} pid={os.getpid()} home={APP_HOME}")

from pluto_scada import __version__  # noqa: E402
from pluto_scada.config import DATA_DIR, DB_PATH, LOG_DIR  # noqa: E402

_trace(f"config loaded — version={__version__} db={DB_PATH} logs={LOG_DIR}")


# --------------------------------------------------------------------------- #
# Single-instance mutex & graceful stop protocol
# --------------------------------------------------------------------------- #
class _SingleInstanceMutex:
    """Windows named mutex to prevent concurrent launches from racing on SQLite."""

    def __init__(self, name: str) -> None:
        self._name = name
        self._handle = None
        self.already_running = False

    def acquire(self) -> bool:
        if os.name != "nt":
            return True
        try:
            kernel32 = ctypes.windll.kernel32
            self._handle = kernel32.CreateMutexW(None, False, self._name)
            last_err = kernel32.GetLastError()
            # ERROR_ALREADY_EXISTS == 183
            if last_err == 183:
                self.already_running = True
                return False
            return True
        except Exception:  # noqa: BLE001 — fall back to port probe
            return True

    def release(self) -> None:
        if os.name == "nt" and self._handle:
            try:
                ctypes.windll.kernel32.CloseHandle(self._handle)
            except Exception:  # noqa: BLE001
                pass
            self._handle = None


def _control_file_path() -> Path:
    return Path(DATA_DIR) / CONTROL_TOKEN_FILE


def _stop_flag_path() -> Path:
    return Path(DATA_DIR) / STOP_FLAG_FILE


def _write_control_metadata(port: int, pid: int, token: str) -> None:
    try:
        path = _control_file_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps({"port": port, "pid": pid, "token": token, "version": __version__}),
            encoding="utf-8",
        )
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
    except OSError:
        pass


def _clear_control_metadata() -> None:
    for p in (_control_file_path(), _stop_flag_path()):
        try:
            if p.exists():
                p.unlink()
        except OSError:
            pass


def _request_graceful_stop(timeout_s: float = 12.0) -> int:
    """Signal a running instance to exit cleanly (used by installer & STOP batch)."""
    ctrl_path = _control_file_path()
    stop_flag = _stop_flag_path()
    if not ctrl_path.exists():
        _trace("stop requested — no control metadata found")
        return 0
    try:
        meta = json.loads(ctrl_path.read_text(encoding="utf-8"))
        pid = int(meta.get("pid") or 0)
        token = str(meta.get("token") or "")
        stop_flag.write_text(token, encoding="utf-8")
        _trace(f"stop flag written for pid={pid}")
    except Exception as exc:  # noqa: BLE001
        _trace(f"stop request error: {exc!r}")
        return 1

    deadline = time.time() + timeout_s
    while time.time() < deadline:
        if not ctrl_path.exists():
            _trace("running instance exited cleanly")
            return 0
        time.sleep(0.25)
    _trace("graceful stop timed out")
    return 1


# --------------------------------------------------------------------------- #
# Network & UI window helpers
# --------------------------------------------------------------------------- #
def _is_port_open(port: int, host: str = "127.0.0.1") -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.4)
        return sock.connect_ex((host, port)) == 0


def _probe_health(url: str) -> dict | None:
    try:
        with urllib.request.urlopen(f"{url}/api/health", timeout=1.2) as resp:
            if resp.status != 200:
                return None
            data = json.loads(resp.read(2048).decode("utf-8", errors="replace"))
            if isinstance(data, dict) and data.get("status") == "ok":
                return data
            return None
    except Exception:  # noqa: BLE001
        return None


def _is_pluto(url: str) -> bool:
    return _probe_health(url) is not None


def _pick_port(preferred: int = DEFAULT_PORT) -> int:
    for port in (preferred, *range(preferred + 1, preferred + 25)):
        if not _is_port_open(port):
            return port
    return preferred


def _launch_app_window(url: str, *, kiosk: bool = False) -> None:
    """Open the SCADA UI in a clean dedicated Edge/Chrome app window."""
    if sys.platform.startswith("win"):
        candidates = [
            shutil.which("msedge"),
            r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
            r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
            shutil.which("chrome"),
            r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        ]
        for exe in candidates:
            if exe and os.path.exists(exe):
                flags = [
                    exe,
                    f"--app={url}",
                    "--no-first-run",
                    "--no-default-browser-check",
                    "--disable-features=TranslateUI",
                ]
                flags.append("--kiosk" if kiosk else "--start-maximized")
                try:
                    subprocess.Popen(flags)
                    return
                except OSError:
                    continue
    webbrowser.open(url)


def _log_crash(exc: BaseException) -> None:
    try:
        log_path = _log_file_path()
        _rotate_if_large(log_path)
        with open(log_path, "a", encoding="utf-8") as fh:
            fh.write(f"\n===== {time.strftime('%Y-%m-%d %H:%M:%S')} =====\n")
            fh.write("".join(traceback.format_exception(exc)))
    except OSError:
        pass


def _lan_urls(port: int) -> list[str]:
    try:
        from pluto_scada.services.network_service import lan_addresses

        return [row["url"] for row in lan_addresses(port)]
    except Exception:  # noqa: BLE001
        return []


def _format_uptime(seconds: float) -> str:
    total = max(0, int(seconds))
    days, rem = divmod(total, 86400)
    hours, rem = divmod(rem, 3600)
    minutes, secs = divmod(rem, 60)
    if days > 0:
        return f"{days}d {hours:02d}:{minutes:02d}:{secs:02d}"
    return f"{hours:02d}:{minutes:02d}:{secs:02d}"


def _format_db_size() -> str:
    try:
        if DB_PATH.exists():
            mb = DB_PATH.stat().st_size / (1024 * 1024)
            return f"{mb:.2f} MB"
        return "لم تُنشأ بعد"
    except OSError:
        return "غير متاح"


def _read_log_tail(max_lines: int = MAX_LOG_TAIL_LINES) -> str:
    chunks: list[str] = []
    for name in ("desktop_launcher.log", "pluto_scada.log"):
        path = Path(LOG_DIR) / name
        if not path.exists():
            continue
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as fh:
                lines = fh.readlines()
            tail = lines[-max_lines:]
            if tail:
                chunks.append(f"--- {name} ---\n" + "".join(tail))
        except OSError:
            continue
    return "\n".join(chunks) if chunks else "لا توجد سجلات بعد."


def _icon_candidates() -> list[Path]:
    bases: list[Path] = []
    bundle = getattr(sys, "_MEIPASS", None)
    if bundle:
        bases.append(Path(bundle))
    bases.append(Path(__file__).resolve().parent)
    out: list[Path] = []
    for base in bases:
        out += [
            base / "pluto_scada.ico",
            base / "packaging_win" / "pluto_scada.ico",
            base / "pluto_scada" / "web_ui" / "pluto-app-icon.png",
            base / "frontend" / "public" / "pluto-app-icon.png",
        ]
    return out


# --------------------------------------------------------------------------- #
# Supervised server runner (auto-restart on crash with backoff)
# --------------------------------------------------------------------------- #
class ScadaServer:
    def __init__(self, port: int, host: str = "0.0.0.0") -> None:
        self.port = port
        self.host = host
        self.url = f"http://127.0.0.1:{port}"
        self.lan_urls: list[str] = []
        self._server = None
        self._thread: threading.Thread | None = None
        self._stop_requested = threading.Event()
        self.ready = threading.Event()
        self.state = "STARTING"  # STARTING | RUNNING | RESTARTING | STOPPING | STOPPED | ERROR
        self.error: BaseException | None = None
        self.restarts = 0
        self.started_at = time.monotonic()
        self.last_health: dict | None = None
        self._control_token = secrets.token_urlsafe(24)

    def start(self) -> None:
        self._stop_requested.clear()
        self.state = "STARTING"
        _write_control_metadata(self.port, os.getpid(), self._control_token)
        self._thread = threading.Thread(target=self._supervise, name="pluto-supervisor", daemon=True)
        self._thread.start()
        threading.Thread(target=self._refresh_lan, name="pluto-lan", daemon=True).start()

    def _refresh_lan(self) -> None:
        self.lan_urls = _lan_urls(self.port)
        for url in self.lan_urls:
            _trace(f"LAN access URL: {url}")

    def _supervise(self) -> None:
        backoff = 2.0
        while not self._stop_requested.is_set():
            self.error = None
            self.ready.clear()
            try:
                _trace(f"starting uvicorn on {self.host}:{self.port} (restart={self.restarts})")
                import uvicorn

                from pluto_scada.main import app

                config = uvicorn.Config(
                    app,
                    host=self.host,
                    port=self.port,
                    log_level="warning",
                    access_log=False,
                    log_config=None if (sys.stdout is None or sys.stderr is None) else uvicorn.config.LOGGING_CONFIG,
                )
                self._server = uvicorn.Server(config)
                self.started_at = time.monotonic()
                self._server.run()
                self._server = None
                if self._stop_requested.is_set():
                    break
                # Unexpected exit without exception
                self.restarts += 1
                self.state = "RESTARTING"
                _trace(f"uvicorn exited unexpectedly; restarting in {backoff:.0f}s")
            except BaseException as exc:  # noqa: BLE001 — surfaced & retried
                self._server = None
                self.error = exc
                _log_crash(exc)
                if self._stop_requested.is_set():
                    break
                self.restarts += 1
                self.state = "ERROR"
                _trace(f"uvicorn crashed: {exc!r}; retrying in {backoff:.0f}s")
            # Sleep with stop responsiveness
            if self._stop_requested.wait(backoff):
                break
            backoff = min(30.0, backoff * 1.8)
            self.state = "RESTARTING"

        self.state = "STOPPED"
        _clear_control_metadata()
        _trace("supervisor stopped cleanly")

    def wait_ready(self, timeout: float = 90.0) -> bool:
        deadline = time.time() + timeout
        while time.time() < deadline and not self._stop_requested.is_set():
            health = _probe_health(self.url)
            if health is not None:
                self.last_health = health
                self.state = "RUNNING"
                self.error = None
                self.ready.set()
                return True
            time.sleep(0.25)
        return False

    def request_restart(self) -> None:
        """Ask the running uvicorn instance to recycle; the supervisor restarts it."""
        self.state = "RESTARTING"
        self.ready.clear()
        if self._server is not None:
            self._server.should_exit = True
        _trace("operator requested server restart")

    def should_external_stop(self) -> bool:
        flag = _stop_flag_path()
        if not flag.exists():
            return False
        try:
            return flag.read_text(encoding="utf-8").strip() == self._control_token
        except OSError:
            return False

    def stop(self) -> None:
        self.state = "STOPPING"
        self._stop_requested.set()
        if self._server is not None:
            self._server.should_exit = True
        if self._thread is not None:
            self._thread.join(timeout=8)
        _clear_control_metadata()


# --------------------------------------------------------------------------- #
# Optional System Tray integration (pystray + Pillow)
# --------------------------------------------------------------------------- #
def _try_create_tray(callbacks: dict[str, object]):
    try:
        import pystray
        from PIL import Image
    except Exception:  # noqa: BLE001 — tray is an optional enhancement
        return None

    img = None
    for cand in _icon_candidates():
        try:
            if cand.exists():
                img = Image.open(cand).convert("RGBA")
                break
        except Exception:  # noqa: BLE001
            continue
    if img is None:
        img = Image.new("RGBA", (64, 64), (2, 48, 71, 255))

    menu = pystray.Menu(
        pystray.MenuItem("فتح واجهة التشغيل", callbacks["open_ui"], default=True),
        pystray.MenuItem("إظهار لوحة المحطة", callbacks["show_panel"]),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("نسخ رابط الشبكة", callbacks["copy_lan"]),
        pystray.MenuItem("فتح مجلد البيانات", callbacks["open_data"]),
        pystray.MenuItem("إعادة تشغيل الخادم", callbacks["restart_server"]),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("إيقاف النظام الآمن", callbacks["quit_app"]),
    )
    icon = pystray.Icon("pluto_scada_runtime", img, f"{APP_NAME} v{__version__}", menu)
    return icon


# --------------------------------------------------------------------------- #
# Industrial Dark Control Station UI
# --------------------------------------------------------------------------- #
def _run_control_panel(server: ScadaServer, *, kiosk: bool = False, start_minimized: bool = False) -> None:
    import tkinter as tk
    from tkinter import messagebox, scrolledtext

    BG = "#070F18"
    PANEL = "#0E1A28"
    CARD = "#112236"
    BORDER = "#1F364E"
    AMBER = "#FFB703"
    GREEN = "#10B981"
    RED = "#F43F5E"
    TEXT = "#E2E8F0"
    MUTED = "#8FA3B8"

    root = tk.Tk()
    root.title(f"{APP_TITLE_AR} — v{__version__}")
    root.geometry("680x500")
    root.minsize(640, 460)
    root.configure(bg=BG)

    for candidate in _icon_candidates():
        try:
            if not candidate.exists():
                continue
            if candidate.suffix.lower() == ".ico":
                root.iconbitmap(default=str(candidate))
            else:
                root.iconphoto(True, tk.PhotoImage(file=str(candidate)))
            break
        except Exception:  # noqa: BLE001
            continue

    tray_icon_holder: list[object | None] = [None]
    exiting = False

    # ---- Header ----
    header = tk.Frame(root, bg=PANEL, highlightthickness=1, highlightbackground=BORDER)
    header.pack(fill="x", padx=14, pady=(14, 8))

    title_box = tk.Frame(header, bg=PANEL)
    title_box.pack(side="right", padx=14, pady=10)
    tk.Label(
        title_box, text="PLUTO GROUP", font=("Segoe UI", 16, "bold"), fg=AMBER, bg=PANEL, anchor="e"
    ).pack(anchor="e")
    tk.Label(
        title_box,
        text=f"SCADA Runtime Control Center  •  الإصدار {__version__}",
        font=("Segoe UI", 9),
        fg=MUTED,
        bg=PANEL,
        anchor="e",
    ).pack(anchor="e")

    status_pill = tk.Label(
        header,
        text="●  جارٍ البدء…",
        font=("Segoe UI", 10, "bold"),
        fg="#07131F",
        bg=AMBER,
        padx=14,
        pady=6,
    )
    status_pill.pack(side="left", padx=14, pady=14)

    # ---- Status Cards ----
    cards_row = tk.Frame(root, bg=BG)
    cards_row.pack(fill="x", padx=14, pady=4)
    for col in range(3):
        cards_row.columnconfigure(col, weight=1, uniform="cards")

    def make_card(col: int, caption: str, initial: str) -> tk.Label:
        frame = tk.Frame(cards_row, bg=CARD, highlightthickness=1, highlightbackground=BORDER)
        frame.grid(row=0, column=col, sticky="nsew", padx=4, pady=2)
        tk.Label(frame, text=caption, font=("Segoe UI", 8), fg=MUTED, bg=CARD).pack(anchor="e", padx=10, pady=(8, 0))
        val = tk.Label(frame, text=initial, font=("Consolas", 11, "bold"), fg=TEXT, bg=CARD)
        val.pack(anchor="e", padx=10, pady=(2, 8))
        return val

    uptime_val = make_card(2, "مدة التشغيل", "00:00:00")
    db_val = make_card(1, "قاعدة البيانات", _format_db_size())
    proc_val = make_card(0, "PID / إعادة تشغيل", f"{os.getpid()} / 0")

    # ---- Network Access Panel ----
    net_box = tk.Frame(root, bg=CARD, highlightthickness=1, highlightbackground=BORDER)
    net_box.pack(fill="x", padx=18, pady=(8, 6))

    local_var = tk.StringVar(value=server.url)
    lan_var = tk.StringVar(value="جارٍ اكتشاف عناوين الشبكة المحلية…")

    def copy_to_clip(value: str, label: str) -> None:
        if not value or value.startswith("جارٍ") or value.startswith("غير"):
            return
        try:
            root.clipboard_clear()
            root.clipboard_append(value)
            root.update_idletasks()
            status_hint.configure(text=f"تم نسخ {label}: {value}", fg=GREEN)
        except Exception:  # noqa: BLE001
            pass

    row_local = tk.Frame(net_box, bg=CARD)
    row_local.pack(fill="x", padx=10, pady=(8, 3))
    tk.Label(row_local, text="عنوان هذا الجهاز:", font=("Segoe UI", 9, "bold"), fg=MUTED, bg=CARD).pack(side="right")
    tk.Label(row_local, textvariable=local_var, font=("Consolas", 9, "bold"), fg=TEXT, bg=CARD).pack(side="right", padx=8)
    tk.Button(
        row_local, text="نسخ", command=lambda: copy_to_clip(local_var.get(), "الرابط المحلي"),
        font=("Segoe UI", 8), bg=BORDER, fg=TEXT, relief="flat", padx=8, pady=1, cursor="hand2",
    ).pack(side="left")

    row_lan = tk.Frame(net_box, bg=CARD)
    row_lan.pack(fill="x", padx=10, pady=(3, 8))
    tk.Label(row_lan, text="الشبكة المحلية (LAN):", font=("Segoe UI", 9, "bold"), fg=MUTED, bg=CARD).pack(side="right")
    tk.Label(row_lan, textvariable=lan_var, font=("Consolas", 9), fg=AMBER, bg=CARD).pack(side="right", padx=8)
    tk.Button(
        row_lan, text="نسخ", command=lambda: copy_to_clip(lan_var.get(), "رابط الشبكة"),
        font=("Segoe UI", 8), bg=BORDER, fg=TEXT, relief="flat", padx=8, pady=1, cursor="hand2",
    ).pack(side="left")

    # ---- Action Buttons ----
    btns = tk.Frame(root, bg=BG)
    btns.pack(fill="x", padx=18, pady=6)

    def open_ui(*_args) -> None:
        _launch_app_window(server.url, kiosk=kiosk)

    def open_data(*_args) -> None:
        folder = Path(os.environ.get("PLUTO_DATA_DIR", str(APP_HOME)))
        try:
            os.startfile(str(folder))  # type: ignore[attr-defined]
        except Exception:  # noqa: BLE001
            messagebox.showinfo(APP_NAME, f"مجلد البيانات:\n{folder}")

    def open_logs(*_args) -> None:
        folder = Path(os.environ.get("PLUTO_LOG_DIR", str(LOG_DIR)))
        try:
            os.startfile(str(folder))  # type: ignore[attr-defined]
        except Exception:  # noqa: BLE001
            messagebox.showinfo(APP_NAME, f"مجلد السجلات:\n{folder}")

    def restart_server(*_args) -> None:
        status_hint.configure(text="جارٍ إعادة تشغيل الخادم…", fg=AMBER)
        open_btn.configure(state="disabled")
        server.request_restart()

    def show_panel(*_args) -> None:
        root.after(0, lambda: (root.deiconify(), root.lift(), root.focus_force()))

    def hide_to_tray() -> None:
        if tray_icon_holder[0] is not None:
            root.withdraw()
        else:
            root.iconify()

    def quit_app(*_args) -> None:
        nonlocal exiting
        if exiting:
            return
        exiting = True
        status_pill.configure(text="●  جارٍ الإيقاف الآمن…", bg=AMBER, fg="#07131F")
        status_hint.configure(text="جارٍ إغلاق الاتصالات وحفظ قاعدة البيانات بأمان…", fg=AMBER)
        root.update_idletasks()
        server.stop()
        tray = tray_icon_holder[0]
        if tray is not None:
            try:
                tray.stop()  # type: ignore[attr-defined]
            except Exception:  # noqa: BLE001
                pass
        root.destroy()

    def on_window_close() -> None:
        if tray_icon_holder[0] is not None:
            hide_to_tray()
            status_hint.configure(text="النظام مستمر في الخلفية بجانب الساعة.", fg=MUTED)
        else:
            if messagebox.askyesno(APP_NAME, "إغلاق هذه النافذة سيُوقف خادم الإسكادا.\nهل تريد الإيقاف الآمن الآن؟"):
                quit_app()

    open_btn = tk.Button(
        btns, text="فتح واجهة التشغيل", command=open_ui, state="disabled",
        font=("Segoe UI", 10, "bold"), bg=AMBER, fg="#07131F",
        activebackground="#e09e00", relief="flat", padx=16, pady=7, cursor="hand2",
    )
    open_btn.pack(side="right", padx=(6, 0))

    tk.Button(
        btns, text="إعادة تشغيل الخادم", command=restart_server,
        font=("Segoe UI", 9), bg=CARD, fg=TEXT,
        activebackground=BORDER, relief="flat", padx=12, pady=7, cursor="hand2",
    ).pack(side="right", padx=6)

    tk.Button(
        btns, text="مجلد البيانات", command=open_data,
        font=("Segoe UI", 9), bg=CARD, fg=TEXT,
        activebackground=BORDER, relief="flat", padx=12, pady=7, cursor="hand2",
    ).pack(side="right", padx=6)

    tk.Button(
        btns, text="إيقاف آمن", command=quit_app,
        font=("Segoe UI", 9, "bold"), bg="#3B1520", fg="#FDA4AF",
        activebackground="#591C2E", relief="flat", padx=12, pady=7, cursor="hand2",
    ).pack(side="left")

    # ---- Embedded Log Viewer ----
    log_header = tk.Frame(root, bg=BG)
    log_header.pack(fill="x", padx=18, pady=(8, 2))
    tk.Label(log_header, text="سجل المحطة المباشر (Logs)", font=("Segoe UI", 9, "bold"), fg=MUTED, bg=BG).pack(side="right")
    tk.Button(
        log_header, text="فتح مجلد السجلات", command=open_logs,
        font=("Segoe UI", 8), bg=PANEL, fg=MUTED, relief="flat", padx=8, pady=1, cursor="hand2",
    ).pack(side="left")

    log_box = scrolledtext.ScrolledText(
        root, height=8, bg="#050B12", fg="#9FB3C8", insertbackground=TEXT,
        font=("Consolas", 8), relief="flat", highlightthickness=1, highlightbackground=BORDER,
        state="disabled", wrap="none",
    )
    log_box.pack(fill="both", expand=True, padx=18, pady=(0, 6))

    def refresh_logs() -> None:
        text = _read_log_tail()
        log_box.configure(state="normal")
        log_box.delete("1.0", "end")
        log_box.insert("1.0", text)
        log_box.see("end")
        log_box.configure(state="disabled")

    # ---- Footer Status Line ----
    footer = tk.Frame(root, bg=PANEL, highlightthickness=1, highlightbackground=BORDER)
    footer.pack(fill="x", side="bottom")
    status_hint = tk.Label(
        footer, text=f"قاعدة البيانات: {DB_PATH}", font=("Consolas", 8), fg=MUTED, bg=PANEL, anchor="w"
    )
    status_hint.pack(fill="x", padx=12, pady=5)

    # ---- Periodic Health Monitor ----
    last_log_refresh = 0.0
    health_busy = False

    def async_health_probe() -> None:
        nonlocal health_busy
        try:
            health = _probe_health(server.url)
            server.last_health = health
            if health is not None and server.state in ("STARTING", "RESTARTING", "ERROR"):
                server.state = "RUNNING"
                server.error = None
                server.ready.set()
        finally:
            health_busy = False

    def poll() -> None:
        nonlocal last_log_refresh, health_busy
        if exiting:
            return
        if server.should_external_stop():
            _trace("external graceful stop signal received")
            quit_app()
            return

        if not health_busy:
            health_busy = True
            threading.Thread(target=async_health_probe, daemon=True).start()

        uptime_val.configure(text=_format_uptime(time.monotonic() - server.started_at))
        db_val.configure(text=_format_db_size())
        proc_val.configure(text=f"{os.getpid()} / {server.restarts}")
        if server.lan_urls:
            lan_var.set(server.lan_urls[0])
        else:
            lan_var.set(f"غير متاح (محلي فقط: {server.host})")

        if server.state == "RUNNING" and server.last_health is not None:
            status_pill.configure(text="●  النظام يعمل", bg=GREEN, fg="#042117")
            open_btn.configure(state="normal")
        elif server.state == "ERROR":
            status_pill.configure(text="●  إعادة محاولة…", bg=RED, fg="#FFFFFF")
            open_btn.configure(state="disabled")
            if server.error is not None:
                status_hint.configure(text=f"خطأ: {str(server.error)[:110]}", fg=RED)
        elif server.state == "RESTARTING":
            status_pill.configure(text="●  إعادة تشغيل…", bg=AMBER, fg="#07131F")
            open_btn.configure(state="disabled")
        else:
            status_pill.configure(text="●  جارٍ البدء…", bg=AMBER, fg="#07131F")

        now_m = time.monotonic()
        if now_m - last_log_refresh > 3.0:
            last_log_refresh = now_m
            refresh_logs()

        root.after(1000, poll)

    # Optional system tray
    tray = _try_create_tray(
        {
            "open_ui": lambda _icon, _item: root.after(0, open_ui),
            "show_panel": lambda _icon, _item: show_panel(),
            "copy_lan": lambda _icon, _item: root.after(
                0, lambda: copy_to_clip(server.lan_urls[0] if server.lan_urls else server.url, "الرابط")
            ),
            "open_data": lambda _icon, _item: root.after(0, open_data),
            "restart_server": lambda _icon, _item: root.after(0, restart_server),
            "quit_app": lambda _icon, _item: root.after(0, quit_app),
        }
    )
    if tray is not None:
        tray_icon_holder[0] = tray
        threading.Thread(target=tray.run, name="pluto-tray", daemon=True).start()  # type: ignore[attr-defined]
        _trace("system tray icon started")

    root.protocol("WM_DELETE_WINDOW", on_window_close)
    if start_minimized and tray is not None:
        root.withdraw()

    refresh_logs()
    server.start()

    def bootstrap() -> None:
        if server.wait_ready():
            root.after(0, lambda: _launch_app_window(server.url, kiosk=kiosk))

    threading.Thread(target=bootstrap, daemon=True).start()
    root.after(400, poll)
    root.mainloop()


# --------------------------------------------------------------------------- #
# Entry point
# --------------------------------------------------------------------------- #
def main() -> int:
    parser = argparse.ArgumentParser(description=f"{APP_NAME} runtime launcher")
    parser.add_argument(
        "--host",
        default=os.environ.get("PLUTO_HOST", "0.0.0.0"),
        help="0.0.0.0 = LAN accessible · 127.0.0.1 = local machine only",
    )
    parser.add_argument("--no-lan", action="store_true", help="Bind to 127.0.0.1 only")
    parser.add_argument("--port", type=int, default=int(os.environ.get("PLUTO_PORT", DEFAULT_PORT)))
    parser.add_argument("--no-window", action="store_true", help="Run headless (service/CI mode)")
    parser.add_argument("--open-browser", action="store_true", help="Open the UI then keep serving")
    parser.add_argument("--kiosk", action="store_true", help="Open operator UI in fullscreen kiosk mode")
    parser.add_argument("--minimized", action="store_true", help="Start Control Center minimized to tray")
    parser.add_argument("--stop", action="store_true", help="Request graceful shutdown of the running instance")
    args = parser.parse_args()

    if args.stop:
        return _request_graceful_stop()

    if args.no_lan:
        args.host = "127.0.0.1"

    probe = f"http://127.0.0.1:{args.port}"
    mutex = _SingleInstanceMutex(f"Local\\PlutoGroupScadaRuntime_{args.port}")
    if not mutex.acquire():
        if _is_port_open(args.port) and _is_pluto(probe):
            _trace("existing instance detected via mutex — focusing UI")
            if not args.no_window:
                _launch_app_window(probe, kiosk=args.kiosk)
            return 0

    try:
        # Also guard when another copy is listening on the requested port without mutex.
        if _is_port_open(args.port) and _is_pluto(probe):
            _trace("existing instance detected via port probe — focusing UI")
            if not args.no_window:
                _launch_app_window(probe, kiosk=args.kiosk)
            return 0

        if args.no_window:
            _trace("no-window mode requested")
            import uvicorn

            token = secrets.token_urlsafe(24)
            _write_control_metadata(args.port, os.getpid(), token)
            if args.open_browser:
                threading.Thread(
                    target=lambda: (time.sleep(2.0), _launch_app_window(probe, kiosk=args.kiosk)),
                    daemon=True,
                ).start()
            try:
                uvicorn.run(
                    "pluto_scada.main:app",
                    host=args.host,
                    port=args.port,
                    log_level="info",
                    log_config=None if (sys.stdout is None or sys.stderr is None) else uvicorn.config.LOGGING_CONFIG,
                )
            finally:
                _clear_control_metadata()
            return 0

        port = args.port if not _is_port_open(args.port) else _pick_port(args.port)
        server = ScadaServer(port, host=args.host)
        try:
            _run_control_panel(server, kiosk=args.kiosk, start_minimized=args.minimized)
        except Exception as exc:  # noqa: BLE001 — headless fallback if tkinter fails
            _log_crash(exc)
            server = ScadaServer(port, host=args.host)
            server.start()
            server.wait_ready()
            _launch_app_window(server.url, kiosk=args.kiosk)
            while not server.should_external_stop():
                time.sleep(1.0)
            server.stop()
        return 0
    finally:
        mutex.release()


if __name__ == "__main__":
    try:
        sys.exit(main())
    except BaseException as _exc:  # noqa: BLE001 — never die silently on a plant PC
        _log_crash(_exc)
        _trace(f"FATAL: {_exc!r}")
        raise
