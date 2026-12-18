# Sylva

Private speech-to-text for Hindi, English and Hinglish.

Record your voice or import an audio file, and Sylva turns it into searchable text and shows where you use filler
words or stammer. Everything happens on your own computer: there is no account, no cloud and no analytics. The only
time Sylva goes online is when you press **Download** for a speech model.

Version 0.2.0. It is built to run on computers with **4 GB of RAM**.

## What it does

- **Record or import.** Record from the microphone (press `Space`), or import a file: `.wav` always, and `.mp3 .m4a
  .mp4 .aac .flac .ogg .oga .opus .webm .wma .aiff .aif` through PyAV, which the installer includes.
- **Three versions of every transcript.** *Raw* is what the speech model heard, with filler words and stammers
  marked. *Clean* has them taken out. *Rephrased* is tidied into sentences and paragraphs, and rewritten by a small
  language model only if you choose one.
- **Hindi, English and Hinglish.** The language is detected at the first clear speech and kept for the rest of a long
  recording. Filler words are known in English, in romanised Hindi (*matlab*, *yaani*, *haan haan*) and in
  Devanagari. Whisper has no Hinglish mode, so there is an experimental preset for writing Hindi in English letters.
- **Search everything you said.** Full-text search over all three versions, with highlighted snippets, filters for
  version, tag and date, and Hindi words indexed whole.
- **Listen along.** Click a line in the transcript to play the recording from that moment.
- **Statistics.** Recordings and minutes per day, most-used words, filler words, languages and how much disk space
  Sylva uses.
- **Tags and backups.** Tag recordings. Back up the database, or the database and the audio, and restore later
  (restoring first makes a safety backup of what you have now).

## Install

Installers (`.deb`, `.AppImage`, `.msi`/`.exe`, `.dmg`) are built by the release workflow in
[`.github/workflows/release.yml`](.github/workflows/release.yml) and by `python scripts/build.py app`; see
[docs/DEPLOYMENT.md](docs/DEPLOYMENT.md). The installer is large (about 145 MB to download, about 415 MB installed)
because it carries its own Python, FFmpeg and the speech-recognition runtime, so nothing else has to be installed.
It needs `libportaudio2` on Linux for the microphone (the `.deb` asks for it).

Installers are not code-signed yet, so Windows SmartScreen and macOS Gatekeeper will warn the first time.

## Run from source

You need Python 3.11 or newer and a recent stable Rust. Linux also needs the Tauri system packages and PortAudio (see
[docs/DEVELOPMENT.md](docs/DEVELOPMENT.md)).

```bash
git clone https://github.com/SaurabhEffect/Sylva.git
cd Sylva

python -m venv .venv                       # Windows: py -m venv .venv
source .venv/bin/activate                  # Windows: .venv\Scripts\activate
pip install -e "engine[asr,audio]"

cargo install tauri-cli --version "^2" --locked     # once
cd src-tauri && cargo tauri dev
```

The app finds the Python in `<repo>/.venv` by itself (set `SYLVA_PYTHON` to use another one).

The engine also runs without the window, which is handy for scripts and tests:

```bash
python -m engine --self-check      # which optional parts work on this computer
python -m engine                   # speaks the JSON protocol in docs/PROTOCOL.md on stdin/stdout
```

## First run

1. Open **Settings → Models** and press **Download** next to a speech model. Nothing is ever downloaded without that
   click. If you record first, Sylva saves the recording and asks you to download a model.
2. Press **Record** (or `Space`), speak, and press it again. Sylva transcribes in the background; the History page
   shows progress.
3. Open the recording to read the three versions, play the audio and add tags.

| Model | Download | RAM it needs (estimate) | Good for |
|---|---|---|---|
| `tiny` | 75 MB | about 0.4 GB | very old computers; low accuracy, weak at Hindi |
| `base` | 145 MB | about 0.6 GB | clear English on a 2–3 GB computer |
| `small` | 485 MB | about 1.1 GB | the best trade-off, and the smallest size that handles Hindi reasonably |
| `medium` | 1.5 GB | about 2.4 GB | more accurate, for 8 GB computers |
| `large-v3` | 3.1 GB | about 4 GB | most accurate, for computers with plenty of RAM and a fast CPU |

