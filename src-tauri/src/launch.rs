//! Locate and start the bundled engine or the development Python package.

use crate::bridge::BridgeError;
use serde_json::json;
use std::ffi::OsString;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};

#[derive(Debug, Clone)]
pub struct LaunchSpec {
    pub program: PathBuf,
    pub args: Vec<OsString>,
    pub envs: Vec<(OsString, OsString)>,
    pub cwd: PathBuf,
    pub description: String,
}

#[cfg(windows)]
const ENGINE_FILE: &str = "sylva-engine.exe";
#[cfg(not(windows))]
const ENGINE_FILE: &str = "sylva-engine";

fn env_text(name: &str) -> Option<String> {
    std::env::var(name).ok().map(|value| value.trim().to_string()).filter(|value| !value.is_empty())
}

fn expand_home(text: &str) -> PathBuf {
    if text == "~" || text.starts_with("~/") || text.starts_with("~\\") {
        if let Some(home) = home_dir() {
            return home.join(text[1..].trim_start_matches(['/', '\\']));
        }
    }
    PathBuf::from(text)
}

fn home_dir() -> Option<PathBuf> {
    let variable = if cfg!(windows) { "USERPROFILE" } else { "HOME" };
    env_text(variable).map(PathBuf::from)
}

pub fn resolve_data_root() -> PathBuf {
    if let Some(explicit) = env_text("SYLVA_DATA_ROOT") {
        return expand_home(&explicit);
    }
    if let Ok(current) = std::env::current_dir() {
        let legacy = current.join("data");
        if legacy.join("db").join("app.db").exists() {
            return legacy;
        }
    }
    if cfg!(windows) {
        let base = env_text("APPDATA")
            .map(PathBuf::from)
            .or_else(|| home_dir().map(|home| home.join("AppData").join("Roaming")))
            .unwrap_or_else(|| PathBuf::from("."));
        return base.join("Sylva");
    }
    home_dir().unwrap_or_else(|| PathBuf::from(".")).join(".sylva")
}

fn checkout() -> PathBuf {
    Path::new(env!("CARGO_MANIFEST_DIR")).parent().map(Path::to_path_buf).unwrap_or_default()
}

fn common_environment(data_root: &Path) -> Vec<(OsString, OsString)> {
    vec![
        ("SYLVA_DATA_ROOT".into(), data_root.as_os_str().to_owned()),
        ("PYTHONUTF8".into(), "1".into()),
        ("PYTHONIOENCODING".into(), "utf-8".into()),
        ("PYTHONUNBUFFERED".into(), "1".into()),
    ]
}

pub fn find_engine(resource_dir: Option<&Path>, data_root: &Path) -> Result<LaunchSpec, BridgeError> {
    let _ = std::fs::create_dir_all(data_root);
    let mut searched: Vec<String> = Vec::new();
    let mut environment = common_environment(data_root);
    if let Some(path) = env_text("SYLVA_ENGINE") {
        let program = expand_home(&path);
        if program.is_file() {
            return Ok(LaunchSpec {
                description: format!("the engine at {}", program.display()),
                program,
                args: vec![],
                envs: environment,
                cwd: data_root.to_path_buf(),
            });
        }
        searched.push(format!("SYLVA_ENGINE={path} (not a file)"));
    }

    if let Some(resources) = resource_dir {
        let program = resources.join("sidecar").join(ENGINE_FILE);
        if program.is_file() {
            return Ok(LaunchSpec {
                description: "the engine that comes with the app".to_string(),
                program,
                args: vec![],
                envs: environment,
                cwd: data_root.to_path_buf(),
            });
        }
        searched.push(format!("{} (not found)", program.display()));
    }

    let source = checkout().join("engine");
    if source.join("engine").join("__init__.py").is_file() {
        let existing = std::env::var_os("PYTHONPATH").unwrap_or_default();
        let mut paths = vec![source.clone()];
        paths.extend(std::env::split_paths(&existing));
        if let Ok(joined) = std::env::join_paths(paths) {
            environment.push(("PYTHONPATH".into(), joined));
        }
    }

    let mut interpreters: Vec<PathBuf> = Vec::new();
    if let Some(path) = env_text("SYLVA_PYTHON") {
        interpreters.push(expand_home(&path));
    }
    let venv = checkout().join(".venv");
    interpreters.push(if cfg!(windows) {
        venv.join("Scripts").join("python.exe")
    } else {
        venv.join("bin").join("python")
    });
    interpreters.push(PathBuf::from("python3"));
    interpreters.push(PathBuf::from("python"));

    for python in interpreters {
        match can_run_engine(&python, &environment) {
            Ok(()) => {
                return Ok(LaunchSpec {
                    description: format!("Python at {}", python.display()),
                    program: python,
                    args: vec!["-m".into(), "engine".into()],
                    envs: environment,
                    cwd: data_root.to_path_buf(),
                })
            }
            Err(reason) => searched.push(format!("{}: {reason}", python.display())),
        }
    }

    Err(BridgeError::new(
        "ENGINE_UNAVAILABLE",
        "Sylva's engine was not found. Reinstall the app. If you run Sylva from the source code, create a virtual \
         environment in the repository (.venv) and install the engine into it with: pip install -e \"engine[asr,audio]\"",
    )
    .with_details(json!({ "searched": searched, "stderr_tail": [] })))
}

