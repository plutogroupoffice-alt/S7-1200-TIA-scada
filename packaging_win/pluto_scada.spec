# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for the PLUTO SCADA Windows desktop build.

Produces ``dist/PLUTO SCADA/PLUTO SCADA.exe`` — a windowed application that
starts the plant server locally, opens the workstation UI and keeps the factory
database in ``%LOCALAPPDATA%\\PLUTO_SCADA``.
"""

import os
from pathlib import Path

from PyInstaller.utils.hooks import collect_all, collect_data_files

# PyInstaller resolves every path in a spec relative to the spec file, so anchor
# everything to the repository root explicitly.
ROOT = Path(SPECPATH).resolve().parent  # noqa: F821  (SPECPATH is injected by PyInstaller)
if not (ROOT / "pluto_scada").is_dir():  # SPECPATH may be the spec file itself
    ROOT = ROOT.parent

datas = [
    (str(ROOT / "plc" / "current" / "mapping" / "IO.csv"), "plc/current/mapping"),
    (str(ROOT / "pluto_scada" / "web_ui"), "pluto_scada/web_ui"),
    (str(ROOT / "MIXING_LINE_VARS.CSV"), "."),
    (str(ROOT / "HMI_ALARM_LIST.csv"), "."),
    (str(ROOT / "HMI_EVENT_LIST.csv"), "."),
]
# بيانات المصنع الجاهزة (سنة كاملة) تُشحن داخل الحزمة نفسها، فيجدها التطبيق لحظة التثبيت.
# يبنيها scripts/build_demo_seed.py في CI قبل هذه الخطوة.
_SEED_DIR = ROOT / "pluto_scada" / "db" / "seed"
if (_SEED_DIR / "demo_year.db").is_file():
    datas.append((str(_SEED_DIR), "pluto_scada/db/seed"))
else:
    print("WARNING: demo_year.db not found — the installer will seed on first run instead")

binaries = []
hiddenimports = [
    "uvicorn.logging",
    "uvicorn.loops.auto",
    "uvicorn.loops.asyncio",
    "uvicorn.protocols.http.auto",
    "uvicorn.protocols.http.h11_impl",
    "uvicorn.protocols.websockets.auto",
    "uvicorn.lifespan.on",
    "uvicorn.lifespan.off",
    "tkinter",
    "tkinter.ttk",
    "tkinter.messagebox",
]

# Third-party packages that ship data files or import modules dynamically.
for _pkg in ("snap7", "uvicorn", "pymodbus", "arabic_reshaper", "bidi", "reportlab", "openpyxl"):
    _d, _b, _h = collect_all(_pkg)
    datas += _d
    binaries += _b
    hiddenimports += _h

# Optional desktop System Tray enhancement (graceful fallback if unavailable).
for _opt in ("pystray", "PIL"):
    try:
        _d, _b, _h = collect_all(_opt)
        datas += _d
        binaries += _b
        hiddenimports += _h
    except Exception:
        pass

# Reportlab relies on its own font/data folders; keep them explicit.
datas += collect_data_files("reportlab", include_py_files=False)

a = Analysis(
    [str(ROOT / "desktop_launcher.py")],
    pathex=[],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["pytest", "matplotlib", "pandas", "scipy", "IPython", "notebook"],
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="PLUTO SCADA",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=str(ROOT / "packaging_win" / "pluto_scada.ico"),  # PLUTO GROUP mark — tools/make_app_icon.py
    version=str(ROOT / "packaging_win" / "version_info.txt"),
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="PLUTO SCADA",
)
