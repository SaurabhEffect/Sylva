//! Manage the Python engine process and its JSON-line protocol.

use std::collections::{HashMap, VecDeque};
use std::io::{BufRead, BufReader, Read, Write};
use std::path::PathBuf;
use std::process::{Child, ChildStdin, ChildStdout, Command, Stdio};
use std::sync::mpsc::{channel, Sender};
use std::sync::{Arc, Mutex, MutexGuard};
use std::thread;
use std::time::{Duration, Instant};
use serde::Serialize;
use serde_json::{json, Value};
use tokio::sync::oneshot;
use crate::launch::LaunchSpec;

const STDERR_LINES: usize = 200;
const STDERR_LINE_CHARS: usize = 2000;
const RESTART_GRACE: Duration = Duration::from_secs(3);

#[derive(Debug, Clone, Serialize, PartialEq)]
pub struct BridgeError {
    pub code: String,
    pub message: String,
    pub details: Value,
}

impl BridgeError {
    pub fn new(code: &str, message: impl Into<String>) -> Self {
        Self { code: code.to_string(), message: message.into(), details: json!({}) }
    }

    pub fn with_details(mut self, details: Value) -> Self {
        self.details = details;
        self
    }

    pub fn unavailable(message: impl Into<String>, stderr_tail: &[String]) -> Self {
        let tail: Vec<&String> = stderr_tail.iter().rev().take(12).collect::<Vec<_>>().into_iter().rev().collect();
        Self::new("ENGINE_UNAVAILABLE", message).with_details(json!({ "stderr_tail": tail }))
    }
}

impl std::fmt::Display for BridgeError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(f, "[{}] {}", self.code, self.message)
    }
}

impl std::error::Error for BridgeError {}
#[derive(Debug, Clone, Serialize)]
pub struct Status {
    pub running: bool,
    pub pid: Option<u32>,
    pub restarts: u32,
    pub last_error: Option<String>,
    pub stderr_tail: Vec<String>,
    pub data_root: String,
}

#[derive(Debug, Clone, Copy)]
pub struct Limits {
    pub ready_timeout: Duration,
    pub max_starts: usize,
    pub start_window: Duration,
}

impl Default for Limits {
    fn default() -> Self {
        Self { ready_timeout: Duration::from_secs(60), max_starts: 4, start_window: Duration::from_secs(60) }
    }
}

pub fn timeout_for(command: &str) -> Duration {
    match command {
        "ping" => Duration::from_secs(30),
        "import_audio_finish" | "import_audio_path" | "backup" | "restore_backup" | "delete_model" => {
            Duration::from_secs(600)
        }
        _ => Duration::from_secs(60),
    }
}

pub fn validate_command(command: &str) -> Result<(), BridgeError> {
    let plain = !command.is_empty()
        && command.len() <= 64
        && command.chars().all(|c| c.is_ascii_lowercase() || c.is_ascii_digit() || c == '_');
    if plain {
        Ok(())
    } else {
        Err(BridgeError::new("INVALID_ARGUMENT", "The command name is not valid.")
            .with_details(json!({ "field": "command" })))
    }
}

type Launcher = dyn Fn() -> Result<LaunchSpec, BridgeError> + Send + Sync;
type Reply = oneshot::Sender<Result<Value, BridgeError>>;

struct State {
    generation: u64,
    running: bool,
    pid: Option<u32>,
    child: Option<Child>,
    writer: Option<Sender<String>>,
    ready: Option<oneshot::Sender<Result<(), BridgeError>>>,
    pending: HashMap<u64, Reply>,
    next_id: u64,
    starts: VecDeque<Instant>,
    spawns: u32,
    last_error: Option<String>,
    stderr_tail: VecDeque<String>,
    shutting_down: bool,
    stopping: Option<u64>,
    closing: bool,
    stderr_done: u64,
}

struct Inner {
    data_root: PathBuf,
    launcher: Box<Launcher>,
    limits: Limits,
    start_lock: tokio::sync::Mutex<()>,
    state: Mutex<State>,
}

