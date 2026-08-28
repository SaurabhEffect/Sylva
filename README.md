# Sylva

Offline-first Hindi, English, and Hinglish speech-to-text desktop app.

## Phase 1

The Python engine currently supports:

- 16-bit PCM WAV recording through optional `sounddevice`
- WAV normalization/conversion to 16 kHz mono
- SQLite storage for recordings, raw transcripts, and timestamped segments
- Transactional `recorded -> processing -> done/failed` job transitions
- Lazy `faster-whisper` ASR loading with CPU/int8 defaults
- JSON-lines IPC handshake and processing command
- Minimal Tauri 2 shell and recording UI
- Silero VAD with a dependency-free PCM-energy fallback
- Hindi/Hinglish/English filler detection and repetition/pause annotations
- Non-destructive raw, clean, and rephrased transcript tiers
- Optional local `llama-cpp-python` rephrasing with deterministic offline fallback
- Startup recovery that marks interrupted processing jobs failed and retryable

## Run engine tests

```powershell
python -m pip install -e "engine[test]"
$env:PYTHONPATH = "engine"
python -m pytest -q
```

## Run the IPC server

```powershell
$env:PYTHONPATH = "engine"
python -m engine.ipc_server
```

Send `{"command":"ping"}` followed by Enter to receive `{"ok":true,"result":"pong"}`.

Install microphone and ASR support when ready:

```powershell
python -m pip install -e "engine[audio,asr]"
```

For Phase 2 VAD and LLM support:

```powershell
python -m pip install silero-vad llama-cpp-python
```

Rust/Tauri compilation requires the Rust toolchain and Tauri system prerequisites, which are not installed in the current environment.
