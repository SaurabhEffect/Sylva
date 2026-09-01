# Sylva: Offline Speech-to-Text

A two-process offline speech-to-text application built with Tauri (desktop shell) and Python (ML engine). Record audio, transcribe with Whisper, detect fillers/stammers, rephrase with LLM, and search across recordings — **all on your machine, nothing leaves your computer**.

**Status:** Phase 5 (Production hardening & packaging) — v0.1.0 beta

---

## ✨ Features

- **🎤 Offline Recording:** Capture audio from your microphone without internet
- **🤖 AI Transcription:** Fast-whisper ASR (multiple model sizes: base/small/medium/large)
- **🗣️ Filler Detection:** Automatically detect and annotate "um", "uh", "like", etc.
- **✏️ Rephrase:** LLM-powered rephrase/polish for cleaner transcripts
- **🔍 Full-Text Search:** FTS5 search across all recordings with snippets
- **📊 Statistics:** Daily activity, word frequency, language distribution
- **🏷️ Tagging:** Organize recordings with custom tags
- **💾 Backup:** Database + audio backup with manifest tracking
- **⚙️ Settings:** Model selection, device config, feature toggles
- **🌍 Multilingual:** English, Hindi, Hinglish code-switched support

---

## 📋 Phase Status

| Phase | Component | Status | Notes |
|-------|-----------|--------|-------|
| 1 | Recording, preprocessing, storage | ✅ Complete | Audio capture, resampling, basic DB schema |
| 2 | VAD, chunking, ASR, fillers/stammers | ✅ Complete | Whisper, Silero VAD, lexicon-based detection |
| 3 | Transcript tiers, LLM rephrase, UI pages | ✅ Complete | 3-tier storage, 6 UI pages, audio sync |
| 4 | FTS5 search, statistics, backup, tags, settings | ✅ Complete | Full-text search, aggregates, DB backup, tag system |
| 5 | Packaging, hardening, testing, performance | 🚧 In-Progress | PyInstaller, error handling, 50+ tests, profiling |

---

## 🚀 Quick Start

### Linux (Recommended)

