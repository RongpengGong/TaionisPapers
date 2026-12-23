#![cfg_attr(
    all(not(debug_assertions), target_os = "windows"),
    windows_subsystem = "windows"
)]

#[cfg(target_os = "macos")]
mod appkit;
mod bridge;
#[cfg(target_os = "macos")]
mod chrome;
mod exit;
mod menu;
mod placement;
mod service;
#[cfg(target_os = "macos")]
mod terminal;
mod windows;

use bridge::Origin;
use serde_json::json;
use service::{Reader, Ready, Service};
use std::ffi::OsString;
use std::path::Path;
use std::process::Command;
use std::sync::atomic::{AtomicBool, Ordering};
use tauri::{ipc::CapabilityBuilder, AppHandle, Manager, RunEvent, WindowEvent};

struct Shell {
    service: Service,
    ready: Ready,
    auth: String,
    origin: Origin,
    bridge_ready: AtomicBool,
    quit: exit::Guard,
    #[cfg(target_os = "macos")]
    terminals: terminal::Sessions,
}

fn targets_desktop(args: &[OsString]) -> bool {
    let mut args = args.iter();
    while let Some(arg) = args.next() {
        match arg.to_str().unwrap_or("") {
            "--config" => {
                if args.next().is_none() {
                    return false;
                }
            }
            "-v" | "--verbose" | "app" | "--background" | "--no-tray" => {}
            option if option.starts_with("--config=") => {}
            _ => return false,
        }
    }
    true
}

fn cli(executable: &Path, args: &[OsString]) -> std::io::Result<()> {
    if args.iter().any(|a| a == "--check-native") {
        println!(
            "Taionis Papers {} desktop: Rust + Tauri {}",
            env!("CARGO_PKG_VERSION"),
            tauri::VERSION
        );
    }
    let mut command = Command::new(executable);
    command.args(args);
    #[cfg(unix)]
    {
        use std::os::unix::process::CommandExt;
        Err(command.exec())
    }
    #[cfg(not(unix))]
    std::process::exit(command.status()?.code().unwrap_or(1))
}

fn listen(app: AppHandle, mut reader: Reader) {
    while let Ok(event) = service::receive(&mut reader) {
        if app
            .state::<Shell>()
            .service
            .stopping
            .load(Ordering::Acquire)
        {
            return;
        }
        match event["type"].as_str() {
            Some("show") => {
                if let Some(window) = app.get_webview_window("main") {
                    windows::raise(&window);
                }
            }
            Some("toast") => {
                if let (Some(text), Some(window)) =
                    (event["text"].as_str(), app.get_webview_window("main"))
                {
                    let _ = window.eval(format!("window.pmToast?.({})", json!(text)));
                }
            }
            Some("quit") => {
                app.exit(0);
                return;
            }
            _ => {}
        }
    }
    if !app
        .state::<Shell>()
        .service
        .stopping
        .load(Ordering::Acquire)
    {
        eprintln!("Library service exited unexpectedly");
        app.exit(1);
    }
}

