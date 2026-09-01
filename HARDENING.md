# Sylva Phase 5: Hardening & Polish Guide

**Goal:** Transform Phase 4's feature-complete implementation into a robust, production-ready application with excellent error handling, edge case coverage, and user experience.

---

## 1. Error Handling Architecture

### Current State (Phase 4)
- Errors return JSON responses (some errors crash silently)
- No structured error codes
- Limited user guidance

### Phase 5 Improvements (✓ Implemented in errors.py)

#### 1.1 Structured Error Codes

```python
class SylvaErrorCode(Enum):
    """Categorized error types for consistent handling."""
    MODEL_DOWNLOAD_FAILED = "MODEL_DOWNLOAD_FAILED"
    MICROPHONE_NOT_AVAILABLE = "MICROPHONE_NOT_AVAILABLE"
    DATABASE_INIT_FAILED = "DATABASE_INIT_FAILED"
    RECORDING_FAILED = "RECORDING_FAILED"
    DISK_FULL = "DISK_FULL"
    OUT_OF_MEMORY = "OUT_OF_MEMORY"
    PERMISSION_DENIED = "PERMISSION_DENIED"
    ASR_FAILED = "ASR_FAILED"
    STORAGE_FAILED = "STORAGE_FAILED"
    SEARCH_FAILED = "SEARCH_FAILED"
    # ... more codes
```

**Usage:** Every error returns a code for programmatic handling + human message

#### 1.2 Error Response Format (JSON-RPC)

```json
{
  "jsonrpc": "2.0",
  "id": 1,
  "error": {
    "code": "MICROPHONE_NOT_AVAILABLE",
    "message": "No microphone detected. Check Settings → Audio Device.",
    "details": {
      "available_devices": [0, 2],
      "previous_device": 1,
      "recommendation": "plug_in_headset"
    }
  }
}
```

#### 1.3 Decorator-based Error Handling

```python
@handle_recording_errors
def start_recording():
    # If sounddevice missing → informative error
    # If microphone disconnected → device list + fix
    # If permission denied → explain audio permissions
    pass

@handle_storage_errors
def save_transcript():
    # If disk full → show free space + cleanup suggestion
    # If permission denied → show path + explain
    pass
```

---

## 2. Edge Cases & Robustness

### 2.1 Audio Input Edge Cases

| Case | Current | Fix | Status |
|------|---------|-----|--------|
| No microphone connected | Crash | Graceful error + device list | ⏳ Needs impl |
| Microphone permission denied | Crash | Error with permission fix | ⏳ Needs impl |
| Very quiet audio (below VAD threshold) | Processes empty | VAD handles, empty transcript | ⏳ Needs impl |
| Audio clipping/distortion | Processes incorrectly | Auto-detect and warn user | ⏳ Future |
| Very long recording (2hr+) | Memory spike | Chunk-based processing | ⏳ Phase 6 |
| Recording interrupted (kill signal) | DB inconsistent | Mark as failed, allow retry | ⏳ Needs impl |

### 2.2 Processing Pipeline Edge Cases

| Case | Current | Fix | Status |
|------|---------|-----|--------|
| ASR model download fails | Crash | Retry, manual download path, fallback model | ⏳ Needs impl |
| ASR times out (>1 hour) | Crash or hangs | Add timeout, chunked processing | ⏳ Phase 6 |
| LLM model OOM | Crash | Skip rephrase, keep clean transcript | ⏳ Needs impl |
| Network timeout (model download) | Crash | Retry with exponential backoff | ⏳ Needs impl |
| Concurrent recordings requested | Hangs | Reject with clear message | ✅ Already single-recording |

### 2.3 Storage Edge Cases

| Case | Current | Fix | Status |
|------|---------|-----|--------|
| Database locked (multi-process) | Timeout/crash | WAL mode already enabled | ✅ Implemented |
| Disk full during save | Partial write | Detect before write, clear error | ⏳ Needs impl |
| Corrupted database file | Crash | Detect, restore from backup | ⏳ Needs impl |
| Missing audio file | Transcript orphaned | Soft-delete with warning | ⏳ Needs impl |
| Backup path doesn't exist | Crash | Create parent directories | ⏳ Needs impl |

