# toolbox.spec
import re
import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_submodules
from app_info import APP_NAME

block_cipher = None

# registry.py loads tool modules dynamically through importlib.
tool_hidden = collect_submodules("tools")

hidden_imports = tool_hidden + [
    "PySide6.QtCore",
    "PySide6.QtGui",
    "PySide6.QtWidgets",
]

a = Analysis(
    ["main.py"],
    pathex=["."],
    binaries=[],
    datas=[
        ("tools/pixel_starfire/config", "tools/pixel_starfire/config"),
        ("icon", "icon"),
    ],
    hiddenimports=hidden_imports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "PySide6.Qt3DAnimation",
        "PySide6.Qt3DCore",
        "PySide6.Qt3DExtras",
        "PySide6.Qt3DInput",
        "PySide6.Qt3DRender",
        "PySide6.QtBluetooth",
        "PySide6.QtCharts",
        "PySide6.QtDataVisualization",
        "PySide6.QtDesigner",
        "PySide6.QtHelp",
        "PySide6.QtHttpServer",
        "PySide6.QtLocation",
        "PySide6.QtMultimedia",
        "PySide6.QtNfc",
        "PySide6.QtOpenGL",
        "PySide6.QtPdf",
        "PySide6.QtPositioning",
        "PySide6.QtQml",
        "PySide6.QtQuick",
        "PySide6.QtRemoteObjects",
        "PySide6.QtScxml",
        "PySide6.QtSensors",
        "PySide6.QtSerialBus",
        "PySide6.QtWebChannel",
        "PySide6.QtWebEngineCore",
        "PySide6.QtWebEngineQuick",
        "PySide6.QtWebEngineWidgets",
        "PySide6.QtWebSockets",
        "PySide6.QtWebView",
        "numpy.tests",
        "numpy.typing.tests",
        "cv2.tests",
        "pytest",
        "hypothesis",
    ],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

if sys.platform == "win32":
    # Qt uses the Windows ICU ABI. A same-named ICU from the build PATH can
    # shadow the system DLL after extraction and prevent QtWidgets loading.
    system_icu = {"icu.dll", "icuuc.dll", "icuin.dll"}
    icu_dirs = {
        Path(source).parent for name, source, _ in a.binaries if name.casefold() in system_icu
    }
    a.binaries = [
        (name, source, kind)
        for name, source, kind in a.binaries
        if name.casefold() not in system_icu
        and not (Path(source).parent in icu_dirs and re.fullmatch(r"icudt\d+\.dll", name.casefold()))
    ]

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.zipfiles,
    a.datas,
    [],
    name=APP_NAME,
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon="icon/icon.ico",
)