fn desktop(
    service: Service,
    ready: Ready,
    reader: Reader,
) -> Result<(), Box<dyn std::error::Error>> {
    let origin = Origin::parse(&ready.origin)?;
    let shell = Shell {
        service,
        ready,
        origin,
        auth: uuid::Uuid::new_v4().simple().to_string(),
        bridge_ready: AtomicBool::new(false),
        quit: exit::Guard::default(),
        #[cfg(target_os = "macos")]
        terminals: Default::default(),
    };
    let app = tauri::Builder::default()
        .manage(shell)
        .plugin(tauri_plugin_dialog::init())
        .invoke_handler(tauri::generate_handler![bridge::native_action])
        .on_menu_event(menu::handle)
        .setup(move |app| {
            let state = app.state::<Shell>();
            app.add_capability(
                CapabilityBuilder::new("local-library")
                    .local(false)
                    .remote(format!("{}/*", state.ready.origin))
                    .windows(windows::WINDOWS)
                    .permission("allow-native-action"),
            )?;
            app.set_menu(menu::build(app.handle(), &state.ready)?)?;
            #[cfg(windows)]
            if !std::env::args_os().any(|arg| arg == "--no-tray") {
                menu::tray(app.handle(), &state.ready)?;
            }
            windows::show(app.handle(), "main", None)?;
            let handle = app.handle().clone();
            std::thread::Builder::new()
                .name("library-events".into())
                .spawn(move || listen(handle, reader))?;
            Ok(())
        })
        .on_window_event(|w, event| {
            let state = w.state::<Shell>();
            if state.service.stopping.load(Ordering::Acquire) {
                return;
            }
            match event {
                #[cfg(target_os = "macos")]
                WindowEvent::Destroyed if w.label() == "workbench" => state.terminals.stop_all(),
                WindowEvent::CloseRequested { api, .. } => {
                    if let Some(webview) = w.get_webview_window(w.label()) {
                        windows::save_size(&webview);
                    }
                    if w.label() == "main" {
                        api.prevent_close();
                        let _ = w.hide();
                    } else if windows::auxiliary(w.label()) || w.label() == "workbench" {
                        if let Some(webview) = w.get_webview_window(w.label()) {
                            if webview.eval("window.pmDesktop?.finishClose()").is_ok() {
                                api.prevent_close();
                            }
                        }
                    }
                }
                WindowEvent::Focused(active) => {
                    let _ = state.service.send(json!({"type":"focus", "active":active}));
                }
                _ => {}
            }
        })
        .build(tauri::generate_context!())?;

    app.run(|app, event| match event {
        #[cfg(target_os = "macos")]
        RunEvent::Ready => appkit::install(app),
        #[cfg(target_os = "macos")]
        RunEvent::Reopen { .. } => {
            if let Some(window) = app.get_webview_window("main") {
                windows::raise(&window);
            }
        }
        #[cfg(target_os = "macos")]
        RunEvent::Opened { urls } => {
            windows::import(
                app,
                urls.iter().filter_map(|u| u.to_file_path().ok()).collect(),
            );
        }
        RunEvent::ExitRequested { api, code, .. } => {
            if code.unwrap_or(0) == 0 && exit::defer(app) {
                api.prevent_exit();
                return;
            }
            for w in app.webview_windows().into_values() {
                windows::save_size(&w);
            }
            #[cfg(target_os = "macos")]
            app.state::<Shell>().terminals.stop_all();
            app.state::<Shell>().service.close();
        }
        RunEvent::Exit => app.state::<Shell>().service.close(),
        _ => {}
    });
    Ok(())
}

fn start() -> Result<(), Box<dyn std::error::Error>> {
    let executable = std::env::current_exe()?
        .with_file_name(format!("PaperMap-service{}", std::env::consts::EXE_SUFFIX));
    let args: Vec<OsString> = std::env::args_os()
        .skip(1)
        .filter(|a| !cfg!(target_os = "macos") || !a.to_string_lossy().starts_with("-psn_"))
        .collect();
    if !targets_desktop(&args) {
        cli(&executable, &args)?;
    } else if let Some((service, ready, reader)) = Service::launch(&executable, &args)? {
        desktop(service, ready, reader)?;
    }
    Ok(())
}

fn main() {
    if let Err(e) = start() {
        eprintln!("Taionis Papers: {e}");
        std::process::exit(1);
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn cli_and_internal_workers_never_start_a_desktop() {
        let desktop =
            |argv: &[&str]| targets_desktop(&argv.iter().map(OsString::from).collect::<Vec<_>>());
        assert!(desktop(&[]));
        assert!(desktop(&[
            "--config",
            "my papers/config.yml",
            "app",
            "--background"
        ]));
        for args in [
            &["--version"][..],
            &["--check-native"],
            &["--check-sources"],
            &["serve"],
            &["query", "papers"],
            &["app", "--no-window"],
            &["--plugin-worker"],
            &["--multiprocessing-fork"],
        ] {
            assert!(!desktop(args));
        }
    }
}
