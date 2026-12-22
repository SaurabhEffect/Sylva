//! Desktop shell and process bridge for the Python engine.

pub mod bridge;
mod commands;
pub mod launch;
use std::time::Duration;
use tauri::Manager;
use crate::bridge::Engine;

pub fn run() {
    let data_root = launch::resolve_data_root();
    let app = tauri::Builder::default()
        .setup(move |app| {
            let resources = app.path().resource_dir().ok();
            let launch_root = data_root.clone();
            let engine =
                Engine::new(data_root.clone(), move || launch::find_engine(resources.as_deref(), &launch_root));

            let audio = data_root.join("audio");
            std::fs::create_dir_all(&audio)?;
            app.asset_protocol_scope().allow_directory(&audio, true)?;
            app.manage(engine.clone());
            tauri::async_runtime::spawn(async move {
                let _ = engine.ensure_running().await;
            });
            Ok(())
        })
        .invoke_handler(tauri::generate_handler![
            commands::engine_command,
            commands::engine_status,
            commands::engine_restart
        ])
        .build(tauri::generate_context!())
        .expect("Sylva could not create its window");

    app.run(|handle, event| {
        if let tauri::RunEvent::Exit = event {
            if let Some(engine) = handle.try_state::<Engine>() {
                engine.shutdown(Duration::from_secs(5));
            }
        }
    });
}
