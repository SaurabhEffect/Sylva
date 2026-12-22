//! Test the bridge with a controllable fake engine and, when available, the real engine.

use std::path::{Path, PathBuf};
use std::process::Command;
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::Arc;
use std::time::{Duration, Instant};
use serde_json::{json, Value};
use sylva_lib::bridge::{BridgeError, Engine, Limits};
use sylva_lib::launch::{self, LaunchSpec};
const SECOND: Duration = Duration::from_secs(1);

fn python() -> Option<PathBuf> {
    let mut candidates: Vec<PathBuf> = Vec::new();
    if let Ok(explicit) = std::env::var("SYLVA_PYTHON") {
        candidates.push(PathBuf::from(explicit));
    }
    candidates.push(PathBuf::from("python3"));
    candidates.push(PathBuf::from("python"));
    candidates.into_iter().find(|candidate| {
        Command::new(candidate).arg("--version").output().map(|out| out.status.success()).unwrap_or(false)
    })
}

fn engine_required() -> bool {
    std::env::var_os("SYLVA_REQUIRE_ENGINE").is_some()
}

macro_rules! need_python {
    () => {
        match python() {
            Some(python) => python,
            None => {
                assert!(!engine_required(), "SYLVA_REQUIRE_ENGINE is set but there is no Python on this machine");
                eprintln!("skipped: no Python on this machine");
                return;
            }
        }
    };
}

fn scratch(name: &str) -> PathBuf {
    let path = std::env::temp_dir().join(format!("sylva-bridge-{}-{name}", std::process::id()));
    let _ = std::fs::remove_dir_all(&path);
    std::fs::create_dir_all(&path).unwrap();
    path
}

fn spec(python: &Path, env: &[(&str, &str)], cwd: &Path) -> LaunchSpec {
    let script = PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("tests").join("fake_engine.py");
    let mut envs: Vec<(std::ffi::OsString, std::ffi::OsString)> =
        vec![("PYTHONUNBUFFERED".into(), "1".into()), ("PYTHONIOENCODING".into(), "utf-8".into())];
    envs.extend(env.iter().map(|(k, v)| ((*k).into(), (*v).into())));
    LaunchSpec {
        program: python.to_path_buf(),
        args: vec![script.into_os_string()],
        envs,
        cwd: cwd.to_path_buf(),
        description: "the stand-in engine".to_string(),
    }
}

fn fake(python: PathBuf, env: &'static [(&'static str, &'static str)], limits: Limits, name: &str) -> Engine {
    let cwd = scratch(name);
    let root = cwd.join("data");
    Engine::with_limits(root, limits, move || Ok(spec(&python, env, &cwd)))
}

fn quick() -> Limits {
    Limits { ready_timeout: Duration::from_secs(20), max_starts: 4, start_window: Duration::from_secs(60) }
}

async fn ping(engine: &Engine) -> u64 {
    engine.call("ping", json!({}), 10 * SECOND).await.unwrap()["pid"].as_u64().unwrap()
}

fn alive(pid: u64) -> bool {
    if cfg!(windows) {
        let output = Command::new("tasklist")
            .args(["/FI", &format!("PID eq {pid}"), "/FO", "CSV", "/NH"])
            .output();
        return output
            .map(|output| {
                String::from_utf8_lossy(&output.stdout)
                    .lines()
                    .any(|line| line.split(',').any(|field| field.trim_matches('"') == pid.to_string()))
            })
            .unwrap_or(false);
    }
    Command::new("kill").args(["-0", &pid.to_string()]).output().map(|out| out.status.success()).unwrap_or(false)
}

#[tokio::test(flavor = "multi_thread", worker_threads = 4)]
async fn answers_a_request_and_starts_on_demand() {
    let python = need_python!();
    let engine = fake(python, &[], quick(), "basic");
    assert!(!engine.status().running, "nothing starts before it is needed");
    let echoed = engine.call("echo", json!({ "a": 1, "b": [true, null] }), 10 * SECOND).await.unwrap();
    assert_eq!(echoed, json!({ "a": 1, "b": [true, null] }));
    let status = engine.status();
    assert!(status.running && status.pid.is_some() && status.restarts == 0);
    assert!(status.stderr_tail.iter().any(|line| line.contains("fake engine started")));
    engine.shutdown(5 * SECOND);
}

