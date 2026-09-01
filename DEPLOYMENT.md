# Sylva Phase 5: Deployment & Release Guide

**Target Release:** v0.1.0 (Production Beta)  
**Platforms:** Linux (primary), Windows, macOS (future)  
**Status:** Ready for release after final validation

---

## 1. Pre-Release Checklist

### Code Quality
- [ ] All Phase 1-4 code working (regression tested)
- [ ] Phase 5 code complete:
  - [ ] PyInstaller packaging spec
  - [ ] Model manager with downloads
  - [ ] Error handling (errors.py, ipc_server_hardened.py)
  - [ ] 50+ comprehensive tests
  - [ ] Performance profiling module
  - [ ] Hardening guide implemented
- [ ] No regressions: `pytest tests/ -v` passes
- [ ] No compiler warnings: `cargo clippy` clean
- [ ] Code formatted: `black engine/` + `ruff check engine/`

### Documentation
- [ ] README.md updated (features, installation, usage, troubleshooting)
- [ ] RELEASE_CHECKLIST.md complete
- [ ] PERFORMANCE.md with benchmarks
- [ ] HARDENING.md with edge case coverage
- [ ] .gitignore configured (models/, data/, .venv/, build/, dist/)
- [ ] CHANGELOG entry (v0.1.0 features)

### Testing
- [ ] Unit tests passing: `pytest tests/test_comprehensive.py -v`
- [ ] Integration tests passing: `pytest tests/test_integration.py -v`
- [ ] Performance benchmarks acceptable
- [ ] Tested on development machine (Linux Mint)

### Build & Packaging
- [ ] PyInstaller spec builds: `pyinstaller engine/sylva_sidecar.spec`
- [ ] Sidecar binary functional (can start, respond to IPC)
- [ ] Tauri release builds: `cargo tauri build --release`
- [ ] App binary runs standalone (no errors)
- [ ] Models download on first run

---

## 2. Build Process (Step-by-Step)

### 2.1 Clean Build Environment

```bash
# Start fresh (Linux Mint 22)
cd ~/Downloads
git clone https://github.com/yourusername/Sylva.git
cd Sylva

# Verify clean state
git status  # Should show no modifications
```

### 2.2 Install Dependencies

```bash
# System packages
sudo apt update
sudo apt install -y \
    python3.11 python3.11-venv \
    rustc cargo \
    node.js npm \
    libalsa-ocaml libportaudio-dev \
    libssl-dev pkg-config

# Python environment
cd engine
python3.11 -m venv venv
source venv/bin/activate
pip install --upgrade pip setuptools wheel
pip install -e ".[dev]"  # All dependencies + dev tools

# Verify installation
python -c "import engine; print('✓ Engine importable')"
```

### 2.3 Run Full Test Suite

```bash
cd ..  # Back to repo root
python run_tests.py --quick  # Skip slow tests
# Expected: All tests pass

# Full suite (takes longer)
python run_tests.py  # Include slow/performance tests
```

### 2.4 Build Python Sidecar

```bash
pip install pyinstaller
cd engine
pyinstaller sylva_sidecar.spec --distpath ../dist --buildpath ../build

# Verify output
file ../dist/sylva-engine/sylva-engine
# Should be: ELF 64-bit LSB executable, x86-64, version 1 (GNU/Linux)
```

### 2.5 Build Tauri Release

```bash
cd ..  # Back to repo root
npm install  # Frontend dependencies
cd src-tauri

cargo build --release --verbose
# This takes 5-10 minutes

# Verify output
ls -lh target/release/sylva  # Should be ~20-30MB
file target/release/sylva    # ELF executable
```

### 2.6 Verify Build Works

```bash
# Test sidecar IPC
./dist/sylva-engine/sylva-engine <<< '{"jsonrpc":"2.0","id":1,"method":"ping","params":{}}'
# Expected: {"jsonrpc": "2.0", "id": 1, "result": {"status": "pong", ...}}

# Test app launch (requires DISPLAY on Linux)
./target/release/sylva --version  # Or just click to launch
```

---

## 3. Package Release

### 3.1 Create Release Archive