fn can_run_engine(python: &Path, environment: &[(OsString, OsString)]) -> Result<(), String> {
    let mut command = Command::new(python);
    command.args(["-c", "import engine"]).stdin(Stdio::null()).stdout(Stdio::null()).stderr(Stdio::piped());
    for (key, value) in environment {
        command.env(key, value);
    }
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        command.creation_flags(0x0800_0000);
    }
    let output = command.output().map_err(|error| format!("cannot be started ({error})"))?;
    if output.status.success() {
        return Ok(());
    }
    let stderr = String::from_utf8_lossy(&output.stderr);
    let last = stderr.lines().rev().find(|line| !line.trim().is_empty()).unwrap_or("it exited with an error");
    Err(format!("cannot import the engine ({})", last.trim()))
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::Mutex;
    static ENVIRONMENT: Mutex<()> = Mutex::new(());
    struct Scoped {
        saved: Vec<(&'static str, Option<std::ffi::OsString>)>,
    }

    impl Scoped {
        fn set(pairs: &[(&'static str, Option<&str>)]) -> Self {
            let saved = pairs.iter().map(|(name, _)| (*name, std::env::var_os(name))).collect();
            for (name, value) in pairs {
                match value {
                    Some(value) => std::env::set_var(name, value),
                    None => std::env::remove_var(name),
                }
            }
            Self { saved }
        }
    }

    impl Drop for Scoped {
        fn drop(&mut self) {
            for (name, value) in self.saved.drain(..) {
                match value {
                    Some(value) => std::env::set_var(name, value),
                    None => std::env::remove_var(name),
                }
            }
        }
    }

    fn scratch(name: &str) -> PathBuf {
        let path = std::env::temp_dir().join(format!("sylva-launch-{}-{name}", std::process::id()));
        let _ = std::fs::remove_dir_all(&path);
        std::fs::create_dir_all(&path).unwrap();
        path
    }

    #[test]
    fn the_environment_variable_decides_the_data_folder() {
        let _turn = ENVIRONMENT.lock().unwrap_or_else(|e| e.into_inner());
        let _env = Scoped::set(&[("SYLVA_DATA_ROOT", Some("/somewhere/else"))]);
        assert_eq!(resolve_data_root(), PathBuf::from("/somewhere/else"));
    }

    #[test]
    fn a_tilde_in_the_variable_means_the_home_folder() {
        let _turn = ENVIRONMENT.lock().unwrap_or_else(|e| e.into_inner());
        let home = if cfg!(windows) { "USERPROFILE" } else { "HOME" };
        let _env = Scoped::set(&[("SYLVA_DATA_ROOT", Some("~/notes/sylva")), (home, Some("/home/someone"))]);
        assert_eq!(resolve_data_root(), PathBuf::from("/home/someone").join("notes/sylva"));
    }

    #[test]
    fn blank_means_not_set_and_the_standard_folder_is_used() {
        let _turn = ENVIRONMENT.lock().unwrap_or_else(|e| e.into_inner());
        let cwd = scratch("blank");
        let previous = std::env::current_dir().unwrap();
        std::env::set_current_dir(&cwd).unwrap();
        let (home_name, home) =
            if cfg!(windows) { ("USERPROFILE", "C:\\Users\\someone") } else { ("HOME", "/home/someone") };
        let _env =
            Scoped::set(&[("SYLVA_DATA_ROOT", Some("   ")), (home_name, Some(home)), ("APPDATA", Some("C:\\Roaming"))]);
        let resolved = resolve_data_root();
        std::env::set_current_dir(previous).unwrap();
        if cfg!(windows) {
            assert_eq!(resolved, PathBuf::from("C:\\Roaming").join("Sylva"));
        } else {
            assert_eq!(resolved, PathBuf::from("/home/someone").join(".sylva"));
        }
    }

    #[test]
    fn a_data_folder_next_to_the_program_is_kept_when_it_already_has_a_database() {
        let _turn = ENVIRONMENT.lock().unwrap_or_else(|e| e.into_inner());
        let cwd = scratch("legacy");
        std::fs::create_dir_all(cwd.join("data").join("db")).unwrap();
        std::fs::write(cwd.join("data").join("db").join("app.db"), b"x").unwrap();
        let previous = std::env::current_dir().unwrap();
        std::env::set_current_dir(&cwd).unwrap();
        let _env = Scoped::set(&[("SYLVA_DATA_ROOT", None)]);
        let resolved = resolve_data_root();
        std::env::set_current_dir(previous).unwrap();
        assert!(resolved.ends_with("data") && resolved.join("db").join("app.db").exists(), "{resolved:?}");
    }

    #[test]
    fn a_ready_made_engine_wins_over_everything() {
        let _turn = ENVIRONMENT.lock().unwrap_or_else(|e| e.into_inner());
        let folder = scratch("ready-made");
        let program = folder.join(ENGINE_FILE);
        std::fs::write(&program, b"").unwrap();
        let _env = Scoped::set(&[("SYLVA_ENGINE", Some(program.to_str().unwrap()))]);
        let spec = find_engine(Some(&folder), &folder.join("data")).unwrap();
        assert_eq!(spec.program, program);
        assert!(spec.args.is_empty());
        let value = |name: &str| spec.envs.iter().find(|(key, _)| key == name).map(|(_, v)| v.clone());
        assert_eq!(value("SYLVA_DATA_ROOT").unwrap(), folder.join("data").as_os_str());
        assert_eq!(value("PYTHONUTF8").unwrap(), "1");
        assert_eq!(value("PYTHONIOENCODING").unwrap(), "utf-8");
    }

    #[test]
    fn the_engine_that_comes_with_the_app_is_found_in_the_resources() {
        let _turn = ENVIRONMENT.lock().unwrap_or_else(|e| e.into_inner());
        let resources = scratch("resources");
        std::fs::create_dir_all(resources.join("sidecar")).unwrap();
        std::fs::write(resources.join("sidecar").join(ENGINE_FILE), b"").unwrap();
        let _env = Scoped::set(&[("SYLVA_ENGINE", None)]);
        let spec = find_engine(Some(&resources), &resources.join("data")).unwrap();
        assert_eq!(spec.program, resources.join("sidecar").join(ENGINE_FILE));
        assert!(spec.description.contains("comes with the app"));
    }

    #[test]
    fn a_missing_engine_is_explained_with_what_was_tried() {
        let _turn = ENVIRONMENT.lock().unwrap_or_else(|e| e.into_inner());
        let nowhere = scratch("nothing");
        let _env = Scoped::set(&[
            ("SYLVA_ENGINE", Some("/definitely/not/here")),
            ("SYLVA_PYTHON", Some("/definitely/not/python")),
            ("PATH", Some("")),
        ]);
        let error = find_engine(Some(&nowhere), &nowhere.join("data")).unwrap_err();
        assert_eq!(error.code, "ENGINE_UNAVAILABLE");
        assert!(error.message.contains("engine was not found"));
        let searched = error.details["searched"].as_array().unwrap();
        assert!(searched.iter().any(|line| line.as_str().unwrap().contains("SYLVA_ENGINE")));
        assert!(searched.iter().any(|line| line.as_str().unwrap().contains("/definitely/not/python")));
    }
}
