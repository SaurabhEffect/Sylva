![Sylva — Offline transcription for Hindi, English and Hinglish](docs/assets/banner.svg)

I built **Sylva** to turn voice notes and lectures into searchable text while keeping the audio on my laptop. Record from a microphone or drop in an audio file. Click any line in the transcript to hear that part again.

[Run Sylva](#run-sylva) · [User guide](HOW_TO_USE.md) · [Development](docs/DEVELOPMENT.md) · [Privacy](SECURITY.md)

[![Sylva on Windows showing a Hinglish transcript with timestamps and highlighted speech patterns](docs/assets/screenshots/transcript-raw.png)](docs/assets/screenshots/transcript-raw.png)

## One recording, three versions

| Version | What you see |
| --- | --- |
| **Raw** | The speech model’s output. You can highlight fillers, repeated words and pauses. |
| **Clean** | The same transcript with detected filler words removed. Repeated words stay. |
| **Rephrased** | By default, local rules collapse repeats, tidy punctuation and group sentences into paragraphs. |

Search across all three versions in English, Hindi or Hinglish. Tags and date filters narrow the results. Statistics show which fillers come up most often. These counts depend on what the speech model picked up.

## Screenshots

| [Record](docs/assets/screenshots/record.png) | [History](docs/assets/screenshots/history.png) |
| --- | --- |
| [![Recorder and recent recordings](docs/assets/screenshots/record.png)](docs/assets/screenshots/record.png) | [![Recordings grouped by day with tag filters](docs/assets/screenshots/history.png)](docs/assets/screenshots/history.png) |
| [Search](docs/assets/screenshots/search.png) | [Clean transcript in dark mode](docs/assets/screenshots/transcript-dark.png) |
| [![Matching words in transcript excerpts](docs/assets/screenshots/search.png)](docs/assets/screenshots/search.png) | [![Clean text with playback controls in dark mode](docs/assets/screenshots/transcript-dark.png)](docs/assets/screenshots/transcript-dark.png) |

[Statistics](docs/assets/screenshots/statistics.png) · [Models](docs/assets/screenshots/models.png) · [Low memory](docs/assets/screenshots/low-memory.png)

Captured on Windows with a separate library of sample recordings and transcripts.

## Run Sylva

The [Installers workflow](https://github.com/SaurabhEffect/Sylva/actions/workflows/release.yml) builds Windows, macOS and Linux packages. Download the artifact for your system from a completed run. The project does not sign installers.

### From source

Install Python 3.11+, stable Rust and the [build tools for your operating system](docs/DEVELOPMENT.md#prerequisites). From the repository root, create a virtual environment.

**Windows PowerShell**

```powershell
py -3 -m venv .venv
.\.venv\Scripts\Activate.ps1
```

**macOS or Linux**

```sh
python3 -m venv .venv
source .venv/bin/activate
```

Then run the following commands on any platform.

```sh
python -m pip install -e "engine[asr,audio]"
cargo install tauri-cli --version "^2" --locked
cd src-tauri
cargo tauri dev
```

### First recording

1. In **Settings → Models**, download the selected Whisper model once. You can also wait for Sylva to ask on the first transcription.
2. Open **Record**. Press <kbd>Space</kbd> to start and stop, or choose an existing file.
3. Select **Open transcript**. Press <kbd>/</kbd> to search your library.

On a 4 GB laptop, try **Settings → Low memory → Apply** and keep rule-based rephrasing. See [how Sylva limits memory use](docs/ARCHITECTURE.md#memory-use).

## Where your data lives

Transcription and search run locally. Model downloads need an internet connection. The default data folder is `%APPDATA%\Sylva` on Windows or `~/.sylva` on macOS and Linux. **Settings → About and health** shows the exact path. Sylva stores files without encryption and keeps them after uninstall. See [Security and privacy](SECURITY.md).

[Architecture](docs/ARCHITECTURE.md) · [Engine protocol](docs/PROTOCOL.md) · [Tests and packaging](docs/DEVELOPMENT.md)

Built by [@SaurabhEffect](https://github.com/SaurabhEffect).