```bash
cd /path/to/Sylva
mkdir -p releases/v0.1.0

# Copy artifacts
cp src-tauri/target/release/sylva releases/v0.1.0/sylva-linux-x64
cp -r dist/sylva-engine releases/v0.1.0/sylva-engine
cp README.md releases/v0.1.0/
cp RELEASE_CHECKLIST.md releases/v0.1.0/

# Create archive
cd releases/v0.1.0
tar -czf ../sylva-v0.1.0-linux-x64.tar.gz *
cd ..

# Generate checksums
sha256sum sylva-v0.1.0-linux-x64.tar.gz > sylva-v0.1.0-linux-x64.sha256
cat sylva-v0.1.0-linux-x64.sha256  # For release notes
```

### 3.2 Create Release Notes

Create file: `releases/v0.1.0/RELEASE_NOTES.md`

```markdown
# Sylva v0.1.0 - Production Beta

## ✨ Features
- Offline speech-to-text with Whisper ASR
- Filler/stammer detection
- LLM-based rephrase
- Full-text search (FTS5)
- Statistics and reporting
- Backup/restore
- Multilingual (English, Hindi, Hinglish)

## 🚀 Installation
1. Download: sylva-v0.1.0-linux-x64.tar.gz
2. Extract: tar -xzf sylva-v0.1.0-linux-x64.tar.gz
3. Run: ./sylva
4. Models download automatically (~2-3GB, first run only)

## 📋 System Requirements
- OS: Linux (Mint 22+)
- RAM: 4GB minimum, 8GB recommended
- Disk: 10GB free
- Microphone: Working audio input

## 🐛 Known Issues
- See RELEASE_CHECKLIST.md for testing status
- Performance varies by CPU (8x-30x realtime depending on model)
- No GPU support yet (Phase 6+)

## 📊 Performance
- 5-min recording: ~40s total (base model)
- 30-min recording: ~4 min total (base model)
- Memory: ~300-500MB peak

## 🙏 Thanks
Built with Tauri, Whisper, Silero VAD, SQLite FTS5

## 📞 Support
- Issues: GitHub Issues
- Discussion: GitHub Discussions

---
**Checksum:** [SHA256 hash]
```

---

## 4. GitHub Release

### 4.1 Prepare Commit

```bash
cd /path/to/Sylva

# Ensure everything committed
git add -A
git status  # Should show no uncommitted changes

# Final commit
git commit -m "Phase 5: Production hardening, packaging, testing, performance

- PyInstaller bundling for Python sidecar
- Comprehensive error handling (errors.py)
- 50+ test suite (unit + integration)
- Performance profiling module
- Hardening guide for edge cases
- CI/CD workflow (GitHub Actions)
- Documentation updates (README, HARDENING, PERFORMANCE)
- Release checklist and deployment guide

Phase 5 complete. Ready for v0.1.0 production release."

git log --oneline | head -5  # Verify commit
```

### 4.2 Create Git Tag

```bash
git tag -a v0.1.0 -m "Sylva v0.1.0 - Production Beta

Phase 5 complete: Production hardening, comprehensive testing, performance optimization.
All Phases 1-4 features stable. Ready for public beta."

git tag -l  # Verify tag created
```

### 4.3 Push to GitHub

```bash
# Push code
git push origin main  # Or develop → main merge
git push origin v0.1.0

# Verify on GitHub
# Visit: https://github.com/yourusername/Sylva/releases
```

### 4.4 Create GitHub Release

**Via web UI:**

1. Go to GitHub repo → Releases → "Draft a new release"
2. Tag: `v0.1.0`
3. Title: `Sylva v0.1.0 - Production Beta`
4. Description: Copy from RELEASE_NOTES.md
5. Attach files:
   - sylva-v0.1.0-linux-x64.tar.gz
   - sylva-v0.1.0-linux-x64.sha256
   - README.md
   - RELEASE_CHECKLIST.md
6. Check "Pre-release" (since this is beta)
7. Publish Release

**Via CLI (if preferred):**

```bash
gh release create v0.1.0 \
    --title "Sylva v0.1.0 - Production Beta" \
    --notes-file RELEASE_NOTES.md \
    releases/v0.1.0/sylva-v0.1.0-linux-x64.tar.gz \
    releases/v0.1.0/sylva-v0.1.0-linux-x64.sha256
```

---

## 5. Post-Release Validation

### 5.1 Download & Test Release Build

```bash
# Simulate fresh user
cd ~/tmp
mkdir sylva-test
cd sylva-test

# Download (as user would)
wget https://github.com/yourusername/Sylva/releases/download/v0.1.0/sylva-v0.1.0-linux-x64.tar.gz

# Verify checksum
wget https://github.com/yourusername/Sylva/releases/download/v0.1.0/sylva-v0.1.0-linux-x64.sha256
sha256sum -c sylva-v0.1.0-linux-x64.sha256
# Expected: OK

# Extract
tar -xzf sylva-v0.1.0-linux-x64.tar.gz

# Test (without dev env)
./sylva
# Should: Launch app, models download, first recording works
```

