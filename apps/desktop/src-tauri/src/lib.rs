use std::path::Path;

#[tauri::command]
fn open_local_file(path: String) -> Result<(), String> {
    let candidate = Path::new(&path);
    if !candidate.is_file() {
        return Err(format!("File does not exist: {path}"));
    }
    open::that(candidate).map_err(|error| error.to_string())
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    tauri::Builder::default()
        .plugin(tauri_plugin_shell::init())
        .plugin(tauri_plugin_dialog::init())
        .invoke_handler(tauri::generate_handler![open_local_file])
        .run(tauri::generate_context!())
        .expect("error while running CCWerner");
}
