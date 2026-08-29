# Sylva

Offline-first Hindi, English, and Hinglish speech-to-text desktop app.

## Capabilities

The current prototype supports:

- 16-bit PCM WAV recording through optional `sounddevice`
- WAV normalization/conversion to 16 kHz mono
- SQLite storage for recordings, raw transcripts, and timestamped segments
- Transactional `recorded -> processing -> done/failed` job transitions
- Lazy `faster-whisper` ASR loading with CPU/int8 defaults
- JSON-lines IPC handshake and processing command
- Tauri 2 desktop shell and responsive recording UI
- Silero VAD with a dependency-free PCM-energy fallback
- Hindi/Hinglish/English filler detection and repetition/pause annotations
- Non-destructive raw, clean, and rephrased transcript tiers
- Optional local `llama-cpp-python` rephrasing with deterministic offline fallback
- Startup recovery that marks interrupted processing jobs failed and retryable
- Recording, history, search, statistics, settings, and transcript viewer pages
- Raw/clean/rephrased transcript tabs with timestamp-aware highlighting and Tauri audio playback wiring

## Project Structure

```text
Sylva/
├── engine/                 # Python audio, ASR, analysis, pipeline, and storage engine
│   ├── engine/
│   │   ├── audio/          # Microphone capture, WAV preprocessing, and VAD
│   │   ├── asr/            # faster-whisper integration
│   │   ├── analysis/       # Filler and stammer detection
│   │   ├── pipeline/       # Transcription orchestration
│   │   ├── rephrase/       # Optional local rewriting
│   │   └── storage/        # SQLite schema and database access
│   └── pyproject.toml
├── src-tauri/              # Rust/Tauri desktop shell and Python IPC bridge
├── src-ui/                 # Static frontend HTML, JavaScript, and CSS
├── tests/                  # Python engine regression tests
├── data/                   # Local runtime audio and database files (ignored by Git)
├── .github/workflows/      # GitHub Actions checks for Python and Rust
└── README.md
```

## Limitations

- Development currently requires Python 3.11+, Rust, and the Linux desktop dependencies; an installable package with a bundled Python engine is not configured yet.
- The audio importer currently accepts 16-bit PCM WAV files. MP3, M4A, and other compressed formats are not converted automatically.
- Transcription depends on local faster-whisper model availability and can be slow on CPU, especially for longer recordings.
- Hindi/Hinglish code-switching accuracy depends on the selected Whisper checkpoint and may be lower than English-only accuracy.
- Filler and stammer detection is heuristic and can produce false positives or miss disfluencies that Whisper smooths out.
- The settings, search, statistics, and rephrasing surfaces are present, but some controls still need deeper backend configuration and production hardening.
- Tauri audio playback and the Python engine are designed for a development checkout; release packaging and clean-machine installation still need dedicated work.

## Development Notes

During development, the project was first tested on Windows. Mid-project, Windows WebView issues caused substantial debugging and setup time, so development moved to Linux Mint. The Linux Mint setup was comparatively simpler for the Tauri/WebKit stack and Python audio tooling, which made it the current development platform.

## Linux setup

Install the native dependencies on Debian, Ubuntu, or Linux Mint:

```bash
sudo apt update
sudo apt install python3 python3-venv python3-dev build-essential \
	libasound2-dev libgtk-3-dev libwebkit2gtk-4.1-dev \
	librsvg2-dev patchelf
```

Create the project environment and install the engine test, audio, and ASR dependencies:

```bash
python3 -m venv .venv
. .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -e "engine[audio,asr,test]"
```

The desktop shell starts its own Python engine from `.venv/bin/python`. Do not start a second IPC server when running the Tauri app.

## Run engine tests

```bash
. .venv/bin/activate
python -m pytest -q
```

## Run the IPC server

```bash
. .venv/bin/activate
PYTHONPATH=engine python -m engine.ipc_server
```

Send `{"command":"ping"}` followed by Enter to receive `{"ok":true,"result":"pong"}`.

Install microphone and ASR support when ready:

```bash
python -m pip install -e "engine[audio,asr]"
```

For optional VAD and local LLM support:

```bash
python -m pip install "torchaudio<2.9" silero-vad llama-cpp-python
```

If you prefer the modern torchaudio path, install `torchcodec` as well instead of pinning.

Build the desktop shell with the installed Rust toolchain:

```bash
cargo check --manifest-path src-tauri/Cargo.toml
```

## Run the desktop app

From the repository root, launch the Tauri shell with:

```bash
. .venv/bin/activate
cargo run --manifest-path src-tauri/Cargo.toml
```

The app stores raw recordings in `data/audio/raw/`, processed audio in `data/audio/processed/`, and metadata/transcripts in `data/db/app.db`. The current importer accepts 16-bit PCM WAV files.

## Project status

Sylva is an offline-first prototype. Development runs from the repository checkout; release packaging with a bundled Python engine is not configured yet.

## Contributing

1. Create a Python 3.11+ virtual environment with the Linux dependencies above.
2. Install the engine with `python -m pip install -e "engine[audio,asr,test]"`.
3. Run `python -m pytest -q` before submitting changes.
4. Run `cargo check --manifest-path src-tauri/Cargo.toml` for Tauri changes.

Keep changes focused, preserve the offline-first behavior, and add a regression test for engine behavior changes. Do not commit recordings, model weights, database files, or other private runtime data.

The `.github/` directory contains GitHub-specific automation. Its CI workflow runs Python tests and checks that the Tauri shell compiles on every push and pull request.