### 5.2 Clean Machine Test

**On virgin Linux Mint VM (no Python, no dev tools):**

```bash
# Download release
wget https://github.com/yourusername/Sylva/releases/download/v0.1.0/sylva-v0.1.0-linux-x64.tar.gz
tar -xzf sylva-v0.1.0-linux-x64.tar.gz
cd sylva-v0.1.0-linux-x64

# Test execution
./sylva  # Should launch, no dependency errors

# First-time flow
# 1. App loads
# 2. Models download progress shown
# 3. Settings page accessible
# 4. Recording page ready
# 5. Record 10 seconds audio → processes → shows transcript
# 6. Search works
# 7. Settings persist after restart
```

**Checklist:**
- [ ] App launches without errors
- [ ] Models download automatically
- [ ] First recording completes
- [ ] No missing dependency errors
- [ ] All UI pages functional

---

## 6. Post-Release Maintenance

### 6.1 Monitor Issues

- Watch GitHub Issues for bug reports
- Prioritize crashes, data loss, permission issues
- Create bugfix commits as needed

### 6.2 Version 0.1.1 Patch (If Needed)

```bash
# If critical bug found
git checkout main
git pull origin main

# Fix bug
# ... edit files ...

# Test
pytest tests/ -v

# Commit and tag
git commit -m "Fix: [issue description]"
git tag -a v0.1.1 -m "Hotfix: [issue]"
git push origin main v0.1.1

# Release on GitHub (same process as 4.4)
```

### 6.3 Next Release Planning (v0.2.0)

See Sylva-planning.md Phase 6+ for roadmap:
- GPU acceleration (CUDA/Metal)
- Streaming transcription
- Export formats
- UI polish

---

## 7. Release Checklist (Final)

Before announcing release:

- [ ] Tests passing (unit + integration + performance)
- [ ] Code committed and tagged on GitHub
- [ ] Release artifacts uploaded
- [ ] Checksums generated and verified
- [ ] Release notes posted
- [ ] README current
- [ ] Tested on clean machine (no errors)
- [ ] Benchmarks documented
- [ ] No known critical issues
- [ ] GitHub repo public (if not already)
- [ ] Announcement ready (email, social, etc.)

---

## 8. Rollback Plan (If Critical Issue)

If v0.1.0 has critical flaw discovered:

```bash
# Delete tag locally
git tag -d v0.1.0

# Delete on GitHub
git push origin :refs/tags/v0.1.0

# Delete release on GitHub web UI

# Fix issue
# ... edit files, commit, test ...

# Re-tag and re-release
git tag -a v0.1.0-fixed -m "..."
git push origin v0.1.0-fixed

# Or skip to v0.1.1
git tag -a v0.1.1 -m "Fix: [issue]"
git push origin v0.1.1
```

---

## 9. Documentation for Users

### Post-Release Communications

1. **Announcement** (email/social)
   ```
   Sylva v0.1.0 is now available!

   Download: https://github.com/yourusername/Sylva/releases/v0.1.0
   Get started: [link to README]
   Questions: [link to Discussions]
   Issues: [link to Issues]
   ```

2. **Installation Troubleshooting** (linked in release notes)
   - WebView2 (Windows only)
   - Audio device setup
   - Model download issues
   - Permission problems

3. **Getting Started Guide** (in README)
   - First recording walkthrough
   - Model selection recommendation
   - Typical performance expectations

---

## 10. Long-Term Support Plan

### Version Naming
- v0.1.x: Hotfixes (bug fixes, security patches)
- v0.2.x: Minor features (incremental improvements)
- v1.0.0: Stable release (when "production-ready" definition met)

### Support Duration
- v0.1.0: 6 months active support
- v0.2.0+: 12 months active support
- v1.0.0+: 24 months LTS

### Bug Report Response Time
- Critical (crash, data loss): 24 hours
- High (broken feature): 1 week
- Medium (inconvenience): 2 weeks
- Low (enhancement request): As capacity allows

---

**Release prepared by:** [Your Name]  
**Release date:** [Date]  
**Status:** ✅ Ready for v0.1.0 production release