On a computer with about 6 GB of RAM or less, Sylva starts in **memory-saver mode** and picks a model that fits
(`tiny` up to 2.6 GB of RAM, `base` up to 3.4 GB, otherwise `small`). You can change both in Settings.

## Keyboard

| Key | Where | Does |
|---|---|---|
| `Space` | Record page | start or stop recording (when nothing else has focus) |
| `/` | anywhere | go to search and focus the search box |
| `←` `→` | transcript tabs | switch between Raw, Clean and Rephrased |
| `Esc` | dialogs | close |

## Low memory

Sylva is designed so that a long recording does not need more memory than a short one: audio is read from disk in
small pieces, silence is skipped, speech is transcribed in windows of 4 minutes (10 minutes outside memory-saver
mode), and the models are loaded only when a job needs them and freed after two minutes of idleness. The engine
itself uses about 50 MB while idle. How this works, what the numbers mean and how to measure them on your computer is
in [docs/LOW_RAM.md](docs/LOW_RAM.md).

## Your data

Everything lives in one folder: `%APPDATA%\Sylva` on Windows, `~/.sylva` elsewhere (or the folder named by
`SYLVA_DATA_ROOT`).

```
audio/raw/         the original recordings and imports
audio/processed/   16 kHz mono copies used for transcribing and playback
db/app.db          transcripts, tags and settings (SQLite)
backups/           backups made from Settings
models/            speech and language models you downloaded
logs/engine.log    the engine's log (rotates at 1 MB)
```

To move to another computer, copy that folder. To remove Sylva completely, uninstall it and delete that folder.
Privacy and security details are in [SECURITY.md](SECURITY.md).

## Build and test

```bash
python run_tests.py              # everything (browser tests need: pip install -e "engine[ui]" && python -m playwright install chromium)
python run_tests.py --quick      # skip the slow tests and the browser tests
python scripts/build.py check    # start the engine and ask it a few questions
python scripts/build.py app      # build the installer for this operating system
```

The tests need no speech model and no internet: they run the real engine with a stand-in speech model, and the
front end in a real headless Chromium against the real engine. See [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md).

## Layout

```
engine/       Python engine: recording, audio, speech recognition, analysis, storage, search, protocol server
src-tauri/    Rust desktop shell (Tauri 2): window, engine process, installer settings
src-ui/       the window's pages: plain JavaScript and CSS, no build step, no dependencies
tests/        engine, front-end and build-script tests; tests/ui drives the pages in Chromium
scripts/      build.py (engine bundle, installer, checks) and make_icons.py
docs/         PROTOCOL.md, ARCHITECTURE.md, LOW_RAM.md, DEPLOYMENT.md, DEVELOPMENT.md
```

## Troubleshooting

| What you see | What to do |
|---|---|
| "The engine is not running" banner | Press **Restart engine**. If it keeps failing, the banner shows the engine's last messages; they are also in `logs/engine.log`. |
| "Download a speech model" card | Settings → Models → Download. This is the only step that needs the internet. |
| Record button says there is no microphone | Check the system's microphone permission for Sylva. On Linux install `libportaudio2`. You can still import files. |
| A long file takes a long time | Normal on a slow CPU: the speech model runs on the CPU. Pick a smaller model, or leave memory-saver mode on. |
| Out of memory while transcribing | Choose a smaller model in Settings, turn on memory-saver mode and close other programs. Sylva also switches to a smaller installed model by itself when free memory is low. |
| Hindi comes out in English letters (or the other way round) | Set the language to Hindi in Settings and edit the vocabulary hint; the hint decides the script. |
| Importing a `.m4a` or `.mp3` fails with "PyAV" | Running from source without the `asr` extra: `pip install -e "engine[asr]"`. |

## More documentation

- [docs/LOW_RAM.md](docs/LOW_RAM.md) – how Sylva fits in 4 GB, what is estimated and what is measured
- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) – the three layers and what happens to a recording
- [docs/PROTOCOL.md](docs/PROTOCOL.md) – the engine's command protocol
- [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md) – building and publishing installers
- [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md) – setting up, tests, code style, continuous integration
- [SECURITY.md](SECURITY.md) – privacy promises, threat model, reporting a problem
- [CHANGELOG.md](CHANGELOG.md)
