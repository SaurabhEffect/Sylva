# Security and privacy

Sylva handles recordings of your voice, so the design goal is simple: **your audio and text never leave your
computer**, and a mistake in one part of the program should not be able to change that.

## What Sylva promises

| Promise | How it is enforced |
|---|---|
| No account, no telemetry, no analytics, no crash reports sent anywhere. | There is no such code. The window has no network code at all (`tests/test_frontend_static.py` fails if `fetch`, `XMLHttpRequest`, `WebSocket` or a web address appears in it). |
| The only network use is downloading a model, and only after you press **Download**. | The only network code in the engine is the download functions in `engine/engine/models.py`, reached by the `download_model` command and nothing else. A recording made without a model is saved and waits. `--self-check` and the build checks never touch the network. |
| The window cannot reach the network, even if something went wrong inside it. | The content security policy allows only the app's own files, the shell's IPC and the audio asset protocol (`connect-src 'self' ipc: http://ipc.localhost`, `object-src 'none'`, `frame-ancestors 'none'` ...). Tests check that no unsafe-inline, unsafe-eval or wildcard source is present. |
| The window cannot read your files. | The one window gets Tauri's basic `core:default` permissions and the app's own three engine commands (`src-tauri/capabilities/default.json`): no file-system, shell, HTTP, opener or process permission. The audio asset scope is the `audio/` folder of the data folder and nothing else. |
| Nothing listens on a port. | The engine talks over stdin/stdout to the shell that started it. There is no local web server for other programs to connect to. |
| Text from recordings cannot run as code. | The window builds its pages with DOM calls and `textContent` only. `innerHTML`, `eval`, inline scripts and inline handlers are forbidden by tests, and a test imports a recording whose text is `<img onerror=...>` and checks that it is shown as plain text. |
| The log holds no transcript text. | `logs/engine.log` records start-up, model loading, errors and file names; never the text of a recording. |

## What Sylva does **not** protect against

Be clear about the limits:

- **Data at rest is not encrypted.** Recordings, transcripts and backups are ordinary files in your data folder, readable
  by anyone who can read your user account's files. Use full-disk encryption (BitLocker, FileVault, LUKS) if the
  computer is shared or can be lost.
- **Delete is not secure erase.** Deleting a recording removes its files and rows; the operating system may keep the
  bytes on disk until they are overwritten.
- **Backups are plain copies.** Treat them like the original data.
- **Imported media is parsed by FFmpeg** (through PyAV), a large native library. A hostile audio file is the same
  risk as a hostile file opened in any media player. Keep Sylva updated and import files you trust.
- **Models are downloaded by name from Hugging Face** (`Systran/faster-whisper-*`; for the optional rephrasing
  models `Qwen/Qwen2.5-*-Instruct-GGUF` and `unsloth/gemma-3-4b-it-GGUF`) over HTTPS. The latest revision of each
  repository is fetched and Sylva does not check a hash of its own beyond what the download library does. A
  compromised repository would be a problem for every user of those models.
- **Other programs running as you** can read the data folder and can start the engine themselves. Sylva does not
  defend against an attacker who already controls your account.
- **Installers are not code-signed yet.** Windows and macOS will warn the first time. Only install files you built
  yourself or downloaded from this repository's releases.

## Reporting a vulnerability

Please report security problems privately and do not open a public issue with details.

Use **Security → Report a vulnerability** on the GitHub repository (private vulnerability reporting). If that button
is missing, open an issue that says only that you have a security report and ask for a private way to send it.

Please include the version (Settings → About), what you did, what you expected and what happened. You will get an
answer as soon as the maintainer can; this is a personal project, so there is no guaranteed response time.

Only the latest version is supported.

## For contributors

- Never add a network call, telemetry or a dependency that makes one. The network belongs in `models.py` behind an
  explicit user action.
- Never print to stdout in the engine (it is the protocol channel) and never log recording text.
- Build window text with `textContent`; the tests will fail if you do anything else.
- Keep the window's capabilities minimal. A new capability needs a reason in its pull request.
- `.github/workflows/audit.yml` runs `pip-audit` and `cargo audit` weekly and Dependabot opens update pull requests;
  look at them.
