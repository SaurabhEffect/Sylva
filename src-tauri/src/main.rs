#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

use serde_json::{json, Value};
use std::io::{BufRead, BufReader, Write};
use std::path::PathBuf;
use std::process::{Child, ChildStdin, ChildStdout, Command, Stdio};
use std::sync::Mutex;
use tauri::Manager;

fn resolve_python() -> Result<PathBuf, String> {
    if let Ok(path) = std::env::var("SYLVA_PYTHON") {
        let candidate = PathBuf::from(path);
        if candidate.is_absolute() && candidate.exists() {
            return Ok(candidate);
        }
    }

    let root = PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("..");
    let venv_python = root.join(".venv").join("bin").join("python");
    if venv_python.exists() {
        return Ok(venv_python);
    }

    for candidate in ["python3", "python"] {
        if Command::new(candidate).arg("--version").output().is_ok() {
            return Ok(PathBuf::from(candidate));
        }
    }

    Err("Python interpreter not found. Install Python 3 or create the project virtual environment at .venv/bin/python".to_string())
}

struct Engine {
    child: Child,
    stdin: ChildStdin,
    stdout: BufReader<ChildStdout>,
}

impl Engine {
    fn start() -> Result<Self, String> {
        let root = PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("..");
        let python = resolve_python()?;
        let mut command = Command::new(python);
        command.args(["-m", "engine.ipc_server"])
            .current_dir(&root)
            .env("PYTHONPATH", root.join("engine"))
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::inherit());
        let mut child = command.spawn().map_err(|error| format!("cannot start Python engine: {error}"))?;
        let stdin = child.stdin.take().ok_or("engine stdin unavailable")?;
        let stdout = child.stdout.take().ok_or("engine stdout unavailable")?;
        Ok(Self { child, stdin, stdout: BufReader::new(stdout) })
    }

    fn request(&mut self, request: Value) -> Result<Value, String> {
        serde_json::to_writer(&mut self.stdin, &request).map_err(|error| error.to_string())?;
        self.stdin.write_all(b"\n").map_err(|error| error.to_string())?;
        self.stdin.flush().map_err(|error| error.to_string())?;
        let mut response = String::new();
        self.stdout.read_line(&mut response).map_err(|error| error.to_string())?;
        if response.is_empty() { return Err("Python engine exited unexpectedly".into()); }
        let value: Value = serde_json::from_str(&response).map_err(|error| error.to_string())?;
        if value["ok"] == false { return Err(value["error"].as_str().unwrap_or("engine request failed").into()); }
        Ok(value["result"].clone())
    }
}

impl Drop for Engine {
    fn drop(&mut self) { let _ = self.child.kill(); }
}

#[tauri::command]
fn engine_command(state: tauri::State<'_, Mutex<Engine>>, command: String, args: Value) -> Result<Value, String> {
    let mut engine = state.lock().map_err(|_| "engine lock poisoned".to_string())?;
    let mut request = json!({"command": command});
    if let Some(object) = args.as_object() {
        for (key, value) in object { request[key] = value.clone(); }
    }
    engine.request(request)
}

fn main() {
    tauri::Builder::default()
        .setup(|app| {
            app.manage(Mutex::new(Engine::start().map_err(std::io::Error::other)?));
            Ok(())
        })
        .invoke_handler(tauri::generate_handler![engine_command])
        .run(tauri::generate_context!())
        .expect("error while running Sylva");
}
