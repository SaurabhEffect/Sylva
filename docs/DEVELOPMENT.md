# Development

## Prerequisites

Install Python 3.11 or later and stable Rust. Build on the target operating system.

- **Windows** requires WebView2 and Visual Studio Build Tools with Desktop development with C++.
- **macOS** requires the Xcode command line tools.
- **Debian or Ubuntu** needs the following packages.

```sh
sudo apt-get install build-essential pkg-config libwebkit2gtk-4.1-dev libgtk-3-dev libayatana-appindicator3-dev \
  librsvg2-dev libsoup-3.0-dev libjavascriptcoregtk-4.1-dev libxdo-dev libssl-dev libportaudio2 patchelf
```

Follow the [source setup](../README.md#from-source) for the virtual environment and Tauri CLI. Run the commands below from the repository root with the environment active.

## Engine and window

The [engine extras](../engine/pyproject.toml) are grouped by feature. `asr` installs faster-whisper and PyAV for formats such as MP3 and M4A. `audio` installs sounddevice for microphone capture. Linux also needs PortAudio. Optional local rewriting uses `llm`.

```sh
python -m engine --self-check
python scripts/build.py check --dev
```

The shell looks for `SYLVA_ENGINE`, the bundled sidecar, `SYLVA_PYTHON`, the repository’s `.venv`, then system Python. Set `SYLVA_DATA_ROOT` to an empty folder to isolate development recordings.

The window loads [src-ui](../src-ui/) directly. Keep JavaScript and styles local. Render text with DOM methods. Document any new engine command in the [protocol](PROTOCOL.md) and cover it in [IPC tests](../tests/test_ipc.py).

## Tests

```sh
python -m pip install -e "engine[asr,audio,dev,ui]"
python -m playwright install chromium
python run_tests.py --quick
python run_tests.py --ui
python -m pytest -m slow
cargo test --manifest-path src-tauri/Cargo.toml
```

Browser tests run Chromium against the Python engine with a simulated microphone and speech recognizer. Set `SYLVA_UI_SHOTS` to save test captures. Failed tests write to `ui-failures/`. The [CI workflow](../.github/workflows/ci.yml) also runs formatting, lint, type and packaging checks.

## Profiling

The first command measures the audio pipeline with generated input. For speech model performance, use your own recording and an installed model.

```sh
python -m engine.profiling --no-model --synthetic 600
python -m engine.profiling recording.mp3 --model small --memory-saver --output report.json
```

## Packaging

```sh
python -m pip install -e "engine[asr,audio,build]"
python scripts/build.py app
```

The [build script](../scripts/build.py) bundles the engine with PyInstaller, checks it on temporary data, then builds the Tauri installer. Find packages in `src-tauri/target/release/bundle/` unless `CARGO_TARGET_DIR` overrides the target directory.

Use `python scripts/build.py engine` to build only the sidecar or `python scripts/build.py check` to check an existing bundle. Speech model weights are downloaded separately. To include the optional rephrasing runtime, install `engine[llm]` and pass `--with-llm` to the app build.

The [Installers workflow](../.github/workflows/release.yml) runs manually or on `v*` tags. It uploads unsigned artifacts to the workflow run. Publishing a release is a separate step.
