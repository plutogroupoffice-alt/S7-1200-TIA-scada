"""Central configuration, filesystem paths, and cross-platform font resolution."""

from __future__ import annotations

import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
REPO_ROOT = BASE_DIR.parent
DATA_DIR = Path(os.environ.get("PLUTO_DATA_DIR", str(BASE_DIR / "data")))
BACKUP_DIR = Path(os.environ.get("PLUTO_BACKUP_DIR", str(BASE_DIR / "backups")))
LOG_DIR = Path(os.environ.get("PLUTO_LOG_DIR", str(BASE_DIR / "logs")))
WEB_DIR = BASE_DIR / "web_ui"
PLC_VARS_CSV = REPO_ROOT / "MIXING_LINE_VARS.CSV"
HMI_ALARMS_CSV = REPO_ROOT / "HMI_ALARM_LIST.csv"

for _d in (DATA_DIR, BACKUP_DIR, LOG_DIR):
    _d.mkdir(parents=True, exist_ok=True)

DB_PATH = Path(os.environ.get("PLUTO_DB_PATH", str(DATA_DIR / "pluto_factory.db")))

# --------------------------------------------------------------------------- #
# Factory default PLC endpoint (the physical Kinco K606-24DR on the plant LAN).
# Used for first-run seeding and for the "ضبط كإفتراضي" restore action.
# --------------------------------------------------------------------------- #
DEFAULT_PLC_IP = os.environ.get("PLUTO_PLC_IP", "192.168.0.252")
DEFAULT_PLC_PORT = int(os.environ.get("PLUTO_PLC_PORT", "502"))
SECRET_KEY_FILE = DATA_DIR / ".pluto_secret"


# --------------------------------------------------------------------------- #
# Signing key at rest (2.2.0)
# --------------------------------------------------------------------------- #
# The key signs session tokens — it is NOT a password key. Passwords are stored as
# one-way scrypt hashes, so no secret on this machine can reconstruct them.
# Even so, a plaintext key next to the database is free for the taking: the key is now
# wrapped with the operating-system keystore (DPAPI on Windows, bound to the machine +
# user) and only the wrapped blob touches the disk.
SECRET_WRAPPED_FILE = DATA_DIR / ".pluto_secret.dpapi"
_SECRET_MAGIC = "PLUTO-DPAPI-v1:"


def _harden_secret_file(path: Path | None = None) -> None:
    """No world-readable secrets on a shared control-room PC."""
    try:
        os.chmod(path or SECRET_KEY_FILE, 0o600)
    except Exception:
        pass


def _dpapi_available() -> bool:
    return os.name == "nt"


def _dpapi_protect(plaintext: bytes) -> bytes:
    """CryptProtectData — decryptable only by the same Windows user on the same machine."""
    import ctypes
    from ctypes import wintypes

    class DATA_BLOB(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    def blob(data: bytes) -> tuple[DATA_BLOB, ctypes.Array]:
        buf = ctypes.create_string_buffer(data, len(data))
        return DATA_BLOB(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))), buf

    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    data_in, _keep_in = blob(plaintext)
    data_out = DATA_BLOB()
    ok = crypt32.CryptProtectData(
        ctypes.byref(data_in), None, None, None, None, 0, ctypes.byref(data_out)
    )
    if not ok:
        raise OSError("تعذّر تشفير المفتاح بمخزن نظام التشغيل (DPAPI)")
    try:
        return ctypes.string_at(data_out.pbData, data_out.cbData)
    finally:
        kernel32.LocalFree(data_out.pbData)