#[tokio::test(flavor = "multi_thread", worker_threads = 4)]
async fn a_slow_request_does_not_hold_up_a_fast_one() {
    let python = need_python!();
    let engine = fake(python, &[], quick(), "overlap");
    ping(&engine).await;
    let started = Instant::now();
    let slow = {
        let engine = engine.clone();
        tokio::spawn(async move { engine.call("sleep", json!({ "seconds": 1.5 }), 10 * SECOND).await })
    };
    tokio::time::sleep(Duration::from_millis(100)).await;
    let fast = engine.call("echo", json!({ "n": 1 }), 10 * SECOND).await.unwrap();
    assert_eq!(fast, json!({ "n": 1 }));
    assert!(started.elapsed() < Duration::from_millis(1200), "the fast answer waited for the slow one");
    assert_eq!(slow.await.unwrap().unwrap(), json!({ "slept": 1.5 }));
    engine.shutdown(5 * SECOND);
}

#[tokio::test(flavor = "multi_thread", worker_threads = 4)]
async fn many_overlapping_requests_each_get_their_own_answer() {
    let python = need_python!();
    let engine = fake(python, &[], quick(), "many");
    let mut tasks = Vec::new();
    for number in 0..200u64 {
        let engine = engine.clone();
        tasks.push(tokio::spawn(async move {
            let answer =
                engine.call("echo", json!({ "number": number, "text": format!("हिन्दी {number}") }), 20 * SECOND).await;
            (number, answer)
        }));
    }
    for task in tasks {
        let (number, answer) = task.await.unwrap();
        assert_eq!(answer.unwrap(), json!({ "number": number, "text": format!("हिन्दी {number}") }));
    }
    assert_eq!(engine.status().restarts, 0);
    engine.shutdown(5 * SECOND);
}

#[tokio::test(flavor = "multi_thread", worker_threads = 4)]
async fn the_first_requests_all_arriving_together_start_exactly_one_engine() {
    let python = need_python!();
    let engine = fake(python, &[("FAKE_START_DELAY", "0.5")], quick(), "cold");
    let mut tasks = Vec::new();
    for _ in 0..12 {
        let engine = engine.clone();
        tasks.push(tokio::spawn(async move { ping(&engine).await }));
    }
    let mut pids = std::collections::BTreeSet::new();
    for task in tasks {
        pids.insert(task.await.unwrap());
    }
    assert_eq!(pids.len(), 1, "{pids:?}");
    assert_eq!(engine.status().restarts, 0);
    engine.shutdown(5 * SECOND);
}

