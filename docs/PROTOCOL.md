# Engine protocol v2

The [Tauri bridge](../src-tauri/src/bridge.rs) starts [the engine](../engine/engine/ipc_server.py) as a child process. Run `python -m engine` from a development environment to send requests on stdin. Use one UTF-8 JSON object per line. Stdout carries protocol messages only. Logs go to stderr and `logs/engine.log`.

## Messages

Wait for the ready event before sending commands. Each response echoes the request ID. Match replies by ID because they can arrive out of order.

```jsonl
{"event":"ready","version":"0.2.0","protocol":2,"pid":1234}
{"id":1,"command":"list_recordings","params":{"limit":3}}
{"id":1,"ok":true,"result":{"items":[],"total":0,"limit":3,"offset":0}}
{"id":2,"command":"get_recording","params":{"recording_id":"missing"}}
{"id":2,"ok":false,"error":"Recording not found: missing","error_code":"NOT_FOUND","details":{}}
```

The engine rejects malformed requests and lines over 8 MiB with `INVALID_ARGUMENT`. Closing stdin or sending `shutdown` ends the process.

In the window, `engine(command, payload)` in [api.js](../src-ui/js/api.js) invokes `engine_command` and unwraps `result`. Failures reject with `{code, message, details}`. The shell also exposes `engine_status` and `engine_restart`, both returning `{running, pid, restarts, last_error, stderr_tail, data_root}`.

## Commands

A question mark indicates an optional parameter. Use `get_info.capabilities` to check support for transcription, microphone recording, decoding and local rewriting.

### Recording and import

| Command | Parameters | Result |
| --- | --- | --- |
| `list_input_devices` | — | Devices with `index`, `name`, `channels`, `default` |
| `start_recording` | `device?` index or name fragment | `{id, started_at, sample_rate, device}` |
| `recording_status` | — | `{active}` plus `id, elapsed_seconds, level, bytes, device, error?, dropped_blocks?` while recording |
| `stop_recording` | `process?` | `{recording, job, process_error?}` |
| `cancel_recording` | — | `{cancelled}` and removal of the in-progress file |
| `import_audio_begin` | `filename, size?` | `{upload_id}` |
| `import_audio_chunk` | `upload_id, data` in base64 | `{received_bytes}` |
| `import_audio_abort` | `upload_id` | `{aborted}` |
| `import_audio_finish` | `upload_id, process?` | Same as `stop_recording` |
| `import_audio_path` | `path, process?` | Same as `stop_recording` |

Send chunks in order. The UI reads 1 MiB at a time. WAV works without PyAV. See the [supported extensions](../engine/engine/audio/preprocess.py) for other formats.

Processing defaults to enabled. The engine saves audio first. If it cannot queue transcription, `job` is null and `process_error` describes the problem. For `MODEL_MISSING`, ask before downloading `details.model` and call `process` again once the download finishes.

### Jobs

| Command | Parameters | Result |
| --- | --- | --- |
| `process` | `recording_id, wait?` | `{job}` for a new or existing transcription |
| `download_model` | `name` | `{job}` for the requested model |
| `get_job` | `job_id` | Current job |
| `list_jobs` | — | `{jobs}` |
| `cancel_job` | `job_id` | `{cancelled, reason?, job}` |

One job runs at a time. Poll `get_job` about once per second. A job has an `id`, `type`, `status`, `stage`, `progress` from 0 to 1, `message`, `queue_position`, warnings and optional error details. Status moves from `queued` to `running` and ends in `done`, `failed` or `cancelled`. An active model download cannot be cancelled.

### Library

| Command | Parameters | Result |
| --- | --- | --- |
| `list_recordings` | `tag?, status?, limit?, offset?` | `{items, total, limit, offset}` ordered newest first |
| `get_recording` | `recording_id` | Recording details, tags, audio paths and current job |
| `get_transcripts` | `recording_id` | `{recording, transcripts: {raw?, clean?, rephrased?}}` |
| `delete_recording` | `recording_id` | `{deleted, files_removed}` |
| `list_tags` | — | Array of `{name, count}` |
| `tag_recording`, `untag_recording` | `recording_id, tag` up to 40 characters | `{tags}` |
| `search` | `query, tier?, tag?, date_from?, date_to?, limit?, offset?` | `{items, query, limit, offset, has_more}` |
| `statistics` | — | Totals, activity by day, languages, frequent words, speech patterns and storage |
| `storage_stats` | — | Storage use by category and free space in bytes |

Recording status is `recorded`, `queued`, `processing`, `done` or `failed`. Use `audio_path` with Tauri’s `convertFileSrc` for playback when `has_audio` is true.

Each transcript contains `text`, `segments`, `language_detected` and `model_used`. Segment timestamps use `start_ms` and `end_ms`. Only Raw has annotations. The `fillers` and `stammers` arrays use `seg_index` and Unicode character offsets `[start_char, end_char)` into that segment. Pauses have null offsets. A Clean transcript keeps repetitions. The default Rephrased version groups text into paragraphs.

Search requires all terms and matches the final term as a prefix. Use double quotes for exact phrases and local `YYYY-MM-DD` dates for filters. Each hit represents one version of a recording. Parse escaped snippets with [snippetPieces](../src-ui/js/util.js) and render text nodes, treating only literal `<mark>` delimiters as highlights.

### Settings and backups

| Command | Parameters | Result |
| --- | --- | --- |
| `ping`, `get_info`, `shutdown` | — | Health, capabilities and paths, or `{stopping:true}` respectively |
| `get_settings` | — | `{settings, choices, runtime}` including effective model and memory estimates |
| `update_settings` | `settings` partial object | Updated state or `INVALID_ARGUMENT` with `details.field` |
| `list_models` | — | Catalogue with type, size, estimated RAM and availability |
| `delete_model` | `name` | `{deleted, freed_bytes}` |
| `unload_models` | — | `{freed_mb, busy?}` |
| `backup` | `mode?` database or full, `label?` | Paths and number of audio files copied |
| `list_backups` | — | Backup metadata ordered newest first |
| `restore_backup` | `name` from the backup list | `{restored, recordings, audio_files_restored, safety_backup}` |

See [configuration](../engine/engine/config.py) for setting defaults and ranges, [error codes](../engine/engine/errors.py) for recovery paths and [IPC tests](../tests/test_ipc.py) for worked examples.