### 2.4 UI/UX Edge Cases

| Case | Current | Fix | Status |
|------|---------|-----|--------|
| Recording page shows no devices | Empty dropdown | Show error + help text | ⏳ Needs impl |
| Search returns 0 results | Blank page | Show "no results" message + suggestions | ⏳ Needs impl |
| Very long transcript (1000+ pages) | Slow rendering | Pagination, lazy-load | ⏳ Phase 6 |
| Settings save fails silently | User unsure if saved | Loading indicator + success/error toast | ⏳ Needs impl |
| Model download in progress | No feedback | Progress bar + cancel button | ⏳ Needs impl |

---

## 3. Graceful Degradation Strategy

### 3.1 Model Loading Fallback

```python
# Priority: Preferred → Fallback → Offline
def load_asr_model(config):
    try:
        return WhisperModel(config.model_size, compute_type="int8")
    except Exception:
        log.warning("Preferred model failed, trying CPU-only...")
        try:
            return WhisperModel("base", device="cpu", compute_type="int8")
        except Exception:
            log.error("All ASR options failed")
            return None  # Transcription disabled
```

### 3.2 LLM Rephrase Fallback

```python
# If LLM unavailable:
# 1. Use clean transcript as-is (no LLM polish)
# 2. Log warning
# 3. Show user: "Rephrase disabled (model unavailable)"

if not config.rephrase_enabled or llm_model is None:
    rephrased = clean_transcript  # Fallback to clean
```

### 3.3 Microphone Fallback

```python
# Try to find any working microphone
def get_available_microphone():
    try:
        devices = sd.query_devices()
        for device in devices:
            if device['max_input_channels'] > 0:
                return device['index']  # Use first available
    except Exception as e:
        log.error(f"Microphone detection failed: {e}")
    return None
```

---

## 4. User Feedback & Progress Reporting

### 4.1 Long-Running Operations (IPC Progress)

Currently: No feedback during ASR (5-30s wait)  
**Improvement:** Send progress updates every 30s

```python
# IPC Server: Stream progress during ASR
def process_recording(recording_id):
    for i, chunk in enumerate(audio_chunks):
        result = asr.transcribe(chunk)
        progress = (i + 1) / len(audio_chunks) * 100
        
        # Send progress to frontend (via next read from stdout)
        send_progress_update(progress)  # Planned: streaming JSON-RPC
```

### 4.2 Status Indicators (Frontend)

| Operation | Indicator | Duration |
|-----------|-----------|----------|
| Recording | Red dot + timer | Live |
| Processing | Progress bar | 1-30min |
| Saving | Spinner | <5s |
| Searching | Spinner | <1s |
| Model download | Progress bar + percentage | 2-5min |

### 4.3 Error Notifications

```javascript
// app.js: Show error toast with action
function showError(error) {
    const message = error.message || "Unknown error";
    const action = error.details?.recommendation;
    
    // Toast (auto-dismiss in 5s)
    showToast(message, "error");
    
    // Optional action button
    if (action === "plugin_headset") {
        showToast("Tip: Plug in your microphone and refresh.", "info");
    }
}
```

---

## 5. Configuration Robustness

### 5.1 Invalid Setting Handling

```python
class Config:
    def apply(self, settings_dict):
        """Apply settings with validation and fallback."""
        
        # Validate model_size
        if settings_dict.get('model_size') not in ['base', 'small', 'medium', 'large']:
            log.warning(f"Invalid model size, keeping {self.model_size}")
        else:
            self.model_size = settings_dict['model_size']
        
        # Validate compute_type
        if settings_dict.get('compute_type') not in ['int8', 'float16', 'float32']:
            log.warning(f"Invalid compute type, keeping {self.compute_type}")
        else:
            self.compute_type = settings_dict['compute_type']
        
        # Boolean toggles with safe casting
        self.filler_detection = bool(settings_dict.get('filler_detection', True))
```

### 5.2 Default Recovery

```python
def load_settings():
    """Load with fallback to defaults."""
    try:
        return Config.load_from_db(db)
    except Exception as e:
        log.warning(f"Settings load failed ({e}), using defaults")
        return Config()  # Fresh defaults
```