impl Inner {
    fn lock(&self) -> MutexGuard<'_, State> {
        self.state.lock().unwrap_or_else(|poisoned| poisoned.into_inner())
    }

    fn tail(state: &State) -> Vec<String> {
        state.stderr_tail.iter().cloned().collect()
    }

    fn push_stderr(&self, generation: u64, line: &str) {
        let mut state = self.lock();
        if state.generation != generation {
            return;
        }
        if state.stderr_tail.len() >= STDERR_LINES {
            state.stderr_tail.pop_front();
        }
        state.stderr_tail.push_back(line.chars().take(STDERR_LINE_CHARS).collect());
    }

    fn on_ready(&self, generation: u64, message: &Value) {
        let mut state = self.lock();
        if state.generation != generation {
            return;
        }
        state.running = true;
        state.last_error = None;
        if let Some(pid) = message.get("pid").and_then(Value::as_u64) {
            state.pid = Some(pid as u32);
        }
        if let Some(ready) = state.ready.take() {
            let _ = ready.send(Ok(()));
        }
    }

    fn deliver(&self, generation: u64, id: u64, outcome: Result<Value, BridgeError>) {
        let reply = {
            let mut state = self.lock();
            if state.generation != generation {
                return;
            }
            state.pending.remove(&id)
        };
        if let Some(reply) = reply {
            let _ = reply.send(outcome);
        }
    }

    fn on_exit(&self, generation: u64) {
        let (child, pending, ready, expected) = {
            let mut state = self.lock();
            if state.generation != generation {
                return;
            }
            state.running = false;
            state.writer = None;
            state.pid = None;
            state.closing = true;
            let expected = state.shutting_down || state.stopping == Some(generation);
            let pending: Vec<Reply> = state.pending.drain().map(|(_, reply)| reply).collect();
            (state.child.take(), pending, state.ready.take(), expected)
        };

        let code = child.and_then(|mut child| {
            let _ = child.kill(); 
            child.wait().ok().and_then(|status| status.code())
        });
        self.wait_for_stderr(generation);
        let (tail, note) = {
            let mut state = self.lock();
            let note = match code {
                Some(code) => format!(" (exit code {code})"),
                None => String::new(),
            };
            if state.generation == generation && !expected {
                state.last_error = Some(format!("The engine stopped unexpectedly{note}."));
            }
            state.closing = false;
            (Self::tail(&state), note)
        };
        let message = if expected && self.lock().shutting_down {
            "The engine is not running (the app is closing).".to_string()
        } else {
            format!("The engine stopped before it could answer{note}.")
        };
        for reply in pending {
            let _ = reply.send(Err(BridgeError::unavailable(message.clone(), &tail)));
        }
        if let Some(ready) = ready {
            let _ = ready
                .send(Err(BridgeError::unavailable(format!("The engine stopped while it was starting{note}."), &tail)));
        }
    }

    fn wait_for_stderr(&self, generation: u64) {
        let deadline = Instant::now() + Duration::from_millis(500);
        while Instant::now() < deadline {
            if self.lock().stderr_done >= generation {
                return;
            }
            thread::sleep(Duration::from_millis(5));
        }
    }

    fn kill_current(&self) {
        let mut state = self.lock();
        state.stopping = Some(state.generation);
        if let Some(child) = state.child.as_mut() {
            let _ = child.kill();
        }
    }

    fn request_stop(&self) {
        let mut state = self.lock();
        state.stopping = Some(state.generation);
        if let Some(writer) = state.writer.take() {
            let _ = writer.send(json!({ "id": 0, "command": "shutdown" }).to_string());
        }
    }

    fn is_gone(&self) -> bool {
        let state = self.lock();
        state.child.is_none() && !state.closing
    }
}

#[derive(Clone)]
pub struct Engine {
    inner: Arc<Inner>,
}

impl Engine {
    pub fn new(
        data_root: PathBuf,
        launcher: impl Fn() -> Result<LaunchSpec, BridgeError> + Send + Sync + 'static,
    ) -> Self {
        Self::with_limits(data_root, Limits::default(), launcher)
    }

