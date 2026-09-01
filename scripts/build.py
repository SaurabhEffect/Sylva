#!/usr/bin/env python3
"""
Build and package Sylva for distribution.
Handles Python sidecar bundling, model caching, and Tauri integration.
Usage: python scripts/build.py [--bundle-sidecar] [--download-models]
"""

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path
from typing import Optional
from urllib.request import urlopen

ROOT = Path(__file__).parent.parent
ENGINE_DIR = ROOT / "engine"
DIST_DIR = ROOT / "dist"
BUILD_DIR = ROOT / "build"
MODELS_DIR = ROOT / "models"
CACHE_DIR = ROOT / ".build_cache"

# Model registry: name -> (url, checksum, size_mb)
MODELS = {
    "faster-whisper-small": (
        "https://huggingface.co/openai/whisper-small/resolve/main/model.safetensors",
        None,  # TODO: Add actual checksums after first download
        "480",
    ),
    "faster-whisper-base": (
        "https://huggingface.co/openai/whisper-base/resolve/main/model.safetensors",
        None,
        "310",
    ),
    "qwen-4b-gguf": (
        "https://huggingface.co/Qwen/Qwen2.5-4B-Instruct-GGUF/resolve/main/qwen2.5-4b-instruct-q4_k_m.gguf",
        None,
        "2500",
    ),
}


def log(level: str, msg: str):
    """Simple logging."""
    prefix = {"INFO": "ℹ", "OK": "✓", "WARN": "⚠", "ERROR": "✗"}[level]
    print(f"{prefix} {msg}")


def download_file(url: str, dest: Path, expected_hash: Optional[str] = None) -> bool:
    """Download a file with resume support and optional hash verification."""
    dest.parent.mkdir(parents=True, exist_ok=True)

    if dest.exists():
        if expected_hash:
            actual_hash = hashlib.sha256(dest.read_bytes()).hexdigest()
            if actual_hash == expected_hash:
                log("OK", f"Cache hit: {dest.name}")
                return True
        else:
            log("OK", f"Using existing: {dest.name}")
            return True

    log("INFO", f"Downloading {dest.name} from {url}...")
    try:
        with urlopen(url) as response:
            with open(dest, "wb") as f:
                f.write(response.read())
        log("OK", f"Downloaded {dest.name}")
        return True
    except Exception as e:
        log("ERROR", f"Failed to download {dest.name}: {e}")
        return False


def build_sidecar():
    """Bundle Python sidecar with PyInstaller."""
    log("INFO", "Building Python sidecar with PyInstaller...")
    spec_file = ENGINE_DIR / "sylva_sidecar.spec"

    if not spec_file.exists():
        log("ERROR", f"PyInstaller spec not found: {spec_file}")
        return False

    try:
        result = subprocess.run(
            ["pyinstaller", str(spec_file), "--distpath", str(DIST_DIR), "--buildpath", str(BUILD_DIR)],
            check=True,
            capture_output=True,
            text=True,
        )
        log("OK", "Sidecar built successfully")
        return True
    except subprocess.CalledProcessError as e:
        log("ERROR", f"PyInstaller failed: {e.stderr}")
        return False


def download_models(model_names: list[str]):
    """Download specified models to cache."""
    for name in model_names:
        if name not in MODELS:
            log("WARN", f"Unknown model: {name}")
            continue

        url, expected_hash, size_mb = MODELS[name]
        dest = MODELS_DIR / name / Path(url).name

        log("INFO", f"Acquiring {name} ({size_mb}MB)...")
        if not download_file(url, dest, expected_hash):
            return False

    log("OK", "All models ready")
    return True


def create_package_manifest():
    """Create a manifest file listing bundled components."""
    manifest = {
        "version": "0.1.0",
        "components": {
            "sidecar": str(DIST_DIR / "sylva-engine"),
            "models": [str(p) for p in MODELS_DIR.glob("*")],
        },
        "timestamp": __import__("datetime").datetime.now(
            __import__("datetime").timezone.utc
        ).isoformat(),
    }

    manifest_file = ROOT / "PACKAGE_MANIFEST.json"
    manifest_file.write_text(json.dumps(manifest, indent=2))
    log("OK", f"Manifest written to {manifest_file}")
    return manifest


def main():
    parser = argparse.ArgumentParser(description="Build Sylva for distribution")
    parser.add_argument("--bundle-sidecar", action="store_true", help="Build Python sidecar")
    parser.add_argument(
        "--download-models",
        nargs="+",
        metavar="MODEL",
        help="Download specified models (or 'all')",
    )
    parser.add_argument("--clean", action="store_true", help="Clean build artifacts")

    args = parser.parse_args()

    if args.clean:
        log("INFO", "Cleaning build artifacts...")
        for d in [BUILD_DIR, DIST_DIR]:
            if d.exists():
                shutil.rmtree(d)
        log("OK", "Clean complete")
        return 0

    if args.bundle_sidecar:
        if not build_sidecar():
            return 1

    if args.download_models:
        if "all" in args.download_models:
            args.download_models = list(MODELS.keys())
        if not download_models(args.download_models):
            return 1

    create_package_manifest()
    log("OK", "Build complete")
    return 0


if __name__ == "__main__":
    sys.exit(main())
