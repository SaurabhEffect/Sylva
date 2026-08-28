# Personal Offline Speech-to-Text App — Complete Architecture & Development Plan

*Hindi / English / Hinglish · CPU-first · Fully offline · Portfolio-quality*

> A note on scope: this document treats the roadmap section (Section 12) with full day-by-day granularity for Phase 1 only, then week-level granularity for Phases 2–5. Twelve weeks of literal day-by-day tasks would run to hundreds of pages and most of it would be speculative before Phase 1 is even built — the plan for week 6 should be informed by what actually happened in week 1. Say the word and I'll expand any specific phase to full day-level detail once you're ready for it.

---

## 1. Overall Architecture

### 1.1 Architectural style: modular monolith, not microservices

For a single-user desktop app, microservices, message queues, and network-separated components are pure overhead — they add latency, failure modes, and operational burden with zero benefit when everything runs on one machine for one person. The right pattern is a **modular monolith**: one process (or one process plus a tightly-coupled local sidecar), internally split into strongly-separated modules with clean interfaces, so that any module can later be extracted into a service if you ever do go commercial/multi-user.

### 1.2 Two-process model

```
┌─────────────────────────────────────────────────────────────┐
│                      DESKTOP SHELL (Tauri)                   │
│   Rust core + native WebView UI (frontend, see Section 9)    │
│   - window mgmt, filesystem access, tray icon, notifications │
│   - spawns/manages the Python engine as a sidecar process    │
│   - talks to the engine over local IPC (stdio JSON-RPC or    │
│     a localhost-only HTTP/gRPC socket)                       │
└───────────────────────────┬───────────────────────────────────┘
                             │ local IPC (loopback only, no network exposure)
┌───────────────────────────▼───────────────────────────────────┐
│                  PYTHON ENGINE (sidecar process)              │
│  ┌───────────────┐ ┌───────────────┐ ┌──────────────────────┐│
│  │ Audio Capture  │ │ Audio          │ │ VAD / Chunking       ││
│  │ & Recording    │ │ Preprocessing  │ │                       ││
│  └───────┬───────┘ └───────┬───────┘ └──────────┬────────────┘│
│          │                 │                    │              │
│  ┌───────▼─────────────────▼────────────────────▼────────────┐│
│  │                   ASR Engine (faster-whisper)               ││
│  └───────┬──────────────────────────────────────────────────┘│
│          │                                                     │
│  ┌───────▼───────┐ ┌────────────────┐ ┌──────────────────────┐│
│  │ Filler Word    │ │ Stammer         │ │ Rephrase / Clean-up  ││
│  │ Detector       │ │ Detector        │ │ (local LLM)           ││
│  └───────┬───────┘ └────────┬────────┘ └──────────┬───────────┘│
│          │                  │                     │             │
│  ┌───────▼──────────────────▼─────────────────────▼───────────┐│
│  │              Job Orchestrator / Pipeline Runner              ││
│  └───────────────────────────┬────────────────────────────────┘│
│                               │                                  │
│  ┌────────────────────────────▼─────────────────────────────┐  │
│  │   Storage Layer (SQLite + FTS5 + filesystem for audio)     │  │
│  └──────────────────────────────────────────────────────────┘  │
└──────────────────────────────────────────────────────────────┘
```

**Why split into two processes instead of one native Rust/Tauri app or one pure Python app?**

| Option | Problem |
|---|---|
| Pure Python + a Python GUI (PyQt/PySide/Tkinter) | GUIs built this way look and feel dated, packaging is painful (PyInstaller bundles are huge and fragile), and you lose modern web-based UI tooling. |
| Pure Rust, reimplementing ASR/NLP in Rust | The entire ML ecosystem you need (faster-whisper, transformers, llama.cpp Python bindings, scientific Python stack) is Python/C++-first. Reimplementing in Rust throws away years of tooling for no real gain at your scale. |
| Electron + Python sidecar | Works, but Electron ships a full Chromium + Node runtime per app — heavier install size, higher idle RAM, weaker default security sandboxing. Acceptable but strictly worse than Tauri for a CPU/RAM-conscious app. |
| **Tauri (Rust shell) + Python sidecar (engine)** | **Best fit.** Tauri gives a small, fast, native-feeling UI shell with a real security model (scoped permissions, no default filesystem/network access) using the OS's native WebView instead of bundling Chromium. The Python sidecar keeps the entire ML/audio stack in the ecosystem built for it. The Rust shell manages the sidecar's lifecycle (spawn, health-check, restart on crash, shut down cleanly), and the two communicate over a **loopback-only** channel — never exposed to the network, so "offline" is structurally enforced, not just a setting you could forget to disable. |

The two-process split is a **must-have** design decision, not a nice-to-have — it's what lets you use the mature Python ML ecosystem while still shipping a lightweight, modern, native-feeling desktop app.

### 1.3 Module responsibilities

| Module | Responsibility | Why it exists as its own module |
|---|---|---|
| **Audio Capture** | Records from the selected input device, writes raw audio to disk in chunks, exposes recording start/stop/pause | Isolates OS-specific audio APIs (cpal/sounddevice) behind one interface; recording must never block on downstream processing |
| **Audio Preprocessing** | Resampling, mono-downmix, normalization, noise reduction, silence trimming | ASR accuracy is extremely sensitive to input quality; keeping this separate lets you swap denoising algorithms without touching ASR code |
| **VAD / Chunking** | Splits long recordings into speech-bearing segments, discards dead air, produces chunk boundaries that respect word boundaries | The single highest-leverage CPU optimization (Section 3) — must be a first-class module, not a side effect of the ASR call |
| **ASR Engine** | Wraps faster-whisper (+ optional Hindi-fine-tuned checkpoint), runs inference per chunk, reassembles a full transcript with timestamps | This is the core value-delivering component; isolating it means you can swap models/engines later without touching anything else |
| **Filler Word Detector** | Post-processes the raw transcript (and optionally token-level timing/confidence) to flag filler words | Operates on text + timing, not audio — cleanly downstream of ASR |
| **Stammer Detector** | Detects repetitions, false starts, prolongations from transcript + audio features | Needs both text and audio-level signals (Section 7) — sits alongside, not inside, the ASR module |
| **Rephrase Module** | Takes the clean transcript and produces a fluent rewritten version via a local LLM | Explicitly a separate, optional, swappable stage — some recordings you'll never want rephrased |
| **Job Orchestrator / Pipeline Runner** | Sequences audio → VAD → ASR → filler/stammer detection → rephrase → storage as a resumable job; tracks job state (queued/running/failed/done) | Batch processing (not real-time) means jobs can be long-running, can fail partway, and need to survive app restarts — this needs an explicit state machine, not an ad hoc function call chain |
| **Storage Layer** | Owns the SQLite database, the audio file layout on disk, and the FTS5 search index | Single source of truth for persistence; every other module talks to storage through this layer, never touches files/DB directly |
| **Search Service** | Query parsing, FTS5 query execution, ranking, snippet generation | Thin layer on top of storage, kept separate so ranking/query logic can evolve independently |
| **Settings/Config Manager** | Model selection, device selection, storage paths, feature toggles | Centralizes config so every module reads from one place instead of scattering `os.environ`/hardcoded paths |
| **UI (Tauri frontend)** | Recording controls, history, transcript viewer, search, stats, settings | Talks to the engine only through the IPC layer — never touches the filesystem or DB directly, which keeps the UI swappable and the engine testable headlessly |

### 1.4 Data flow (single recording, end to end)