    pub fn with_limits(
        data_root: PathBuf,
        limits: Limits,
        launcher: impl Fn() -> Result<LaunchSpec, BridgeError> + Send + Sync + 'static,
    ) -> Self {
        Self {
            inner: Arc::new(Inner {
                data_root,
                launcher: Box::new(launcher),
                limits,
                start_lock: tokio::sync::Mutex::new(()),
                state: Mutex::new(State {
                    generation: 0,
                    running: false,
                    pid: None,
                    child: None,
                    writer: None,
                    ready: None,
                    pending: HashMap::new(),
                    next_id: 1,
                    starts: VecDeque::new(),
                    spawns: 0,
                    last_error: None,
                    stderr_tail: VecDeque::new(),
                    shutting_down: false,
                    stopping: None,
                    closing: false,
                    stderr_done: 0,
                }),
            }),
        }
    }

    pub fn status(&self) -> Status {
        let state = self.inner.lock();
        Status {
            running: state.running,
            pid: state.pid,
            restarts: state.spawns.saturating_sub(1),
            last_error: state.last_error.clone(),
            stderr_tail: Inner::tail(&state),
            data_root: self.inner.data_root.to_string_lossy().into_owned(),
        }
    }

    pub async fn ensure_running(&self) -> Result<(), BridgeError> {
        if self.inner.lock().running {
            return Ok(());
        }
        let _only_one_start = self.inner.start_lock.lock().await;
        if self.inner.lock().running {
            return Ok(());
        }
        self.start().await
    }

    pub async fn restart(&self) -> Result<Status, BridgeError> {
        let _only_one_start = self.inner.start_lock.lock().await;
        self.inner.lock().shutting_down = false;
        self.inner.request_stop();
        let deadline = Instant::now() + RESTART_GRACE;
        while !self.inner.is_gone() && Instant::now() < deadline {
            tokio::time::sleep(Duration::from_millis(20)).await;
        }
        if !self.inner.is_gone() {
            self.inner.kill_current();
            let deadline = Instant::now() + Duration::from_secs(5);
            while !self.inner.is_gone() && Instant::now() < deadline {
                tokio::time::sleep(Duration::from_millis(20)).await;
            }
        }
        {
            let mut state = self.inner.lock();
            state.starts.clear();
            state.last_error = None;
        }
        self.start().await?;
        Ok(self.status())
    }

    pub async fn call(&self, command: &str, params: Value, timeout: Duration) -> Result<Value, BridgeError> {
        self.ensure_running().await?;
        let (reply_tx, reply_rx) = oneshot::channel();
        let (id, writer) = {
            let mut state = self.inner.lock();
            let Some(writer) = state.writer.clone() else {
                return Err(BridgeError::unavailable("The engine is not running.", &Inner::tail(&state)));
            };
            let id = state.next_id;
            state.next_id += 1;
            state.pending.insert(id, reply_tx);
            (id, writer)
        };
        let line = json!({ "id": id, "command": command, "params": params }).to_string();
        if writer.send(line).is_err() {
            let mut state = self.inner.lock();
            state.pending.remove(&id);
            return Err(BridgeError::unavailable("The engine is not accepting requests.", &Inner::tail(&state)));
        }
        match tokio::time::timeout(timeout, reply_rx).await {
            Ok(Ok(outcome)) => outcome,
            Ok(Err(_dropped)) => {
                let state = self.inner.lock();
                Err(BridgeError::unavailable("The engine stopped before it answered.", &Inner::tail(&state)))
            }
            Err(_elapsed) => {
                let mut state = self.inner.lock();
                state.pending.remove(&id);
                Err(BridgeError::new(
                    "TIMEOUT",
                    format!("The engine did not answer '{command}' within {} seconds.", timeout.as_secs().max(1)),
                )
                .with_details(json!({ "command": command, "timeout_seconds": timeout.as_secs_f64() })))
            }
        }
    }

    pub fn shutdown(&self, grace: Duration) {
        self.inner.lock().shutting_down = true;
        self.inner.request_stop();
        let deadline = Instant::now() + grace;
        while !self.inner.is_gone() {
            if Instant::now() >= deadline {
                self.inner.kill_current();
                let last_chance = Instant::now() + Duration::from_secs(2);
                while !self.inner.is_gone() && Instant::now() < last_chance {
                    thread::sleep(Duration::from_millis(10));
                }
                return;
            }
            thread::sleep(Duration::from_millis(20));
        }
    }

