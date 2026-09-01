# -*- mode: python ; coding: utf-8 -*-
"""
PyInstaller spec file for Sylva Python sidecar.
Bundles the Python engine with all dependencies into a self-contained executable.
Usage: pyinstaller engine/sylva_sidecar.spec
"""

import sys
from pathlib import Path

block_cipher = None

# Determine root and paths
ROOT = Path(sys.argv[0]).parent.parent
ENGINE_PATH = ROOT / "engine"
ONEFILE_BUNDLE = False  # Set to True for single-file bundle (slower startup but one file to distribute)

a = Analysis(
    [str(ENGINE_PATH / "engine" / "__main__.py")],
    pathex=[str(ENGINE_PATH)],
    binaries=[],
    datas=[],
    hiddenimports=[
        "engine",
        "engine.audio",
        "engine.asr",
        "engine.analysis",
        "engine.rephrase",
        "engine.pipeline",
        "engine.storage",
        "ctranslate2",
        "faster_whisper",
        "silero_vad",
        "llama_cpp",
        "sounddevice",
        "scipy.io",
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludedimports=[],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

if ONEFILE_BUNDLE:
    exe = EXE(
        pyz,
        a.scripts,
        a.binaries,
        a.zipfiles,
        a.datas,
        [],
        name="sylva-engine",
        debug=False,
        bootloader_ignore_signals=False,
        strip=False,
        upx=True,
        upx_exclude=[],
        runtime_tmpdir=None,
        console=False,
        disable_windowed_traceback=False,
        target_arch=None,
        codesign_identity=None,
        entitlements_file=None,
    )
else:
    exe = EXE(
        pyz,
        a.scripts,
        [],
        exclude_binaries=True,
        name="sylva-engine",
        debug=False,
        bootloader_ignore_signals=False,
        strip=False,
        upx=True,
        upx_exclude=[],
        runtime_tmpdir=None,
        console=False,
        disable_windowed_traceback=False,
        target_arch=None,
        codesign_identity=None,
        entitlements_file=None,
    )
    coll = COLLECT(
        exe,
        a.binaries,
        a.zipfiles,
        a.datas,
        strip=False,
        upx=True,
        upx_exclude=[],
        name="sylva-engine",
    )
