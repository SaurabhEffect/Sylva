//! Tauri commands exposed to the user interface.

use crate::bridge::{timeout_for, validate_command, BridgeError, Engine, Status};
use serde_json::{json, Value};
use tauri::State;

#[tauri::command]
pub async fn engine_command(
    engine: State<'_, Engine>,
    command: String,
    payload: Option<Value>,
) -> Result<Value, BridgeError> {
    validate_command(&command)?;
    let params = match payload {
        None | Some(Value::Null) => json!({}),
        Some(object @ Value::Object(_)) => object,
        Some(_) => {
            return Err(BridgeError::new("INVALID_ARGUMENT", "The payload must be an object.")
                .with_details(json!({ "field": "payload" })))
        }
    };
    engine.call(&command, params, timeout_for(&command)).await
}
#[tauri::command]
pub fn engine_status(engine: State<'_, Engine>) -> Status {
    engine.status()
}

#[tauri::command]
pub async fn engine_restart(engine: State<'_, Engine>) -> Result<Status, BridgeError> {
    engine.restart().await
}