    async fn start(&self) -> Result<(), BridgeError> {
        let deadline = Instant::now() + Duration::from_secs(3);
        while self.inner.lock().closing && Instant::now() < deadline {
            tokio::time::sleep(Duration::from_millis(5)).await;
        }
        let ready = self.spawn()?;
        match tokio::time::timeout(self.inner.limits.ready_timeout, ready).await {
            Ok(Ok(outcome)) => outcome,
            Ok(Err(_dropped)) => {
                let state = self.inner.lock();
                Err(BridgeError::unavailable("The engine stopped while it was starting.", &Inner::tail(&state)))
            }
            Err(_elapsed) => {
                self.inner.kill_current();
                let seconds = self.inner.limits.ready_timeout.as_secs_f64();
                let message = format!("The engine did not start within {seconds:.0} seconds.");
                let tail = {
                    let mut state = self.inner.lock();
                    state.last_error = Some(message.clone());
                    Inner::tail(&state)
                };
                Err(BridgeError::new("TIMEOUT", message).with_details(json!({ "stderr_tail": tail })))
            }
        }
    }

    fn spawn(&self) -> Result<oneshot::Receiver<Result<(), BridgeError>>, BridgeError> {
        let inner = &self.inner;
        if inner.lock().shutting_down {
            return Err(BridgeError::unavailable("The app is closing.", &[]));
        }
        let spec = (inner.launcher)().inspect_err(|error| {
            inner.lock().last_error = Some(error.message.clone());
        })?;

        let mut state = inner.lock();
        let now = Instant::now();
        while state.starts.front().is_some_and(|started| now.duration_since(*started) > inner.limits.start_window) {
            state.starts.pop_front();
        }
        if state.starts.len() >= inner.limits.max_starts {
            let message = format!(
                "The engine keeps stopping ({} starts in {} seconds), so it was not started again. \
                 Use Restart engine once the cause is fixed.",
                state.starts.len(),
                inner.limits.start_window.as_secs()
            );
            return Err(BridgeError::unavailable(message, &Inner::tail(&state)));
        }
        state.starts.push_back(now);

        let mut command = Command::new(&spec.program);
        command
            .args(&spec.args)
            .current_dir(&spec.cwd)
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped());
        for (key, value) in &spec.envs {
            command.env(key, value);
        }
        #[cfg(windows)]
        {
            use std::os::windows::process::CommandExt;
            command.creation_flags(0x0800_0000); 
        }
        let mut child = command.spawn().map_err(|error| {
            let message = format!("Could not start the engine ({}): {error}", spec.description);
            state.last_error = Some(message.clone());
            BridgeError::unavailable(message, &[]).with_details(json!({ "program": spec.program }))
        })?;
        let stdin = child.stdin.take().expect("stdin was piped");
        let stdout = child.stdout.take().expect("stdout was piped");
        let stderr = child.stderr.take().expect("stderr was piped");
        state.generation += 1;
        let generation = state.generation;
        state.spawns += 1;
        state.pid = Some(child.id());
        state.child = Some(child);
        state.running = false;
        state.stderr_tail.clear();
        let (line_tx, line_rx) = channel::<String>();
        state.writer = Some(line_tx);
        let (ready_tx, ready_rx) = oneshot::channel();
        state.ready = Some(ready_tx);
        drop(state);
        let reader = Arc::clone(inner);
        thread_named("engine-stdout", move || read_stdout(reader, generation, stdout));
        let reader = Arc::clone(inner);
        thread_named("engine-stderr", move || read_stderr(reader, generation, stderr));
        thread_named("engine-stdin", move || write_stdin(line_rx, stdin));
        Ok(ready_rx)
    }
}

fn thread_named(name: &str, work: impl FnOnce() + Send + 'static) {
    let _ = thread::Builder::new().name(name.to_string()).spawn(work);
}

