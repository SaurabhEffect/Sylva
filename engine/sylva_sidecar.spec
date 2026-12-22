# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller recipe for the Sylva engine: one folder (not one file) holding a console program called sylva-engine.

    python scripts/build.py engine        # runs this recipe and then starts the result to check it

Why a folder: a single-file build unpacks itself into a temporary folder on every start (slow, and it needs the
disk space twice); a folder starts at once and the installer can include it as it is.
Why a console program: the desktop app talks to the engine over standard input and output. A "windowed" program
has neither on Windows. The app starts it with its window hidden.

The optional rephrasing runtime (llama.cpp) is left out on purpose: it is large, weak at Hindi and not meant for
4 GB computers. Set SYLVA_BUNDLE_LLM=1 to include it.
"""

import os
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs

SPEC_DIR = Path(SPECPATH)  # noqa: F821  (SPECPATH is provided by PyInstaller; it is the folder of this file)
BUNDLE_LLM = os.environ.get("SYLVA_BUNDLE_LLM") == "1"

PACKAGE_DIR = SPEC_DIR / "engine"


def engine_modules():
    """Every module of the engine package, found by reading the folder.

    (collect_submodules("engine") would import the package to list it, and when the build is started from the
    repository root it finds the outer folder called "engine" first and lists names like engine.engine.config.)
    """
    names = []
    for path in sorted(PACKAGE_DIR.rglob("*.py")):
        parts = ("engine",) + path.relative_to(PACKAGE_DIR).with_suffix("").parts
        names.append(".".join(parts[:-1] if parts[-1] == "__init__" else parts))
    return names


datas = [(str(PACKAGE_DIR / "storage" / "schema.sql"), "engine/storage")]
binaries = []
hiddenimports = engine_modules()

# Packages that load files or libraries PyInstaller cannot see by reading the code.
for package in ("faster_whisper", "ctranslate2", "av", "onnxruntime", "sounddevice", "_sounddevice_data"):
    try:
        datas += collect_data_files(package)
        binaries += collect_dynamic_libs(package)
        hiddenimports += [package] if "." not in package and not package.startswith("_") else []
    except Exception:  # noqa: BLE001 - not installed in this build environment: the app then reports it as missing
        pass

# Things that are only found because they happen to be installed next to the engine when it is built.
excludes = ["tkinter", "matplotlib", "IPython", "pytest", "_pytest", "PIL", "scipy", "pandas", "mypy", "mypy_extensions", "black", "ruff"]
if BUNDLE_LLM:
    try:
        datas += collect_data_files("llama_cpp")
        binaries += collect_dynamic_libs("llama_cpp")
        hiddenimports += ["llama_cpp"]
    except Exception:  # noqa: BLE001
        pass
else:
    excludes.append("llama_cpp")

a = Analysis(  # noqa: F821
    [str(SPEC_DIR / "sylva_engine_entry.py")],
    pathex=[str(SPEC_DIR)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
)
pyz = PYZ(a.pure)  # noqa: F821

exe = EXE(  # noqa: F821
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="sylva-engine",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,  # UPX can corrupt CTranslate2 and PyAV libraries, and antivirus programs dislike packed files
    console=True,
    disable_windowed_traceback=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
coll = COLLECT(  # noqa: F821
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="sylva-engine",
)