#[tokio::test(flavor = "multi_thread", worker_threads = 4)]
async fn unicode_and_large_answers_arrive_intact() {
    let python = need_python!();
    let engine = fake(python, &[], quick(), "payloads");
    let text = engine.call("unicode", json!({}), 10 * SECOND).await.unwrap();
    assert_eq!(text["text"], "हिन्दी 🎧 नमस्ते");
    let big = engine.call("big", json!({ "kb": 4096 }), 30 * SECOND).await.unwrap();
    assert_eq!(big["text"].as_str().unwrap().len(), 4096 * 1024);
    let large = "ह".repeat(300_000);
    let echoed = engine.call("echo", json!({ "text": large }), 30 * SECOND).await.unwrap();
    assert_eq!(echoed["text"].as_str().unwrap().chars().count(), 300_000);
    engine.shutdown(5 * SECOND);
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn engine_errors_keep_their_code_message_and_details() {
    let python = need_python!();
    let engine = fake(python, &[], quick(), "errors");
    let error = engine.call("fail", json!({}), 10 * SECOND).await.unwrap_err();
    assert_eq!(error, BridgeError::new("NOT_FOUND", "nope").with_details(json!({ "x": 1 })));
    let bare = engine.call("fail_bare", json!({}), 10 * SECOND).await.unwrap_err();
    assert_eq!(
        (bare.code.as_str(), bare.message.as_str(), bare.details.clone()),
        ("ENGINE_ERROR", "bare failure", json!({}))
    );
    let unknown = engine.call("what", json!({}), 10 * SECOND).await.unwrap_err();
    assert_eq!(unknown.code, "UNKNOWN_COMMAND");
    assert!(engine.status().running, "an error answer is not a crash");
    engine.shutdown(5 * SECOND);
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn noise_and_answers_to_nobody_are_ignored() {
    let python = need_python!();
    let engine = fake(python, &[], quick(), "noise");
    let answer = engine.call("noise", json!({}), 10 * SECOND).await.unwrap();
    assert_eq!(answer, json!("after the noise"));
    assert!(engine.status().stderr_tail.iter().any(|line| line.contains("this is not json")));
    assert_eq!(ping(&engine).await, engine.status().pid.unwrap() as u64);
    engine.shutdown(5 * SECOND);
}

#[tokio::test(flavor = "multi_thread", worker_threads = 4)]
async fn a_crash_fails_what_was_waiting_and_the_next_request_starts_a_new_engine() {
    let python = need_python!();
    let engine = fake(python, &[], quick(), "crash");
    let first = ping(&engine).await;
    let waiting = {
        let engine = engine.clone();
        tokio::spawn(async move { engine.call("hang", json!({}), 30 * SECOND).await })
    };
    tokio::time::sleep(Duration::from_millis(200)).await;
    let crash = engine.call("crash", json!({}), 10 * SECOND).await.unwrap_err();
    assert_eq!(crash.code, "ENGINE_UNAVAILABLE");
    assert!(crash.details["stderr_tail"].to_string().contains("about to crash"), "{crash:?}");
    let abandoned = waiting.await.unwrap().unwrap_err();
    assert_eq!(abandoned.code, "ENGINE_UNAVAILABLE");
    let status = engine.status();
    assert!(!status.running);
    assert!(status.last_error.unwrap().contains("exit code 3"));
    let second = ping(&engine).await;
    assert_ne!(first, second);
    assert_eq!(engine.status().restarts, 1);
    assert!(!alive(first));
    engine.shutdown(5 * SECOND);
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn an_engine_that_keeps_crashing_is_left_alone_until_restart_is_asked_for() {
    let python = need_python!();
    let limits = Limits { max_starts: 3, ..quick() };
    let engine = fake(python, &[], limits, "loop");
    for _ in 0..3 {
        let _ = engine.call("crash", json!({}), 10 * SECOND).await;
    }
    let refused = engine.call("ping", json!({}), 10 * SECOND).await.unwrap_err();
    assert_eq!(refused.code, "ENGINE_UNAVAILABLE");
    assert!(refused.message.contains("keeps stopping"), "{}", refused.message);
    assert!(refused.message.contains("Restart engine"));
    let status = engine.restart().await.unwrap();
    assert!(status.running && status.last_error.is_none());
    assert_eq!(ping(&engine).await, engine.status().pid.unwrap() as u64);
    engine.shutdown(5 * SECOND);
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn a_request_that_gets_no_answer_times_out_and_the_engine_carries_on() {
    let python = need_python!();
    let engine = fake(python, &[], quick(), "timeout");
    let pid = ping(&engine).await;
    let started = Instant::now();
    let error = engine.call("hang", json!({}), Duration::from_millis(400)).await.unwrap_err();
    assert_eq!(error.code, "TIMEOUT");
    assert_eq!(error.details["command"], "hang");
    assert!(started.elapsed() < Duration::from_secs(3));
    assert_eq!(ping(&engine).await, pid, "a slow command is not a reason to restart the engine");
    engine.shutdown(5 * SECOND);
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn an_engine_that_never_gets_ready_is_given_up_on() {
    let python = need_python!();
    let limits = Limits { ready_timeout: Duration::from_millis(800), ..quick() };
    let engine = fake(python, &[("FAKE_NEVER_READY", "1")], limits, "never");
    let error = engine.call("ping", json!({}), 10 * SECOND).await.unwrap_err();
    assert_eq!(error.code, "TIMEOUT");
    assert!(error.details["stderr_tail"].to_string().contains("never going to be ready"), "{error:?}");
    tokio::time::sleep(Duration::from_millis(300)).await;
    assert!(!engine.status().running);
    assert!(engine.status().last_error.unwrap().contains("did not start"));
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn an_engine_that_dies_while_starting_is_reported_with_what_it_said() {
    let python = need_python!();
    let engine = fake(python, &[("FAKE_DIE_BEFORE_READY", "1")], quick(), "dies");
    let error = engine.call("ping", json!({}), 10 * SECOND).await.unwrap_err();
    assert_eq!(error.code, "ENGINE_UNAVAILABLE");
    assert!(error.details["stderr_tail"].to_string().contains("something is missing"), "{error:?}");
    assert!(engine.status().last_error.unwrap().contains("exit code 5"));
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn shutdown_asks_the_engine_to_finish_and_waits_for_it() {
    let python = need_python!();
    let engine = fake(python, &[], quick(), "shutdown");
    let pid = ping(&engine).await;
    let started = Instant::now();
    let closing = engine.clone();
    tokio::task::spawn_blocking(move || closing.shutdown(5 * SECOND)).await.unwrap();
    assert!(started.elapsed() < Duration::from_secs(4));
    tokio::time::sleep(Duration::from_millis(200)).await;
    assert!(!alive(pid), "the engine process is still there");
    let status = engine.status();
    assert!(!status.running && status.last_error.is_none(), "closing the app is not an error: {status:?}");
    let refused = engine.call("ping", json!({}), 5 * SECOND).await.unwrap_err();
    assert_eq!(refused.code, "ENGINE_UNAVAILABLE");
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn shutdown_stops_an_engine_that_ignores_the_request() {
    let python = need_python!();
    let limits = Limits { ready_timeout: Duration::from_secs(30), ..quick() };
    let engine = fake(python, &[("FAKE_NEVER_READY", "1")], limits, "stubborn");
    let starting = {
        let engine = engine.clone();
        tokio::spawn(async move { engine.call("ping", json!({}), 10 * SECOND).await })
    };
    tokio::time::sleep(Duration::from_millis(600)).await;
    let pid = engine.status().pid.unwrap() as u64;
    let started = Instant::now();
    let closing = engine.clone();
    tokio::task::spawn_blocking(move || closing.shutdown(Duration::from_millis(500))).await.unwrap();
    assert!(started.elapsed() < Duration::from_secs(3));
    tokio::time::sleep(Duration::from_millis(300)).await;
    assert!(!alive(pid), "it should have been stopped after the grace period");
    assert!(starting.await.unwrap().is_err());
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn restart_gives_a_new_process() {
    let python = need_python!();
    let engine = fake(python, &[], quick(), "restart");
    let first = ping(&engine).await;
    let status = engine.restart().await.unwrap();
    assert!(status.running);
    let second = ping(&engine).await;
    assert_ne!(first, second);
    assert!(!alive(first));
    assert_eq!(engine.status().restarts, 1);
    engine.shutdown(5 * SECOND);
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn a_failing_launcher_is_reported_and_tried_again_next_time() {
    let python = need_python!();
    let attempts = Arc::new(AtomicUsize::new(0));
    let cwd = scratch("launcher");
    let counter = Arc::clone(&attempts);
    let engine = Engine::with_limits(cwd.join("data"), quick(), move || {
        if counter.fetch_add(1, Ordering::SeqCst) == 0 {
            Err(BridgeError::new("ENGINE_UNAVAILABLE", "no engine installed yet"))
        } else {
            Ok(spec(&python, &[], &cwd))
        }
    });
    let error = engine.call("ping", json!({}), 10 * SECOND).await.unwrap_err();
    assert_eq!(error.message, "no engine installed yet");
    assert_eq!(engine.status().last_error.as_deref(), Some("no engine installed yet"));
    ping(&engine).await;
    assert_eq!(attempts.load(Ordering::SeqCst), 2);
    engine.shutdown(5 * SECOND);
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn a_program_that_cannot_be_started_says_so() {
    let cwd = scratch("missing-program");
    let engine = Engine::with_limits(cwd.join("data"), quick(), move || {
        Ok(LaunchSpec {
            program: cwd.join("no-such-engine"),
            args: vec![],
            envs: vec![],
            cwd: cwd.clone(),
            description: "a program that is not there".to_string(),
        })
    });
    let error = engine.call("ping", json!({}), 10 * SECOND).await.unwrap_err();
    assert_eq!(error.code, "ENGINE_UNAVAILABLE");
    assert!(error.message.contains("a program that is not there"), "{}", error.message);
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn only_the_last_stderr_lines_are_kept() {
    let python = need_python!();
    let engine = fake(python, &[], quick(), "stderr");
    engine.call("spam", json!({ "lines": 1000 }), 20 * SECOND).await.unwrap();
    tokio::time::sleep(Duration::from_millis(300)).await;
    let tail = engine.status().stderr_tail;
    assert_eq!(tail.len(), 200);
    assert_eq!(tail.last().unwrap(), "spam line 999");
    assert_eq!(tail.first().unwrap(), "spam line 800");
    engine.shutdown(5 * SECOND);
}

#[tokio::test(flavor = "multi_thread", worker_threads = 4)]
async fn the_real_engine_speaks_the_same_protocol() {
    let python = need_python!();
    let _ = python;
    let root = scratch("real").join("data");
    let spec = match launch::find_engine(None, &root) {
        Ok(spec) => spec,
        Err(error) => {
            assert!(
                !engine_required(),
                "SYLVA_REQUIRE_ENGINE is set but the engine cannot start here: {:?}",
                error.details["searched"]
            );
            eprintln!("skipped: this machine cannot run the engine ({:?})", error.details["searched"]);
            return;
        }
    };
    let engine =
        Engine::with_limits(root.clone(), Limits { ready_timeout: Duration::from_secs(60), ..quick() }, move || {
            Ok(spec.clone())
        });
    let pong = engine.call("ping", json!({}), 30 * SECOND).await.unwrap();
    assert_eq!(pong["status"], "pong");
    assert_eq!(pong["protocol"], 2);
    assert_eq!(pong["pid"].as_u64(), engine.status().pid.map(u64::from));
    let info = engine.call("get_info", json!({}), 30 * SECOND).await.unwrap();
    assert_eq!(PathBuf::from(info["data_root"].as_str().unwrap()), root);
    let prompt = "नमस्ते \"दोस्तों\" 🎧 aaj ka topic";
    let saved =
        engine.call("update_settings", json!({ "settings": { "initial_prompt": prompt } }), 30 * SECOND).await.unwrap();
    assert_eq!(saved["settings"]["initial_prompt"], prompt);
    let again = engine.call("get_settings", json!({}), 30 * SECOND).await.unwrap();
    assert_eq!(again["settings"]["initial_prompt"], prompt);
    let refused =
        engine.call("update_settings", json!({ "settings": { "beam_size": 99 } }), 30 * SECOND).await.unwrap_err();
    assert_eq!(refused.code, "INVALID_ARGUMENT");
    assert_eq!(refused.details["field"], "beam_size");
    let several: Vec<Value> = ping_together(&engine, 20).await;
    assert!(several.iter().all(|value| value["status"] == "pong"));
    let closing = engine.clone();
    tokio::task::spawn_blocking(move || closing.shutdown(10 * SECOND)).await.unwrap();
    assert!(!engine.status().running);
}

async fn ping_together(engine: &Engine, count: usize) -> Vec<Value> {
    let tasks: Vec<_> = (0..count)
        .map(|_| {
            let engine = engine.clone();
            tokio::spawn(async move { engine.call("ping", json!({}), 30 * SECOND).await.unwrap() })
        })
        .collect();
    let mut results = Vec::new();
    for task in tasks {
        results.push(task.await.unwrap());
    }
    results
}