def _dpapi_unprotect(ciphertext: bytes) -> bytes:
    import ctypes
    from ctypes import wintypes

    class DATA_BLOB(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    def blob(data: bytes) -> tuple[DATA_BLOB, ctypes.Array]:
        buf = ctypes.create_string_buffer(data, len(data))
        return DATA_BLOB(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))), buf

    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    data_in, _keep_in = blob(ciphertext)
    data_out = DATA_BLOB()
    ok = crypt32.CryptUnprotectData(
        ctypes.byref(data_in), None, None, None, None, 0, ctypes.byref(data_out)
    )
    if not ok:
        raise OSError("تعذّر فك تغليف المفتاح — النسخة تخص مستخدماً أو جهازاً آخر")
    try:
        return ctypes.string_at(data_out.pbData, data_out.cbData)
    finally:
        kernel32.LocalFree(data_out.pbData)


def _read_wrapped_secret() -> str | None:
    if not SECRET_WRAPPED_FILE.exists():
        return None
    raw = SECRET_WRAPPED_FILE.read_text(encoding="utf-8").strip()
    if not raw.startswith(_SECRET_MAGIC):
        return None
    import base64

    blob = base64.urlsafe_b64decode(raw[len(_SECRET_MAGIC):] + "=" * (-len(raw[len(_SECRET_MAGIC):]) % 4))
    try:
        return _dpapi_unprotect(blob).decode("utf-8").strip()
    except OSError:
        return None


def _write_wrapped_secret(key: str) -> bool:
    if not _dpapi_available():
        return False
    import base64

    try:
        blob = _dpapi_protect(key.encode("utf-8"))
    except OSError:
        return False
    SECRET_WRAPPED_FILE.write_text(
        _SECRET_MAGIC + base64.urlsafe_b64encode(blob).rstrip(b"=").decode("ascii"), encoding="utf-8"
    )
    _harden_secret_file(SECRET_WRAPPED_FILE)
    return True


def get_secret_key() -> str:
    """Signing key resolution order: env → OS-keystore blob → plaintext file → new key.

    On Windows the key is wrapped with DPAPI (machine+user bound) and the plaintext file is
    deleted, so copying the data folder to another machine yields an unusable install
    rather than a forgeable one.
    """
    env_key = os.environ.get("PLUTO_SECRET_KEY")
    if env_key:
        return env_key

    wrapped = _read_wrapped_secret()
    if wrapped:
        return wrapped

    if SECRET_KEY_FILE.exists():
        _harden_secret_file()
        key = SECRET_KEY_FILE.read_text(encoding="utf-8").strip()
        # ترقية صامتة: غلّف المفتاح واحذف النص الصريح
        if key and _write_wrapped_secret(key):
            try:
                SECRET_KEY_FILE.unlink()
            except OSError:
                pass
        return key

    import secrets

    key = secrets.token_hex(32)
    if not _write_wrapped_secret(key):
        SECRET_KEY_FILE.write_text(key, encoding="utf-8")
        _harden_secret_file()
    return key


def secret_storage_label() -> str:
    """How the signing key is protected right now — surfaced in the security screen."""
    if os.environ.get("PLUTO_SECRET_KEY"):
        return "متغير بيئة PLUTO_SECRET_KEY (الأفضل للنشر الخدمي)"
    if _read_wrapped_secret():
        return "مغلّف بمخزن نظام التشغيل (DPAPI — مربوط بالجهاز والمستخدم)"
    if SECRET_KEY_FILE.exists():
        return "ملف نصي محلي بصلاحيات 0600 — يُنصح بتشغيل النظام على Windows لتفعيل DPAPI"
    return "غير مهيأ بعد"


def resolve_arabic_fonts() -> tuple[str | None, str | None]:
    """Locate regular and bold TrueType fonts supporting Arabic presentation forms on Windows or Linux."""
    candidates = [
        ("C:/Windows/Fonts/arial.ttf", "C:/Windows/Fonts/arialbd.ttf"),
        ("C:/Windows/Fonts/tahoma.ttf", "C:/Windows/Fonts/tahomabd.ttf"),
        ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
    ]
    for reg, bold in candidates:
        if Path(reg).exists():
            return reg, (bold if Path(bold).exists() else reg)
    return None, None