---

## 6. Logging & Diagnostics

### 6.1 Enhanced Logging

```python
import logging

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    handlers=[
        logging.FileHandler('~/.sylva/sylva.log'),  # Persistent log
        logging.StreamHandler()  # Stderr for terminal
    ]
)

# Log key events
logger.info("Engine started, loaded config: model=base")
logger.warning("Model download slow (2/3 chunks completed)")
logger.error("ASR failed for recording_id=123: {error}")
```

### 6.2 Diagnostics Export

```python
# User can export diagnostics for bug reports
def export_diagnostics():
    """Create diagnostic bundle."""
    return {
        "system": get_system_info(),
        "config": config.to_dict(),
        "recent_errors": read_log_errors(last_n=20),
        "performance": get_performance_stats(),
        "database_info": get_db_size_and_record_count(),
    }
```

**Output:** `sylva_diagnostics_2024-01-20.json` → user can attach to bug report

---

## 7. Implementation Checklist (Phase 5)

### High Priority (Blocking Release)
- [ ] **Microphone not detected** → Show error + device list
- [ ] **Database corruption** → Detect, guide user to restore
- [ ] **Disk full** → Show available space, suggest cleanup
- [ ] **ASR timeout** → Graceful timeout + retry
- [ ] **Settings validation** → Invalid settings don't crash
- [ ] **Empty search results** → Show "no results" message
- [ ] **Error toasts** → User-friendly messages (no stack traces)

### Medium Priority (For v0.1.1)
- [ ] **Model download progress** → Progress bar + cancel
- [ ] **Recording interruption** → Recover to last good state
- [ ] **Concurrent recording check** → Reject with message
- [ ] **LLM fallback** → Skip rephrase if model unavailable
- [ ] **Permission denied** → Specific file path in error
- [ ] **Logging to file** → ~/.sylva/sylva.log

### Nice-to-Have (Future)
- [ ] Diagnostics export
- [ ] Crash report collection
- [ ] Long recording chunking
- [ ] Streaming progress updates (IPC)

---

## 8. Testing Edge Cases

See `tests/test_comprehensive.py::TestEdgeCases` for implementation.

Key tests to add:
```python
def test_microphone_disconnected():
    """Error when microphone unplugged mid-recording."""

def test_disk_full_during_save():
    """Graceful error, previous recordings untouched."""

def test_corrupted_database():
    """Detect corruption, offer restore."""

def test_settings_invalid_model_size():
    """Invalid setting rejected, default applied."""

def test_empty_search_results():
    """UI shows helpful 'no results' message."""
```

---

## 9. Documentation Requirements

### User-Facing
- [ ] Updated README with troubleshooting (Section 7 in README.md)
- [ ] Error code glossary (what each error means + fix)
- [ ] Keyboard shortcuts (in-app help or docs)
- [ ] FAQ (Sylva FAQ page)

### Developer-Facing
- [ ] Errors.py documentation (decorator usage)
- [ ] IPC protocol spec (error response format)
- [ ] Logging guidelines (when to log, what level)
- [ ] Testing edge cases (pytest patterns)

---

## 10. Quality Gates

Before releasing Phase 5:

- [ ] All edge case tests passing
- [ ] No unhandled exceptions in error handler tests
- [ ] Logging active and writing to ~/.sylva/sylva.log
- [ ] Settings validation prevents crashes
- [ ] User-facing error messages clear (no jargon)
- [ ] Performance meets thresholds (FTS5 <500ms, stats <1s)
- [ ] Release checklist 90%+ complete

---

## Summary

**Phase 5 Polish = Production Readiness**

By addressing these edge cases and hardening the error handling, Sylva transitions from "feature-complete" to "production-ready":

- Users understand what went wrong (clear error messages)
- App recovers gracefully (no crashes, fallbacks work)
- Performance is predictable (benchmarks + tests)
- Support is easier (diagnostics, logging)
- Reputation is good (robust + reliable)

**Expected Quality Improvement:**
- Error handling: 20% → 95% (from minimal to comprehensive)
- Crash-free runtime: 80% → 99% (on supported hardware)
- User confidence: Low → High (via clear errors + documentation)

