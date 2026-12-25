# Architecture

Sylva has three layers. The desktop app uses the system web view and a local Python process. The two communicate through Tauri and newline-delimited JSON over standard input and output.

| Layer | Responsibility |
| --- | --- |
| [Window](../src-ui/js/main.js) | Renders local HTML, JavaScript and CSS. Calls the [shell API](../src-ui/js/api.js) and displays transcripts as text. |
| [Desktop shell](../src-tauri/src/lib.rs) | Starts and supervises the engine. Routes requests by ID. Limits audio playback to the library’s audio folder. |
| [Engine](../engine/engine/ipc_server.py) | Owns recording, imports, model downloads, transcription, search and backups. See the [protocol reference](PROTOCOL.md). |

## From audio to text

1. **Capture.** Microphone audio goes straight to a WAV file. The window sends imported files in 1 MiB chunks. The engine saves the recording before requesting transcription, so a missing model can be downloaded later.
2. **Prepare.** A single job runs at a time. The [audio pipeline](../engine/engine/audio/preprocess.py) converts input to 16 kHz mono WAV as needed. It uses PyAV for compressed formats.
3. **Transcribe.** Voice detection locates speech. The [windowed transcriber](../engine/engine/pipeline/windowed.py) splits audio near quiet points, runs faster-whisper on one window at a time and carries a short prompt into the next window.
4. **Clean.** The [pipeline](../engine/engine/pipeline/orchestrator.py) annotates filler words, stammers and pauses on **Raw**. Those annotations supply the highlights and statistics. **Clean** removes detected filler words and keeps repetitions.
5. **Rephrase.** The default [rules](../engine/engine/rephrase/polish.py) collapse repeats, adjust punctuation and form paragraphs. An optional local language model can rewrite the text after Whisper unloads.
6. **Save.** A single SQLite transaction replaces the transcript versions, segments and annotations. [FTS5 triggers](../engine/engine/storage/schema.sql) update the search index. A failed or cancelled transcription leaves previous text in place.

## Memory use

On a 4 GB laptop, use **Settings → Low memory → Apply**. This selects CPU inference with int8, beam size 1 and immediate model unloading after a job. The RAM guard can fall back to a smaller installed model. Rule-based rephrasing avoids loading a second model.

The engine reads at most 240 seconds per transcription window in memory-saver mode and 600 otherwise. Streaming limits the audio buffer. The model, transcript and system web view also use memory.

| Whisper model | Approximate download | Estimated model RAM |
| --- | ---: | ---: |
| tiny | 75 MB | 400 MB |
| base | 145 MB | 600 MB |
| small | 485 MB | 1,100 MB |
| medium | 1,530 MB | 2,400 MB |
| large-v3 | 3,090 MB | 4,000 MB |

The [catalogue](../engine/engine/models.py) and [memory guard](../engine/engine/memory_saver.py) supply these estimates. For local measurements, run the [profiler](DEVELOPMENT.md#profiling).

## Storage and recovery

The shell checks `SYLVA_DATA_ROOT` first, then `./data` if it already contains `db/app.db`. Otherwise it uses `%APPDATA%\Sylva` on Windows or `~/.sylva` elsewhere.

- `db/app.db` holds transcripts, tags, settings and the search index. The engine moves a damaged database aside before creating a new one.
- `audio/raw/` and `audio/processed/` hold originals and playback copies according to retention settings. Startup attempts to repair interrupted microphone recordings.
- `backups/` is the default backup location. Full backups share audio files. Restoring first creates a safety copy.
- `models/`, `logs/` and `tmp/` hold downloaded models, engine logs and partially imported files.

See [Security and privacy](../SECURITY.md) for the limits of local storage.