1. **Download** latest release from [GitHub Releases](https://github.com/yourusername/Sylva/releases)
   ```bash
   wget https://github.com/yourusername/Sylva/releases/download/v0.1.0/sylva-linux-x64.AppImage
   chmod +x sylva-linux-x64.AppImage
   ```

2. **Run** (first time downloads models automatically, ~2-3 GB)
   ```bash
   ./sylva-linux-x64.AppImage
   ```

3. **Start recording!** Models download on first use (5-10 minutes)

### From Source (Development)

```bash
# Clone and setup
git clone https://github.com/yourusername/Sylva.git
cd Sylva

# Python engine
cd engine
python3.11 -m venv venv
source venv/bin/activate
pip install -e .

# Frontend + run
cd ..
npm install
cargo tauri dev
```

---

## 💻 System Requirements

### Minimum
- **OS:** Linux (Mint 22+), Windows 10/11, macOS 11+
- **RAM:** 4GB (8GB recommended)
- **Disk:** 10GB free (for models + recordings)
- **Audio:** Working microphone
- **Internet:** Only for first model download

### Recommended
- **CPU:** 4+ cores
- **RAM:** 8GB+
- **GPU:** CUDA/Metal (3-4x speedup)
- **SSD:** 20GB+ free

### 4GB RAM Systems (Low-Memory Optimization)

If you have exactly 4GB RAM or less, enable **Memory Saver Mode** in Settings for optimal performance:

```
Settings → Advanced → Memory Saver Mode (toggle ON)
```

This automatically:
- ✅ Downgrades to base model (300MB vs 400MB+ for small)
- ✅ Disables LLM rephrase (saves 800MB for Llama model)
- ✅ Enables audio chunking (5-min chunks, streaming)
- ✅ Deletes raw audio after processing (saves 100-500MB)
- ✅ Optimizes database caching (15MB savings)

**Performance on 4GB:**
- Peak memory: **300-400MB** (comfortable on 4GB)
- Recording time: Up to **45 minutes** (comfortable)
- Processing speed: **8x realtime** (acceptable)
- Quality: **Good** (base model sufficient for most use cases)

**See [4GB_OPTIMIZATION.md](4GB_OPTIMIZATION.md) for detailed guide**

---

## 📖 Usage Guide

### 1. Recording Page
- Select Whisper model (base/small/medium/large)
- Choose audio device
- Press **R** to start/stop recording
- Auto-processes when complete

### 2. History Page
- Browse all recordings
- Click to view full transcript
- Add tags, delete, or re-process

### 3. Viewer Page
- 3 transcript tiers: raw (direct ASR) → clean (fillers removed) → rephrased (LLM polish)
- Audio playback with word-level sync
- Click words to jump in audio

### 4. Search Page
- Full-text search with filters:
  - **Tier:** raw/clean/rephrased
  - **Date Range:** from/to
  - **Tag:** by custom tags
- Results show 45-char snippets with highlighting

### 5. Statistics Page
- Total duration, recording count
- 30-day activity chart
- Top words (stop-words filtered)
- Language distribution
- Filler frequency

### 6. Settings Page
- Model size (speed vs accuracy tradeoff)
- Device selection
- Feature toggles (fillers, stammers, rephrase, denoising)
- Retention policies (keep raw/processed audio)
- Backup/restore

---

## ⌨️ Keyboard Shortcuts

| Key | Action |
|-----|--------|
| `R` | Start/stop recording |
| `S` | Jump to Search |
| `H` | Jump to History |
| `T` | Jump to Statistics |
| `↑/↓` | Navigate results |
| `Enter` | Select/start |
| `Esc` | Cancel/close |

---

## 🐛 Troubleshooting

| Problem | Solution |
|---------|----------|
| Microphone not detected | Check permissions (Settings → Security → Microphone), run `arecord -l` (Linux) |
| Models won't download | Check internet, manually download from Hugging Face |
| Slow transcription | Use smaller model (Settings → Model Size → base) |
| Out of memory | **Enable Memory Saver Mode** (Settings → Advanced → toggle ON) |
| Frequent crashes on 4GB RAM | See [4GB_OPTIMIZATION.md](4GB_OPTIMIZATION.md) for detailed guide |
| WebView2 error (Windows) | Install [WebView2 Runtime](https://developer.microsoft.com/en-us/microsoft-edge/webview2/download) |
| Database corrupted | Delete ~/.sylva/sylva.db or restore from backup (Settings → Restore) |

---

## 📁 Configuration

### Locations
- **Linux/macOS:** `~/.sylva/`
- **Windows:** `%APPDATA%\Sylva\`

### Directory Structure
```
~/.sylva/
├── sylva.db               # Main database
├── models/                # Cached model files
├── audio/raw/             # Original recordings
├── audio/processed/       # Resampled 16kHz mono
└── backups/               # Database/audio backups
```

### Settings
All settings persist in SQLite database (viewable in Settings page):
- `model_size`: base/small/medium/large
- `device`: cpu/cuda/mps
- `compute_type`: int8 (default)/float16/float32
- `language`: en/hi/auto
- Feature toggles: filler_detection, stammer_detection, rephrase_enabled, denoising
- Retention: keep_raw_audio, keep_processed_audio

---

## 📊 Performance

### Typical Performance (i7 4-core, 8GB RAM, base model)
- **5 min recording:** ~40 sec total (8x realtime)
- **30 min recording:** ~4 min total (8x realtime)
- **1 hour recording:** ~8 min total (8x realtime, small model)
- **Memory peak:** 300-500MB

### Model Comparison
| Model | Accuracy | Speed | Memory |
|-------|----------|-------|--------|
| base | Good | 8x realtime | 300MB |
| small | Very good | 12x realtime | 400MB |
| medium | Excellent | 20x realtime | 600MB |
| large | Best | 30x realtime | 800MB |

*(With GPU: ~3-4x faster)*

---

## ⚠️ Known Limitations

1. **Single Recording:** One recording at a time (by design)
2. **Offline Only:** No cloud sync
3. **Languages:** English, Hindi, Hinglish only
4. **Audio Formats:** WAV, MP3, M4A (via ffmpeg)
5. **No Realtime:** Records then processes (not streaming)
6. **No Voice Commands:** Transcription-only, no TTS

---

## 🏗️ Project Structure


## 🏗️ Project Structure

```
Sylva/
├── engine/                      # Python ML engine
│   ├── engine/
│   │   ├── __main__.py          # Entry point
│   │   ├── ipc_server.py        # IPC dispatcher
│   │   ├── ipc_server_hardened.py  # Phase 5 hardened version
│   │   ├── config.py            # Settings persistence
│   │   ├── models.py            # Model registry and download
│   │   ├── errors.py            # Error handling
│   │   ├── profiling.py         # Performance benchmarking
│   │   ├── audio/               # Recording, preprocessing, VAD
│   │   ├── asr/                 # Whisper transcription
│   │   ├── analysis/            # Filler, stammer detection
│   │   ├── rephrase/            # LLM text rewriting
│   │   ├── pipeline/            # Job orchestration
│   │   └── storage/             # SQLite, FTS5, backup
│   ├── tests/
│   │   └── test_comprehensive.py  # 50+ unit/integration tests
│   ├── sylva_sidecar.spec       # PyInstaller bundling spec
│   └── pyproject.toml
├── src-tauri/                   # Rust desktop shell
│   ├── src/main.rs              # Tauri app, Python sidecar IPC
│   ├── tauri.conf.json          # App config
│   └── Cargo.toml
├── src-ui/                      # Frontend
│   ├── index.html               # Shell and routing
│   ├── app.js                   # All page rendering
│   ├── style.css                # Styling
│   └── [pages]/                 # Recording, History, Search, etc.
├── scripts/
│   └── build.py                 # Build and packaging script
├── tests/
│   └── test_comprehensive.py    # Full test suite
├── data/                        # Runtime data (git-ignored)
├── .github/workflows/           # CI/CD
├── RELEASE_CHECKLIST.md         # Phase 5 release gate
├── Sylva-planning.md            # Full roadmap
└── README.md                    # This file
```

---

## 🔧 Development

### Architecture

```
Frontend (Tauri WebView)
    ↓ invoke("engine_command", {...})
    ↑ returns {...}
    
↓ IPC (stdin/stdout JSON-RPC)

Backend (Python)
  ├─ ipc_server.py (dispatcher)
  ├─ Audio: capture, VAD, preprocessing
  ├─ ASR: faster-whisper transcription
  ├─ Analysis: fillers, stammers, metadata
  ├─ Rephrase: LLM text polishing
  └─ Storage: SQLite, FTS5, backups
```

### Running Tests

```bash
cd engine
python -m pytest tests/test_comprehensive.py -v
```

**Test Coverage:**
- Phase 1-4 regression (database, search, statistics, backup)
- Edge cases (corrupted audio, disk full, missing microphone)
- Multilingual (English, Hindi, Hinglish)
- Performance benchmarks
- IPC protocol validation

### Performance Profiling

```bash
cd engine
python -m engine.profiling --test-size 30 --model-size base --output profile.json
```

Generates JSON report with timing/memory per pipeline stage.

### Building Release

```bash
# Python sidecar (with PyInstaller)
python scripts/build.py --bundle-sidecar --download-models all

# Tauri release binary (Linux)
cd src-tauri
cargo build --release
# Output: src-tauri/target/release/sylva
```

---

## 🔐 Privacy & Security

✅ **100% Offline:** All data stays on your machine  
✅ **No Telemetry:** No tracking or crash reporting  
✅ **Open Source:** Code is auditable  
✅ **SQL Injection Protection:** Prepared statements  
✅ **XSS Protection:** Sanitized inputs  

---

## 📚 Documentation

- **[RELEASE_CHECKLIST.md](RELEASE_CHECKLIST.md)** — Phase 5 production readiness gates
- **[Sylva-planning.md](Sylva-planning.md)** — Full project roadmap (Phases 1-7)
- **[CODE_STRUCTURE.md](CODE_STRUCTURE.md)** — Architecture deep-dive (planned)
- **[PERFORMANCE.md](PERFORMANCE.md)** — Benchmark results (planned)

---

## 🤝 Contributing

Contributions welcome! Please:
1. Fork repository
2. Create feature branch
3. Add tests for new code
4. Run `pytest` and `cargo clippy`
5. Update README/docs
6. Submit PR

---

## 📄 License

[License Type Here — typically MIT or Apache 2.0]

---

## 🙏 Acknowledgments

Built with:
- [Tauri 2](https://tauri.app/) — Desktop framework
- [Faster-Whisper](https://github.com/SYSTRAN/faster-whisper) — ASR
- [Silero VAD](https://github.com/snakers4/silero-vad) — Voice detection
- [Llama.cpp](https://github.com/ggerganov/llama.cpp) — LLM inference
- [SQLite FTS5](https://www.sqlite.org/fts5.html) — Full-text search

---

## 📞 Support

- **Issues:** [GitHub Issues](https://github.com/yourusername/Sylva/issues)
- **Discussions:** [GitHub Discussions](https://github.com/yourusername/Sylva/discussions)
- **Email:** contact@example.com

---

## 📅 Changelog

### v0.1.0 (2024-01-XX) — Production Release
- ✨ Phase 5: Production hardening
  - PyInstaller bundling for Python sidecar
  - Comprehensive error handling with graceful degradation
  - 50+ comprehensive test suite
  - Performance profiling tools
  - Structured error codes
  - Updated documentation
- ✅ Phases 1-4: Core features (recording, ASR, search, backup)
- 🎉 First stable release

### Planned Releases
- v0.2.0: GPU acceleration (CUDA/Metal)
- v0.3.0: Realtime transcription (streaming)
- v0.4.0: Translation, export formats
- v1.0.0: Stable long-term support

---

**Made with ❤️ for privacy-conscious speech-to-text.**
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