fn read_stdout(inner: Arc<Inner>, generation: u64, stdout: ChildStdout) {
    let mut reader = BufReader::with_capacity(64 * 1024, stdout);
    let mut buffer = Vec::new();
    loop {
        buffer.clear();
        match reader.read_until(b'\n', &mut buffer) {
            Ok(0) | Err(_) => break,
            Ok(_) => {}
        }
        let text = String::from_utf8_lossy(&buffer);
        let text = text.trim();
        if text.is_empty() {
            continue;
        }
        let Ok(mut message) = serde_json::from_str::<Value>(text) else {
            inner.push_stderr(generation, &format!("(stdout) {text}"));
            continue;
        };
        if message.get("event").and_then(Value::as_str) == Some("ready") {
            inner.on_ready(generation, &message);
            continue;
        }
        let Some(id) = message.get("id").and_then(Value::as_u64) else {
            continue; 
        };
        let outcome = if message.get("ok").and_then(Value::as_bool) == Some(true) {
            Ok(message.get_mut("result").map(Value::take).unwrap_or(Value::Null))
        } else {
            let code = message.get("error_code").and_then(Value::as_str).unwrap_or("ENGINE_ERROR").to_string();
            let text =
                message.get("error").and_then(Value::as_str).unwrap_or("The engine reported an error.").to_string();
            let details = message.get_mut("details").map(Value::take).filter(|d| !d.is_null()).unwrap_or(json!({}));
            Err(BridgeError { code, message: text, details })
        };
        inner.deliver(generation, id, outcome);
    }
    inner.on_exit(generation);
}

fn read_stderr(inner: Arc<Inner>, generation: u64, mut stderr: impl Read) {
    let mut reader = BufReader::new(&mut stderr);
    let mut buffer = Vec::new();
    loop {
        buffer.clear();
        match reader.read_until(b'\n', &mut buffer) {
            Ok(0) | Err(_) => break,
            Ok(_) => {}
        }
        let line = String::from_utf8_lossy(&buffer);
        let line = line.trim_end();
        if line.is_empty() {
            continue;
        }
        if cfg!(debug_assertions) {
            eprintln!("[engine] {line}");
        }
        inner.push_stderr(generation, line);
    }
    let mut state = inner.lock();
    state.stderr_done = state.stderr_done.max(generation);
}

fn write_stdin(lines: std::sync::mpsc::Receiver<String>, mut stdin: ChildStdin) {
    for line in lines {
        let written = stdin.write_all(line.as_bytes()).and_then(|_| stdin.write_all(b"\n")).and_then(|_| stdin.flush());
        if written.is_err() {
            break;
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn timeouts_follow_the_protocol_document() {
        assert_eq!(timeout_for("ping"), Duration::from_secs(30));
        for slow in ["import_audio_finish", "import_audio_path", "backup", "restore_backup", "delete_model"] {
            assert_eq!(timeout_for(slow), Duration::from_secs(600), "{slow}");
        }
        assert_eq!(timeout_for("list_recordings"), Duration::from_secs(60));
        assert_eq!(timeout_for("anything_else"), Duration::from_secs(60));
    }

    #[test]
    fn only_plain_command_names_get_through() {
        for good in ["ping", "list_recordings", "import_audio_chunk", "a1"] {
            assert!(validate_command(good).is_ok(), "{good}");
        }
        for bad in ["", "Ping", "list recordings", "a;b", "../x", "ping\n", "é", &"x".repeat(65)] {
            assert_eq!(validate_command(bad).unwrap_err().code, "INVALID_ARGUMENT", "{bad:?}");
        }
    }

    #[test]
    fn errors_serialize_as_the_object_the_ui_expects() {
        let error = BridgeError::new("TIMEOUT", "slow").with_details(json!({ "command": "ping" }));
        assert_eq!(
            serde_json::to_value(&error).unwrap(),
            json!({ "code": "TIMEOUT", "message": "slow", "details": { "command": "ping" } })
        );
        let plain = serde_json::to_value(BridgeError::new("X", "y")).unwrap();
        assert_eq!(plain["details"], json!({}));
    }

    #[test]
    fn unavailable_keeps_only_the_last_lines_of_stderr() {
        let lines: Vec<String> = (0..40).map(|n| format!("line {n}")).collect();
        let error = BridgeError::unavailable("gone", &lines);
        let tail = error.details["stderr_tail"].as_array().unwrap();
        assert_eq!(tail.len(), 12);
        assert_eq!(tail[11], "line 39");
        assert_eq!(tail[0], "line 28");
    }
}