```
Mic ──▶ Audio Capture ──▶ raw WAV on disk (data/audio/raw/<recording_id>.wav)
                              │
                              ▼
                     Audio Preprocessing
              (resample → mono → normalize → denoise)
                              │
                              ▼
                    processed WAV (data/audio/processed/<id>.wav)
                              │
                              ▼
                         VAD / Chunking
              (Silero VAD → list of speech segments)
                              │
                              ▼
                  ┌───────────────────────┐
                  │  ASR Engine (per chunk) │──▶ raw transcript + word timestamps
                  └───────────────────────┘
                              │
              ┌───────────────┼────────────────┐
              ▼                                 ▼
     Filler Word Detector              Stammer Detector
     (annotates raw transcript)        (annotates raw transcript)
              │                                 │
              └───────────────┬─────────────────┘
                              ▼
                      Clean Transcript
              (filler/stammer artifacts removed,
               punctuation + casing restored)
                              │
                              ▼
                     Rephrase Module (local LLM)
                              │
                              ▼
                    Rephrased Transcript
                              │
                              ▼
        Storage Layer: writes raw + clean + rephrased transcripts,
        metadata, and updates the FTS5 search index
```

Three transcript tiers are stored **non-destructively** — raw is never overwritten by clean, clean is never overwritten by rephrased. This matters because filler/stammer detection is genuinely useful signal for some use cases (e.g., speech-pattern awareness) that a "cleaned" transcript would destroy.

### 1.5 Folder structure

```
hinglish-stt/
├── src-tauri/                     # Rust shell
│   ├── src/
│   │   ├── main.rs                # window setup, tray, sidecar lifecycle
│   │   ├── sidecar.rs             # spawn/monitor the Python engine
│   │   ├── ipc.rs                 # IPC command handlers exposed to frontend
│   │   └── commands/              # one file per Tauri command group
│   ├── tauri.conf.json
│   └── Cargo.toml
├── src-ui/                        # Frontend (web tech, see Section 9/11)
│   ├── pages/                     # recording, history, viewer, search, stats, settings
│   ├── components/
│   └── lib/                       # IPC client wrapper
├── engine/                        # Python sidecar
│   ├── engine/
│   │   ├── __main__.py            # IPC server entrypoint
│   │   ├── audio/
│   │   │   ├── capture.py
│   │   │   ├── preprocess.py
│   │   │   └── vad.py
│   │   ├── asr/
│   │   │   ├── engine.py          # faster-whisper wrapper
│   │   │   └── models.py          # model registry / download / cache
│   │   ├── analysis/
│   │   │   ├── filler_detector.py
│   │   │   └── stammer_detector.py
│   │   ├── rephrase/
│   │   │   ├── llm_runner.py      # llama.cpp wrapper
│   │   │   └── prompts.py
│   │   ├── pipeline/
│   │   │   ├── orchestrator.py    # job state machine
│   │   │   └── jobs.py
│   │   ├── storage/
│   │   │   ├── db.py              # SQLite access layer
│   │   │   ├── schema.sql
│   │   │   ├── search.py          # FTS5 query layer
│   │   │   └── files.py           # audio file layout on disk
│   │   ├── config.py
│   │   └── ipc_server.py
│   └── pyproject.toml
├── models/                        # downloaded ASR/LLM model weights (gitignored)
│   ├── asr/
│   └── llm/
├── data/                          # user data root (configurable path)
│   ├── audio/
│   │   ├── raw/
│   │   └── processed/             # optionally purged after successful transcription
│   ├── db/
│   │   └── app.db
│   └── backups/
├── docs/
└── tests/
    ├── engine/                    # pytest for the Python engine
    └── e2e/                       # end-to-end UI + engine tests
```

Design rationale: the Rust shell and Python engine are separate top-level trees because they're separately built, separately tested, and (per Section 1.2) communicate only through IPC — physically separating the code reinforces that boundary and stops accidental cross-imports.

---

## 2. Speech Recognition Engine Research

### 2.1 Comparison matrix

| Engine | Accuracy (general) | Hindi support | Hinglish (code-switch) support | CPU performance | GPU requirement | Offline | Licensing | Cost |
|---|---|---|---|---|---|---|---|---|
| **OpenAI Whisper (reference PyTorch)** | High (large-v3 baseline) | Good | Weak-moderate | Poor — slowest of the Whisper family on CPU | Optional | Yes | MIT | Free |
| **faster-whisper (CTranslate2)** | Same as Whisper (same weights) | Good | Weak-moderate (base model), improvable with fine-tunes | **Best CPU option** — int8 quantization roughly 3–4× faster than reference Whisper on CPU at equal accuracy | No | Yes | MIT | Free |
| **whisper.cpp** | Same weights as Whisper | Good | Weak-moderate | Good on Apple Silicon (Metal/Core ML); on x86 CPU it is consistently the slower of the two CPU-first runtimes in published benchmarks | No | Yes | MIT | Free |
| **Google Cloud Speech-to-Text** | Very high | Very good (dedicated hi-IN model) | Poor — not designed for intra-sentence code-switching | N/A (cloud) | N/A | **No** | Commercial API | Pay-per-minute |
| **Azure Speech** | Very high | Good | Poor–moderate | N/A (cloud) | N/A | **No** | Commercial API | Pay-per-minute |
| **Deepgram** | Very high (English-centric) | Limited | Poor | N/A (cloud) | N/A | **No** | Commercial API | Pay-per-minute |
| **AssemblyAI** | Very high (English-centric) | Limited | Poor | N/A (cloud) | N/A | **No** | Commercial API | Pay-per-minute |
| **Vosk** | Moderate | Moderate (Indic models exist but noticeably behind Whisper-family accuracy) | Weak | Very fast, very low RAM (designed for embedded) | No | Yes | Apache 2.0 | Free |
| **NVIDIA Riva / NeMo (incl. AI4Bharat IndicConformer)** | High | High (IndicConformer covers 22 Indian languages) | Moderate | **Needs GPU for good throughput**; CPU inference is supported but not the design target | Effectively yes for good performance | Yes | Mixed (NeMo mostly permissive; some pretrained assets have usage terms to check) | Free (self-hosted) |
| **AI4Bharat IndicWhisper / community Whisper-Hindi fine-tunes** (e.g. `vasista22/whisper-hindi-large-v2`, ARTPARK-IISc Vaani-Hindi checkpoints) | High on Hindi specifically — beats base Whisper on the large majority of Indic benchmarks it's evaluated on | **Best available for Hindi** among open options | Better than base Whisper on Hindi-heavy code-switched speech, but still not a purpose-built Hinglish model — no open model is | Same runtime cost as any Whisper-architecture model — runs through faster-whisper/CTranslate2 conversion for CPU speed | No | Yes | Mostly MIT/Apache 2.0 (check each checkpoint) | Free |
| **Sarvam AI (Saarika/commercial Indic ASR)** | Very high on Indian languages incl. code-switching, by design | Very good | **Best-in-class for Hinglish specifically** — this is the market it's built for | N/A (cloud API; some components open-sourced) | N/A | **No** (API) | Commercial, some open components | Pay-per-use |

### 2.2 Recommendation for your use case

**Primary: faster-whisper, running a Hindi-fine-tuned Whisper checkpoint (e.g. an AI4Bharat/community `whisper-large-v3`-based Hindi fine-tune, or `medium`-sized if you need more headroom), converted to CTranslate2 with int8 quantization.**

Reasoning, weighed against your stated priorities:

1. **Offline + no cloud dependency (hard constraint)** — this immediately eliminates Google/Azure/Deepgram/AssemblyAI/Sarvam-API as the *primary* engine. They remain valid **optional, opt-in fallback** integrations for a future "cloud boost" toggle, but never the default path.
2. **CPU efficiency** — among the offline options, faster-whisper's CTranslate2 backend is the best-benchmarked CPU performer for the Whisper architecture: independent benchmarks consistently show it several times faster than both reference Whisper and whisper.cpp on plain x86 CPUs at equal beam size and precision, and its own published benchmarks show roughly 2–3× speedup with int8 quantization over fp32 on CPU alone. whisper.cpp pulls ahead specifically on Apple Silicon thanks to Metal/Core ML acceleration — worth revisiting if your "mid-range laptop" turns out to be a Mac, but for a general CPU-first target, faster-whisper wins.
3. **Hindi + Hinglish accuracy** — base Whisper (any runtime) is mediocre on Hindi and weak on genuine intra-sentence code-switching, because it wasn't trained with Hinglish as a first-class target. The single biggest accuracy lever available to you is **not the runtime, it's the checkpoint**: swapping the stock multilingual Whisper weights for a Hindi-fine-tuned checkpoint (AI4Bharat's IndicWhisper lineage, or community fine-tunes built on Vistaar/Shrutilipi/Kathbath data) measurably reduces Hindi WER, and — because faster-whisper only cares about CTranslate2-format weights, not which checkpoint they came from — you get the CPU speed of faster-whisper *and* the accuracy of a Hindi-specialized model simultaneously.
4. **No purpose-built open Hinglish model exists.** This is a real, honest limitation you should design around rather than around: even the best Hindi fine-tunes are trained overwhelmingly on monolingual Hindi or monolingual English data, so intra-sentence code-switching ("mujhe ye task complete karna hai by evening") will still show a higher error rate than either pure language would. Architecturally this means: (a) always run with `language` unset/auto rather than forcing `hi`, so Whisper's own language-ID can adapt per segment; (b) budget for a WER ceiling on Hinglish segments noticeably higher than on monolingual segments — treat this as an expected, monitored characteristic, not a bug to chase to zero.
5. **Licensing/cost** — MIT/Apache-family licensing on every recommended component, zero recurring cost, consistent with "personal use, no cloud."

**Do not build around Vosk** despite its CPU/RAM efficiency — its accuracy ceiling on Hindi/Hinglish is meaningfully below the Whisper-family models, and accuracy is an explicit top priority for you. Vosk remains worth keeping in mind only as a potential ultra-low-resource fallback mode if you ever target very old hardware.

**Do not build around NVIDIA Riva/NeMo** as the primary engine — it's a strong accuracy option but its design center is GPU throughput; running it well on CPU-only is fighting the tool. It's worth a benchmark experiment later (IndicConformer specifically has strong published Indic accuracy), but not a v1 dependency.

---

## 3. CPU Optimization

Ranked by realistic impact on wall-clock CPU time and RAM, highest first.

| Rank | Technique | What it does | Why it's ranked here |
|---|---|---|---|
| 1 | **VAD-based silence removal before ASR** | Silero VAD strips non-speech audio before it ever reaches the ASR model | Silence and dead air are pure waste — a 30-minute recording with 40% silence means ASR only needs to process 18 minutes of audio. Silero VAD itself is extremely cheap (sub-millisecond per 30ms chunk on one CPU thread), so this is a near-free multiplier on every downstream stage |
| 2 | **Model size selection** | Choosing `small`/`medium` over `large-v3` where acceptable | Whisper's compute cost scales roughly with model size; `large-v3` can be 5–10× slower than `small` on CPU for often-marginal accuracy gains on clean audio. For a personal app where you can re-run a recording, defaulting to `medium` (or a Hindi-fine-tuned `medium`) and offering `large-v3` as an opt-in "high accuracy" mode is the pragmatic choice |
| 3 | **Quantization (int8 via CTranslate2)** | Reduces numeric precision of model weights/activations | Published faster-whisper benchmarks show int8 roughly halving CPU inference time versus fp32 at equivalent beam size, with only marginal accuracy loss — one of the best effort-to-payoff ratios available |
| 4 | **Audio chunking aligned to VAD boundaries** | Splitting long audio at speech/silence boundaries rather than fixed-length windows | Avoids cutting words mid-utterance (which forces the model to "hallucinate" completions and hurts both accuracy and effective throughput from wasted re-processing) |
| 5 | **Batch processing during idle time** | Queue recordings and process them when the user isn't actively using the machine, or throttle to background priority | Since real-time isn't required, this is free performance — you can process at full CPU utilization overnight or use OS-level low-priority scheduling during the day, trading wall-clock time (which doesn't matter) for zero interactive impact (which does) |
| 6 | **Thread count tuning** | Setting CTranslate2 `intra_op` / `inter_op` thread counts to match physical (not logical/hyperthreaded) core count | Over-subscribing threads beyond physical cores causes contention that *reduces* throughput; a common mistake is defaulting to `os.cpu_count()` which counts hyperthreads |
| 7 | **Parallelism across chunks, not within a single small chunk** | Running multiple short chunks concurrently on separate threads/processes rather than trying to parallelize one already-small chunk further | Whisper's decoder has limited internal parallelism; the real gain comes from pipeline-level parallelism (VAD stage running on one segment while ASR processes the previous one) |
| 8 | **Audio preprocessing: resample once, at ingestion** | Convert to 16kHz mono once during preprocessing rather than repeatedly at inference time | Whisper is trained on 16kHz mono; feeding it anything else forces silent resampling on every call, wasting cycles repeatedly on the same audio |
| 9 | **Caching decoded/preprocessed audio** | Persist the resampled/denoised WAV, not just the raw recording, so re-running ASR (e.g. after a model upgrade) skips preprocessing | Cheap disk space for meaningfully avoided repeat work whenever you reprocess history |
| 10 | **File formats: WAV/FLAC over MP3 for the working copy** | Avoid lossy-codec decode overhead and artifacts in the pipeline | Marginal CPU effect versus #1–#4, but avoids compounding compression artifacts that can *hurt accuracy*, which indirectly costs you re-processing time |
| 11 | **Memory-mapped model loading + keeping the model warm** | Load the ASR model once per app session rather than per job | Model load time (disk I/O + weight initialization) is a fixed cost you pay once if you keep a long-lived engine process instead of spinning up fresh per recording — reinforces the sidecar-process architecture in Section 1 |
| 12 | **Denoising: use sparingly** | Spectral-gating noise reduction has a real CPU cost and can occasionally *reduce* ASR accuracy if over-applied | Not a "must-have" pass on every recording — best treated as a togglable step for known-noisy recordings, not a default, since it costs CPU for a benefit that isn't guaranteed |

**Must-have vs nice-to-have:** VAD-based silence stripping, sensible model sizing, and int8 quantization are must-haves for v1 — they're large, nearly-free wins. Fine-grained thread tuning, warm-model caching, and selective denoising are nice-to-haves you can add once the pipeline is functionally correct.

---

## 4. Audio Pipeline

```
 Microphone
     │
     ▼
┌─────────────────────────────────────────────────────────┐
│ 1. RECORDING                                              │
│    Capture at 16kHz (or 48kHz if you want a higher-       │
│    fidelity archival copy — see note below), mono,        │
│    16-bit PCM, written incrementally to a WAV file so a    │
│    crash mid-recording doesn't lose everything.            │
└──────────────────────────────┬────────────────────────────┘
                                ▼
┌─────────────────────────────────────────────────────────┐
│ 2. RAW ARCHIVE                                             │
│    The untouched recording is kept exactly as captured —   │
│    this is your ground truth if any later pipeline stage   │
│    needs to be re-run or improved.                          │
└──────────────────────────────┬────────────────────────────┘
                                ▼
┌─────────────────────────────────────────────────────────┐
│ 3. CLEANING / PREPROCESSING                                 │
│    - Resample to 16kHz mono (Whisper's native rate)         │
│    - Loudness normalization (avoid clipped-quiet segments)  │
│    - Optional spectral-gate noise reduction (togglable)     │
└──────────────────────────────┬────────────────────────────┘
                                ▼
┌─────────────────────────────────────────────────────────┐
│ 4. VAD / CHUNK CREATION                                     │
│    Silero VAD scans the processed audio and returns a       │
│    list of (start, end) speech segments. Adjacent segments   │
│    separated by short pauses are merged up to a max chunk    │
│    length (e.g. ~25–30s) so context isn't fragmented too      │
│    aggressively — Whisper does best with some sentence-level  │
│    context, not word-by-word micro-chunks.                    │
└──────────────────────────────┬────────────────────────────┘
                                ▼
┌─────────────────────────────────────────────────────────┐
│ 5. PROCESSING (ASR)                                          │
│    Each chunk is transcribed independently (this is also      │
│    the natural unit of parallelism). Word-level timestamps     │
│    are requested so downstream filler/stammer detection can    │
│    reason about timing, not just text.                          │
└──────────────────────────────┬────────────────────────────┘
                                ▼
┌─────────────────────────────────────────────────────────┐
│ 6. MERGING TRANSCRIPTS                                        │
│    Chunk transcripts are concatenated in timestamp order;      │
│    boundary handling re-checks the last/first few words of      │
│    adjacent chunks for duplicate or dropped words (a known       │
│    Whisper chunking artifact) before final assembly.              │
└──────────────────────────────┬────────────────────────────┘
                                ▼
                     Raw transcript (Section 1.4 continues)
```

**Sampling rate note:** record at 48kHz if you want the raw archive to be broadly useful for anything beyond ASR (e.g. if you ever want better source audio for other purposes); always **downsample a working copy to 16kHz mono** before ASR, since that's Whisper's native training rate and feeding it anything else just adds silent resampling overhead with no accuracy benefit.

---

## 5. Local Storage Design

### 5.1 Database choice

**SQLite, with the FTS5 extension for full-text search.**

| Option | Verdict |
|---|---|
| SQLite | **Recommended.** Zero-config, single-file, embedded (no server process to manage), rock-solid for single-user workloads, built-in full-text search via FTS5, trivial to back up (copy one file), and has first-class bindings in both Python and Rust |
| PostgreSQL | Overkill — requires a running server process for a single-user desktop app; adds an entire ops surface (start/stop/upgrade/port conflicts) for no benefit at this scale |
| A vector DB (Chroma/Qdrant/etc.) | Not needed for v1's keyword/FTS search; worth revisiting only if you add semantic search as a future feature (Section 10) — and even then, SQLite has usable vector-search extensions (e.g. `sqlite-vec`) that avoid introducing a second database |
| Flat files (JSON per transcript) | No real query/search capability without reimplementing what a database already does well; fine as a *backup export format*, not as the primary store |

### 5.2 Schema sketch (conceptual, not DDL)

- **recordings**: id, created_at, duration_seconds, raw_audio_path, processed_audio_path, sample_rate, status (recorded/processing/done/failed), device_info
- **transcripts**: id, recording_id (FK), tier (raw / clean / rephrased), text, language_detected, created_at, model_used
- **transcript_segments**: id, transcript_id (FK), start_ms, end_ms, text, confidence — the word/segment-level granularity that powers search snippets and the transcript viewer's audio-sync highlighting
- **filler_annotations**: id, transcript_id (FK), start_ms, end_ms, filler_text, filler_type
- **stammer_annotations**: id, transcript_id (FK), start_ms, end_ms, pattern_type (repetition/prolongation/false_start/pause), raw_text
- **transcript_search** (FTS5 virtual table): indexed against clean transcript text (primarily) and raw text (secondarily), with `recording_id` as an external-content link back to `recordings`
- **tags** / **recording_tags**: optional user-applied labels for organizing recordings (Section 9/10)

### 5.3 File structure

Audio lives on the filesystem, not as BLOBs in SQLite — SQLite handles BLOBs fine at moderate scale, but keeping large binary audio out of the database keeps the DB file small, fast to back up, and fast to query, while the filesystem (which is *built* for large sequential files) handles the audio. The database stores paths, not bytes.

```
data/audio/raw/2026/08/28/<recording_id>.wav
data/audio/processed/2026/08/28/<recording_id>.wav
```

Date-partitioned folders keep any single directory from accumulating tens of thousands of files, which matters for filesystem browsing performance and backup tooling over a year+ of daily use.

### 5.4 Search architecture

FTS5's built-in BM25-style ranking is sufficient for a personal keyword-search use case — you're searching your own recent memory of what you said, not competing search engines. Support:
- Exact phrase search (`"exact phrase"` FTS5 syntax)
- Prefix search for partial words (useful mid-typing)
- Filtering by date range, tag, and transcript tier (raw/clean/rephrased) as SQL `WHERE` clauses layered on top of the FTS5 match
- Snippet generation using FTS5's `snippet()` function for search-result previews with highlighted matches

A semantic/embedding-based search is a legitimate **future** upgrade (Section 10) once you have enough transcripts that pure keyword recall starts missing things you remember saying differently than you searched for.

### 5.5 Backup strategy

- SQLite's own **online backup API** (or simply `VACUUM INTO` a timestamped copy) for a consistent DB snapshot without stopping the app
- A scheduled (e.g. daily, on app close) copy of `app.db` + a manifest of audio file paths to a user-chosen backup location (external drive, personal cloud folder — your choice, since this is explicitly opt-in and outside the "always offline" ASR path)
- Since audio files are the bulk of storage, consider a retention policy toggle: keep `processed/` copies only as long as needed for possible re-transcription, and let the user decide whether `raw/` is kept indefinitely or pruned after N days per recording (configurable, defaulting to indefinite per your stated requirement)

---

## 6. Filler Word Detection

### 6.1 Rule-based vs. AI-based

| Approach | Verdict for this project |
|---|---|
| **Rule-based (lexicon + pattern matching)** | **Recommended as the primary method.** Filler words are a closed, well-known, low-ambiguity set ("um", "uh", "like", "you know", "matlab", "vo", "haan", "toh", "actually", repeated "acha acha") — a curated lexicon plus simple n-gram/regex matching on the transcript catches the large majority of cases with zero training data, full transparency, and near-zero CPU cost |
| **AI-based (classifier over transcript or audio)** | Worth layering in **later** as a precision improvement, not a v1 requirement — a small classifier can help disambiguate genuine fillers from legitimate word use (e.g. "like" as a verb vs. filler), which pure regex will get wrong sometimes. This is a refinement, not a foundation |

### 6.2 Hindi / Hinglish examples

Filler vocabulary needs a dedicated Hindi/Hinglish list, not just an English one:

- Hindi: "matlab", "vo", "yaani", "toh", "haan", "acha", "kya kahen"
- Hinglish/code-switched: "like", "matlab like", "so basically", "toh basically"
- English: "um", "uh", "er", "like", "you know", "I mean", "sort of", "kind of", "actually", "basically"

Because Hinglish speech mixes scripts and romanization (Devanagari vs. Roman transliteration of Hindi words), the filler lexicon needs to match against **both** the ASR's native output script and a normalized/transliterated form — this is a real implementation detail: decide up front whether your ASR output will be Devanagari, Romanized Hindi, or mixed (Whisper's behavior here varies by checkpoint), and build the filler lexicon to match that actual output, not an idealized one.

### 6.3 Design note

Filler detection should operate on the **raw transcript with word-level timestamps**, tagging spans rather than deleting text in place — this feeds directly into the non-destructive three-tier transcript model from Section 1.4: raw stays raw, filler tags are metadata layered on top, and the *clean* tier is generated by applying the removal.

---

## 7. Stammer Detection

### 7.1 Patterns to detect

| Pattern | Description | Detection signal |
|---|---|---|
| **Repeated syllables** | "I-I-I want", "wo-wo-woh" | Text-level: short repeated substrings adjacent in the transcript, cross-checked against audio for genuine short repetition (not ASR duplication artifacts) |
| **Repeated words** | "main main jaa raha hoon" | Text-level n-gram repetition detection |
| **False starts** | "I wanted to— actually never mind, let's" | Harder: needs either explicit disfluency markers from a disfluency-aware ASR/LM, or heuristic detection of abrupt topic/syntax breaks — genuinely the weakest-supported category in an open-source, offline setup |
| **Hesitations / prolongations** | "sooo", elongated sounds | Better detected from **audio** (pitch/energy sustained over an unusually long duration on one phoneme) than from text, since standard ASR normalizes elongated sounds away |
| **Pauses** | Unusually long silent gaps mid-utterance | Directly available from the VAD segment boundaries (Section 4) — a pause between two speech segments that's long relative to the speaker's own baseline pace |

### 7.2 Current approaches

Academic/practical stammer (disfluency) detection generally combines:
1. **Text-level repetition detection** (n-gram matching on the transcript) — cheap, catches word/phrase repetition well
2. **Audio-level acoustic features** (pitch, energy, duration) for prolongations and blocks that don't show up cleanly in text at all
3. **Specialized disfluency-detection models** (research-stage, not widely available as easy-to-deploy offline packages) for false starts and self-corrections specifically

For a v1, a **rule-based text-repetition detector plus VAD-derived pause detection** covers the highest-value, lowest-effort ground (repeated words/syllables, long pauses). Prolongation and false-start detection are meaningfully harder and should be scoped as a v2 stretch goal, using simple acoustic heuristics (sustained energy/pitch on a single phoneme) rather than trying to source or train a dedicated model for a personal project.

### 7.3 Limitations (be explicit about these — don't oversell v1)

- **Whisper actively works against you here.** It's trained to produce fluent, readable transcripts and will frequently "smooth over" stammers and false starts in its own text output — the model's language-model prior effectively edits out disfluencies before your stammer detector ever sees them. This is a real, known constraint of building disfluency detection on top of a Whisper-family ASR, not an implementation bug. Mitigation: word-level timestamps + the raw audio remain your ground truth for anything the transcript itself has smoothed away — meaningful stammer detection will lean more on **audio-level** signals (repeated short utterances close together in time, elongated segments) than on trusting the transcript text alone.
- False-start / self-correction detection has no strong off-the-shelf offline solution — treat this category as "best-effort, will miss things" from the outset rather than a v1 promise.
- Accuracy here is inherently harder to validate than transcription WER, since there's no large-scale labeled Hinglish stammer dataset to test against — plan for **manual spot-checking against your own recordings** as the primary QA method (Section 14), not automated benchmark numbers.

---

## 8. Rephrase Module

### 8.1 Should you use an LLM, and where should it run?

| Approach | Verdict |
|---|---|
| Rule-based cleanup only (no LLM) | Handles a narrow slice (removing detected fillers, fixing basic punctuation) but cannot do genuine rephrasing (restructuring sentences for fluency) — insufficient for your stated "rephrased transcript" requirement on its own |
| Cloud LLM API (OpenAI/Anthropic/etc.) | Violates your offline/no-cloud-dependency constraint as a *default* path; every rephrase call would leave the machine. Reasonable only as an explicit, opt-in "cloud boost" toggle for occasions when quality matters more than the offline guarantee — never the default |
| **Local LLM via llama.cpp (GGUF, quantized)** | **Recommended.** Runs fully offline, respects your privacy/CPU constraints, and modern small instruction-tuned models are genuinely capable of fluent rewriting at this scale |

### 8.2 Which local model

As of mid-2026, the practical small-model landscape for CPU-only rewriting work has moved forward from what might have been the obvious pick a year earlier — worth naming explicitly since this space iterates fast:

| Model family | Fit for rephrasing on CPU |
|---|---|
| **Qwen3.5 4B** (or Qwen3 4B/8B) | Strong multilingual support (explicitly trained across 100+ languages/dialects), good instruction-following for a rewriting task, runs acceptably on CPU at Q4 quantization on a mid-range laptop |
| **Gemma 4 E4B** (or Gemma 3 4B) | Google's small-model line, edge-deployment-oriented, solid multilingual coverage, comparable CPU footprint to Qwen at this size |
| **Phi-4-mini-instruct** | Punches above its size class on instruction-following/reasoning benchmarks and is explicitly positioned as the weak-hardware option; worth benchmarking against Qwen/Gemma specifically on Hinglish rewriting quality, since Phi's multilingual data mix is less India-language-focused than Qwen's |

**Recommendation: start with a 4B-class model (Qwen3.5 4B or Gemma 4 E4B) at Q4_K_M quantization via llama.cpp**, and treat model choice as an empirical decision you validate against your own Hinglish recordings rather than trusting benchmark leaderboards (which are overwhelmingly English/Chinese-centric and won't tell you how a model handles "mujhe kal office jaana hai but pehle ye kaam complete karna hai" specifically). This supersedes an earlier-considered Qwen2.5-7B/Gemma-3-4B pairing — the newer 3.5/4-generation small models are a better starting point at the same or smaller footprint.

### 8.3 Trade-offs to design around

- **Rule-based cleanup should run first, LLM rephrasing second** — strip detected fillers and fix obvious ASR artifacts with cheap deterministic rules before handing text to the LLM. This reduces the LLM's job to genuine rephrasing rather than also asking it to be a filler-detector (a task the rule-based module already does more reliably and far more cheaply), and it noticeably shortens the prompt/output, which matters for CPU latency.
- **Prompt discipline matters more than model size for this task.** A tightly-scoped instruction ("rewrite this transcript for clarity and fluency, preserve meaning and language mix, do not add information") with a couple of Hinglish few-shot examples will outperform a bigger model with a vague prompt.
- **Latency budget:** batch processing means you can tolerate a 4B model taking a handful of seconds per transcript on CPU — this is comfortably within your "no real-time requirement" constraint, so don't over-optimize model size at the cost of rewrite quality.
- **Never let the rephrase stage silently replace the clean tier** — per Section 1.4, it's a third, separate, always-inspectable output.

---

## 9. UI/UX Design

### 9.1 Pages

**Recording page**
- Large, unambiguous record/pause/stop control as the visual anchor
- Live input-level meter (cheap to compute, gives essential feedback that the mic is actually picking up audio) — this is a meter, not a transcript; no real-time ASR
- Device selector (input device dropdown)
- Elapsed-time display
- After stopping: immediate hand-off to a visible "queued for processing" state, not a blocking wait

**History page**
- Chronological list of recordings (date-grouped), each row showing: duration, a short auto-generated preview of the clean transcript, processing status, tags
- Filter/sort controls (date range, tag, status)
- This is the "front door" for returning to past recordings — should load fast even with a year of history, which is exactly what SQLite + date-partitioned queries are built for

**Transcript viewer**
- Tabbed or segmented-control view: **Raw / Clean / Rephrased** — always visible which tier you're looking at, one click to switch
- Word-level highlighting synced to audio playback position (uses the `transcript_segments` timestamps)
- Inline visual markers for detected fillers and stammer patterns (togglable — you may want them visible for review, or hidden for a clean read)
- Playback controls with the transcript scroll-synced to audio position

**Search page**
- Single search box (FTS5-backed) with live results as you type (debounced)
- Result cards show a highlighted snippet + date + duration, click-through to the transcript viewer at the matched position
- Filters: date range, tag, transcript tier

**Statistics page**
- Total recording time, recording count, trend over time (recordings per week/month)
- Filler-word frequency over time (useful signal if part of your motivation is speech-pattern awareness)
- Most-used words/phrases (cheap, interesting, and a natural fit for FTS5-adjacent aggregate queries)

**Settings page**
- Model selection (ASR model size/checkpoint, rephrase LLM choice) with visible RAM/CPU trade-off hints per option
- Storage location and retention policy (raw audio retention, processed-audio auto-cleanup)
- Language/transcription behavior (force language vs. auto-detect)
- Backup configuration (Section 5.5)
- Feature toggles: filler detection on/off, stammer detection on/off, denoising on/off, rephrase on/off (each pipeline stage should be independently toggleable, since not every recording needs every stage)

### 9.2 Layout recommendation

A left-hand persistent navigation rail (Recording / History / Search / Statistics / Settings) with the main content pane on the right is the right pattern here — it's the standard, low-friction layout for a small number of top-level sections, avoids nested menus, and is trivial to implement well with the frontend stack in Section 11.

---

## 10. Future Features

Practical, non-gimmick additions, roughly in order of value once v1 is stable:

1. **Semantic search** (embedding-based, layered on top of FTS5 keyword search) — catches "what did I say about the budget" even when you don't remember the exact words used. SQLite vector-search extensions avoid needing a second database.
2. **Speaker diarization** — if recordings ever involve more than one voice (meetings, interviews), knowing *who* said *what* is a substantial, genuinely useful upgrade. Offline diarization (e.g. pyannote-style models) is CPU-feasible for batch processing.
3. **Custom vocabulary / hotwords** — letting you register names, jargon, or project-specific terms that bias the ASR decoder toward recognizing them correctly; a well-known pain point for personal/technical vocabulary that generic models mis-transcribe.
4. **Export formats** — SRT/VTT subtitle export, plain text, Markdown with timestamps, for when a transcript needs to leave the app.
5. **Personal speech-pattern trends** — longitudinal filler/stammer frequency trends (feeding the Statistics page), which is a genuinely differentiated feature versus any generic STT tool, and aligns with your own filler/stammer detection requirements already being first-class.
6. **Model auto-selection by content length/priority** — e.g. automatically use a faster/smaller model for a quick voice memo and the more accurate model for a long, important recording, based on a duration or user-set priority flag.
7. **Incremental re-transcription** — when you upgrade to a better ASR checkpoint later, a background job that re-transcribes historical `processed/` audio without re-recording, using the caching from Section 3 to skip preprocessing.
8. **Encrypted-at-rest storage option** — SQLCipher (an encrypted SQLite variant) plus encrypted audio files, opt-in, for anyone who wants stronger local-privacy guarantees than filesystem permissions alone.

Explicitly **not recommended**: real-time transcription overlays, voice-command control, cloud sync as a default, or any AI "assistant chat about your transcripts" feature bolted on for novelty — none of these serve your stated priorities, and several (cloud sync, chat-over-data) actively work against the offline/privacy priority unless very carefully scoped as opt-in.

---

## 11. Technology Stack

| Layer | Recommendation | Why |
|---|---|---|
| **Desktop shell** | Tauri 2.x | Small binaries (single-digit MB vs. Electron's tens-to-hundreds), low idle RAM (tens of MB vs. Electron's 100+ MB), scoped-permission security model, native WebView instead of bundled Chromium — all directly serve your CPU/RAM-conscious, privacy-first priorities. First-class support for spawning and managing a sidecar process, which is exactly the architecture from Section 1. |
| **Frontend UI** | Any modern reactive framework Tauri supports well (React, Svelte, or Vue) + a component/utility CSS approach | The framework choice matters far less than the architecture here — pick whichever you're already comfortable with (per your engineering background) to minimize the learning surface (Section 15); Svelte is worth a look for its smaller runtime footprint if you want to push idle resource use even lower |
| **Backend engine language** | Python 3.11+ | The entire ML/audio stack you need (faster-whisper, llama-cpp-python, torch for Silero VAD, audio libraries) is Python-first; fighting this would cost far more than it saves |
| **ASR library** | `faster-whisper` (CTranslate2) | Per Section 2 |
| **Speech libraries (VAD)** | `silero-vad` (ONNX or PyTorch runtime) | CPU-optimized, sub-millisecond per chunk, actively maintained, MIT-licensed |
| **Local LLM runtime** | `llama-cpp-python` (bindings over llama.cpp), GGUF-format models | Mature, CPU-optimized (AVX2/AVX-512/NEON code paths), the standard way to run quantized small LLMs locally |
| **Audio capture/processing** | `sounddevice` or `python-sounddevice` (PortAudio bindings) for capture; `numpy`/`scipy` for resampling and basic DSP; `noisereduce` (spectral gating) if you enable optional denoising | Standard, well-maintained, permissively licensed Python audio stack |
| **Database** | SQLite (via Python's built-in `sqlite3`, or `sqlite-utils` for convenience) with FTS5 | Per Section 5 |
| **IPC (Rust ⟷ Python)** | JSON-RPC-style messages over stdio, or a localhost-bound lightweight HTTP/gRPC server in the Python process that Tauri's Rust side calls | Keep it simple for v1 (stdio JSON messages are enough for request/response + progress events); only move to gRPC if you outgrow the simplicity |
| **Packaging** | Tauri's built-in bundler (produces native installers per OS) + PyInstaller (or a Python-embeddable distribution) to package the Python sidecar as a self-contained binary so users never need a separate Python install | This is the single trickiest packaging step in the whole stack — budget real time for it (Section 12/13) |
| **Model distribution** | Download-on-first-run from Hugging Face (with clear progress UI and a resumable downloader), cached under `models/` | Keeps the installer small and lets you update model weights independently of app releases |
| **Testing** | `pytest` for the Python engine, Rust's built-in test framework for the shell, Playwright (or Tauri's WebDriver support) for end-to-end UI tests | Standard, well-supported per layer |

---

## 12. Development Roadmap

### 12.1 Phase overview

| Phase | Focus | Rough duration |
|---|---|---|
| Phase 1 | Foundations: recording, storage skeleton, basic ASR pipeline (no UI polish) | 2–3 weeks |
| Phase 2 | Full pipeline: VAD, filler/stammer detection, rephrase module, job orchestration | 2–3 weeks |
| Phase 3 | UI: all six pages, IPC wiring, playback sync | 2–3 weeks |
| Phase 4 | Search, statistics, settings, backup | 1–2 weeks |
| Phase 5 | Packaging, testing hardening, performance tuning, polish | 2–3 weeks |

Total: **~11–13 weeks** to a reliable, personally-usable v1 — consistent with the pace of a single developer working through a genuinely new stack (Tauri + Rust IPC + a full ML pipeline), not a padded estimate.

### 12.2 Phase 1 — Foundations (full day-level detail, as the granularity template)

**Week 1**

- **Day 1**
  - Task 1: Scaffold the Tauri project (`src-tauri` + minimal frontend shell) and confirm it builds/runs on your target OS.
  - Task 2: Scaffold the Python engine project (`engine/`) with `pyproject.toml`, a virtual environment, and a "hello world" IPC entrypoint that prints a JSON response to stdout on a test message.
  - Expected output: a Tauri window that, on launch, spawns the Python sidecar and logs a successful handshake.
  - Dependencies: none (first day).
  - Difficulty: Low–Medium (mostly tooling setup).
  - Potential problems: Python environment path issues when spawned from Rust (the sidecar needs an explicit, reliable path to the Python interpreter/venv, not a reliance on shell `PATH`). Resolve by using an absolute, configured path during development and revisit packaging (Section 13) later.
  - Testing checklist: app launches; sidecar process appears in the OS process list; a manual "ping" IPC message gets a "pong" response.

- **Day 2**
  - Task 1: Implement `audio/capture.py` — list available input devices, record from a selected device to a WAV file, expose start/stop via the IPC layer.
  - Task 2: Wire a minimal "Record" button in the frontend that calls the new IPC command.
  - Expected output: clicking Record in the UI produces a valid WAV file on disk.
  - Dependencies: Day 1's IPC scaffold.
  - Difficulty: Medium (audio device APIs vary meaningfully across OSes).
  - Potential problems: device permission prompts (especially macOS microphone permission) blocking capture silently — surface permission errors explicitly rather than failing silently.
  - Testing checklist: record a 10-second clip; verify the WAV file is playable and matches the expected duration/sample rate.

- **Day 3**
  - Task 1: Implement `storage/db.py` and `storage/schema.sql` — create the SQLite database and the `recordings` table.
  - Task 2: On stop-recording, insert a `recordings` row with the file path and metadata.
  - Expected output: every recording produces both a WAV file and a corresponding DB row.
  - Dependencies: Day 2's capture module.
  - Difficulty: Low.
  - Potential problems: none major; watch for path-separator issues if developing across OSes.
  - Testing checklist: record 3 clips; confirm 3 rows exist with correct durations and valid file paths.

- **Day 4**
  - Task 1: Implement `audio/preprocess.py` — resample to 16kHz mono, basic loudness normalization.
  - Task 2: Wire preprocessing to run automatically after recording stops, writing to `data/audio/processed/`.
  - Expected output: a processed WAV exists alongside every raw WAV.
  - Dependencies: Day 3's storage layer (to record the processed path).
  - Difficulty: Low–Medium.
  - Potential problems: resampling library choice (scipy vs. librosa vs. torchaudio) — pick the lightest dependency that does the job; avoid pulling in a full librosa install for a resample+normalize operation.
  - Testing checklist: verify processed file is exactly 16kHz mono via a file-inspection check; spot-listen for obvious quality issues.

- **Day 5**
  - Task 1: Install and integrate `faster-whisper`; download a small model (e.g. `small` or `medium`) for development iteration speed.
  - Task 2: Implement `asr/engine.py` — transcribe a processed WAV end-to-end (no chunking yet), return raw text + segment timestamps.
  - Expected output: a full (unchunked) transcript for a short test recording.
  - Dependencies: Day 4's preprocessed audio.
  - Difficulty: Medium (first real integration of the ML dependency; expect environment/dependency friction).
  - Potential problems: CTranslate2 wheel availability/compatibility for your specific OS/CPU; model download size/time on first run.
  - Testing checklist: transcribe a known short English sentence and a known short Hindi/Hinglish sentence; sanity-check the output by eye.

**Week 2**

- **Day 6–7**
  - Task: Implement `pipeline/orchestrator.py` as an explicit job state machine (queued → processing → done/failed), persisting job state to the DB so it survives an app restart mid-job.
  - Expected output: recordings move through visible states; a forced app-kill mid-processing leaves a `processing` job that resumes (or is clearly marked failed and retryable) on next launch.
  - Dependencies: Day 5's ASR integration.
  - Difficulty: Medium-High (state machines with crash-resilience are the trickiest logic so far).
  - Potential problems: partial-write corruption if the app is killed mid-DB-write — use SQLite transactions around every state transition.
  - Testing checklist: kill the app mid-job three times at different pipeline stages; verify no corrupted state and a clean resume/retry path each time.

- **Day 8–9**
  - Task: Implement `transcripts` table writes for the raw tier; wire the orchestrator to persist the ASR output.
  - Expected output: every completed job has a queryable raw transcript in the DB.
  - Dependencies: Day 6–7's orchestrator.
  - Difficulty: Low.
  - Testing checklist: process 5 recordings end-to-end; confirm 5 raw transcripts are correctly linked to their recordings.

- **Day 10**
  - Task: Write the first real automated test suite for what exists so far (`tests/engine/`) — capture→preprocess→ASR→storage as an integration test against a fixture audio file.
  - Expected output: a repeatable `pytest` run that validates the whole Phase 1 pipeline without manual clicking.
  - Dependencies: everything above.
  - Difficulty: Low–Medium.
  - Testing checklist: CI-style run (even if just local for now) passes cleanly twice in a row.

**Phase 1 exit criteria:** you can record audio through the UI, have it automatically preprocessed and transcribed (unchunked, single model, no filler/stammer/rephrase yet), see a raw transcript stored in SQLite, and survive an app crash mid-job without data loss.

### 12.3 Phase 2 — Full pipeline (week-level)

- **Week 3:** Integrate Silero VAD; replace unchunked ASR with VAD-driven chunking + merge logic (Section 4). Validate on a long (30+ min) test recording for correct chunk boundaries and merge quality.
- **Week 4:** Build the filler-word detector (Hindi/Hinglish/English lexicon + matcher) and the stammer detector's text-repetition + pause-based components (Sections 6–7). Generate the clean transcript tier.
- **Week 5:** Integrate the local LLM (llama-cpp-python) and build the rephrase module (Section 8), including prompt design and Hinglish-specific validation against real samples. Generate the rephrased transcript tier.

**Exit criteria:** a recording produces all three transcript tiers (raw/clean/rephrased) with filler and stammer annotations stored as metadata, entirely offline.

### 12.4 Phase 3 — UI (week-level)

- **Week 6:** History page + transcript viewer (raw/clean/rephrased tabs, no audio-sync yet).
- **Week 7:** Recording page polish (level meter, device selection) + audio-playback sync in the transcript viewer.
- **Week 8:** Settings page (model/feature toggles wired to real config, not just UI mockups).

**Exit criteria:** every page from Section 9 is functional against real data, not placeholder content.

### 12.5 Phase 4 — Search, stats, backup (week-level)

- **Week 9:** FTS5 index population + search page with filters and snippet highlighting.
- **Week 10 (partial):** Statistics page + backup implementation (Section 5.5).

### 12.6 Phase 5 — Packaging, hardening, polish (week-level)

- **Week 10 (partial)–11:** Solve Python-sidecar packaging end-to-end (this is consistently the hardest step in Tauri+Python projects — budget real slack here, not just the headline days).
- **Week 12:** Performance pass (thread tuning, model-size defaults, memory profiling under long recordings) + full test-checklist run-through (Section 14) + fix backlog.
- **Week 13 (buffer):** Absorb whatever slipped from earlier phases — this buffer week is a deliberate, not optional, part of the plan.

---

## 13. Risks

| Risk | Why it happens | How to detect it | How to prevent/mitigate it |
|---|---|---|---|
| **Hinglish WER stays stubbornly high on code-switched segments** | No open ASR model is purpose-trained on intra-sentence Hindi-English switching (Section 2) | Track WER separately for monolingual-Hindi, monolingual-English, and code-switched segments in your own test set, not a blended average that hides the problem | Set expectations accordingly (this is a ceiling, not a bug); consider a later fine-tuning pass on your own transcribed data if it matters enough to invest in |
| **Whisper hallucinates on silence/near-silence chunks** | A known Whisper-family failure mode: on very quiet or silent audio it can generate plausible-sounding but fabricated text | Spot-check transcripts of quiet recordings; watch for suspiciously fluent text over segments you know were near-silent | VAD-based silence stripping (Section 3/4) directly reduces exposure by not feeding near-silent audio to the model at all; also consider a no-speech-probability threshold to drop low-confidence segments |
| **Python sidecar packaging breaks on a clean machine** | PyInstaller-style bundling of a full ML stack (torch, ctranslate2, llama-cpp) is fragile — missing shared libraries, platform-specific wheel mismatches, antivirus false positives on unsigned binaries | Test packaged builds on a genuinely clean VM/machine regularly during Phase 5, not just at the end | Start packaging experiments early (a minimal sidecar packaging spike in Phase 1, not deferred to Phase 5) so packaging problems surface while there's still time to redesign around them |
| **Long recordings exhaust RAM** | Loading an entire long audio file (and its full transcript/segment structures) into memory at once | Profile RAM usage against a 2+ hour test recording specifically, not just short clips | Stream/chunk processing (already the architecture, per Section 4) — ensure the implementation actually processes and releases chunk-by-chunk rather than holding the whole file in memory "just in case" |
| **Job orchestrator state corruption on crash** | Partial writes if the app is killed mid-transition | Chaos-test by force-killing the app at random pipeline points (Section 12.2 Day 6–7's own test regimen) | Wrap every state transition in a DB transaction; make every pipeline stage idempotent/re-runnable from its last completed checkpoint |
| **Filler/stammer detection produces false positives that erode trust in the "clean" tier** | Rule-based lexicon matching is inherently imprecise (e.g. "like" as verb vs. filler) | Manual review against real recordings across Phase 2/4 | Keep raw tier always available and clean-tier edits reversible/inspectable (already the non-destructive design, Section 1.4) rather than promising perfection |
| **Local LLM rephrasing subtly changes meaning** | Small instruction-tuned models can over-edit, drop nuance, or occasionally fabricate a smoother-sounding but inaccurate rewrite | Compare rephrased output against clean transcript on a sample set specifically watching for meaning drift, not just fluency | Tight, constrained prompting (Section 8.3); keep clean tier as the "source of truth" and rephrased as clearly labeled as a rewrite, never silently trusted as equally authoritative |
| **Storage growth over months/years** | Indefinite audio retention (as you've specified) at even modest recording volume adds up | Track `data/` folder size growth monthly | Retention-policy settings (Section 5.5) exist from day one even if defaulted to "keep everything" — cheap insurance against a problem that's annoying to retrofit later |
| **Model download friction on first run** | Multi-GB model weights over a potentially slow connection, with a user who explicitly wants an offline-first app being asked to go online once | User reports of a confusing/stuck first-run experience | Clear, resumable download UI with progress and the ability to pick a smaller starter model, explicitly framed as a one-time setup step, not a hidden background surprise |

---

## 14. Testing Strategy

| Area | Approach |
|---|---|
| **Transcription accuracy** | Maintain a small, hand-curated, hand-transcribed test set spanning pure English, pure Hindi, and genuinely code-switched Hinglish clips (your own voice, recorded deliberately for this purpose). Compute WER per category separately — never a single blended number, since it hides exactly the Hinglish weakness you most need visibility into. Re-run this suite after every model or pipeline change. |
| **CPU usage** | Profile wall-clock processing time per minute of audio (a "real-time factor") across model sizes/quantization settings, on your actual target hardware, logged over time so regressions are visible as you add pipeline stages. |
| **RAM usage** | Peak-RAM profiling (e.g. via `tracemalloc`/`psutil` sampling during a full pipeline run) specifically on long recordings (30min, 1hr, 2hr+) — short-clip testing alone will hide memory issues that only appear at scale. |
| **Long recordings** | Dedicated test recordings at 30min/1hr/2hr+ run through the full pipeline end-to-end, checking both correctness (transcript completeness, no dropped chunks at boundaries) and resource behavior. |
| **Corrupted audio** | Deliberately truncate/corrupt test WAV files and confirm the pipeline fails gracefully (clear error, job marked failed, no crash) rather than hanging or silently producing garbage output. |
| **Multilingual speech** | Test set covering Hindi-only, English-only, and mixed segments, each verified for correct language detection behavior (per Section 2.2's auto-detect recommendation) as well as transcription quality. |
| **Hinglish specifically** | Beyond WER, manually review a sample of Hinglish transcripts for *qualitative* failure patterns (does it consistently mangle certain code-switch points? Does it default to one language when it shouldn't?) — patterns that a single aggregate metric won't surface. |
| **Stammer detection** | Deliberately record clips with known, scripted stammer patterns (repeated syllables, repeated words, long pauses) and check detector recall against the known ground truth you created. |
| **Filler detection** | Similar deliberate-recording approach: script clips with known filler words at known positions, check precision (false positives) and recall (missed fillers) against ground truth. |
| **Regression testing** | Every pipeline change gets run against the full accuracy/CPU/RAM test suite before being considered "done" — not just a quick manual smoke test — since this project has enough interacting stages (VAD → ASR → filler/stammer → rephrase) that a change in one can silently degrade another. |

---

## 15. Learning Roadmap

Ordered by dependency — each topic assumes the ones above it.

| # | Topic | Why needed | Est. learning time | Prerequisite | Free resources |
|---|---|---|---|---|---|
| 1 | **Digital audio fundamentals** (sample rate, bit depth, mono/stereo, PCM vs. compressed formats) | Everything from recording to VAD to ASR depends on understanding what you're actually manipulating | 3–5 hours | None | freeCodeCamp / MDN Web Audio explainer articles; "Digital Audio Basics" primers widely available on YouTube from audio-engineering channels |
| 2 | **Python audio libraries** (`sounddevice`, `numpy`/`scipy` for basic DSP) | Direct implementation dependency for Section 4 | 1–2 days (hands-on) | #1 | Official `python-sounddevice` docs + examples; scipy.signal documentation |
| 3 | **How Whisper (and the transformer encoder-decoder ASR family) works, conceptually** | You don't need to derive attention mechanisms, but understanding encoder-decoder ASR at a conceptual level explains *why* chunking, hallucination-on-silence, and language-ID quirks happen — this directly informs Sections 2–4 design choices | 4–6 hours | Basic ML familiarity (assumed, given your background) | OpenAI's original Whisper paper (read the intro/architecture sections, skip the training details if time-constrained); Jay Alammar's illustrated transformer/attention explainers |
| 4 | **faster-whisper / CTranslate2 practical usage** | Direct implementation dependency for the core ASR module | 1 day (hands-on) | #3 | faster-whisper's own GitHub README and examples (unusually well-documented for an OSS project) |
| 5 | **Voice Activity Detection concepts + Silero VAD usage** | Direct implementation dependency for Section 4's highest-impact optimization | 3–4 hours | #2 | Silero VAD's GitHub README/examples; a short conceptual read on energy-based vs. learned VAD approaches |
| 6 | **Quantization basics (int8, GGUF, Q4/Q8 etc.)** | Needed to make informed model-size/quantization trade-offs across both ASR (Section 3) and the local LLM (Section 8) | 3–4 hours | Basic ML familiarity | llama.cpp's own documentation on quantization types; CTranslate2's quantization docs |
| 7 | **Running local LLMs with llama.cpp / llama-cpp-python** | Direct implementation dependency for the rephrase module | 1 day (hands-on) | #6 | llama.cpp GitHub README; llama-cpp-python's official docs |
| 8 | **Prompt engineering for constrained rewriting tasks** | Needed to get reliable, non-hallucinating rephrase output from a small local model | 3–5 hours | #7 | Anthropic's and OpenAI's public prompt-engineering guides (the general principles transfer regardless of which model you end up running locally) |
| 9 | **SQLite practical usage + FTS5** | Direct implementation dependency for Section 5 | 1 day (hands-on) | None (can be learned in parallel with #1–2) | SQLite's own documentation (particularly the FTS5 extension docs, which are thorough and example-heavy) |
| 10 | **Tauri fundamentals (Rust basics you actually need, IPC, sidecar processes)** | Direct implementation dependency for Section 1's shell architecture — this is likely your single biggest new-skill investment on this project if you're coming from a non-Rust background | 1–2 weeks (spread out, hands-on through Phase 1) | General programming background (assumed) | Tauri's official documentation and guide (particularly the "sidecar" and "IPC" sections); "The Rust Book" (official, free) for just enough Rust to be productive in the shell layer — you do not need deep Rust mastery, only enough to write and modify the thin shell/IPC code |
| 11 | **Basic disfluency/stammer research literature (survey level)** | Informs realistic scoping for Section 7 — helps you calibrate what's genuinely achievable offline vs. research-stage | 3–4 hours | #3 | A couple of survey-style papers/blog summaries on speech disfluency detection (searchable via Google Scholar/arXiv; skim for approach categories, not implementation detail) |
| 12 | **Hindi/Hinglish NLP specifics** (transliteration, code-switching challenges, existing Indic ASR landscape) | Directly informs Sections 2, 6, 8 — the single most project-specific learning item on this list | 4–6 hours | None | AI4Bharat's public project pages and papers (Vistaar, IndicWhisper); a general read on code-switching in NLP (widely covered in accessible blog form) |

**Suggested order in practice:** #1 → #2 → #9 (can run parallel to #1–2) → #10 (start early and let it run alongside everything else, since it's the longest pole) → #3 → #4 → #5 → #12 → #6 → #7 → #8 → #11. Starting Tauri/Rust learning in parallel with the audio/Python fundamentals, rather than sequentially after everything else, is the single most time-saving sequencing choice available to you — it's the item most likely to otherwise become a late-project bottleneck.

---

## Must-have vs. nice-to-have summary

**Must-have for a v1 that meets your stated priorities:**
- Two-process Tauri + Python sidecar architecture
- faster-whisper + a Hindi-fine-tuned checkpoint, int8 quantized
- VAD-based silence stripping and chunking
- SQLite + FTS5 storage with the raw/clean/rephrased three-tier transcript model
- Rule-based filler detection; text-repetition + pause-based stammer detection
- Local LLM (llama.cpp) rephrasing with disciplined prompting
- All six core UI pages
- Crash-resilient job orchestration
- The accuracy/CPU/RAM testing discipline from Section 14

**Nice-to-have, sequenced deliberately after v1:**
- AI-based (vs. purely rule-based) filler disambiguation
- False-start/self-correction stammer detection
- Semantic search, speaker diarization, custom vocabulary, encrypted-at-rest storage
- Cloud-API fallback as an explicit opt-in toggle
- Any fine-tuning of your own on collected Hinglish data, once you have enough of it
