use crate::{service::Ready, windows, Shell};
use base64::prelude::*;
use serde::Deserialize;
use serde_json::{json, Value};
use std::path::Path;
use std::sync::atomic::Ordering;
use tauri::{Manager, WebviewWindow};
use tauri_plugin_dialog::DialogExt;
use url::{Host, Url};

#[derive(Clone)]
pub struct Origin(Url);

impl Origin {
    pub fn parse(raw: &str) -> Result<Self, &'static str> {
        let url = Url::parse(raw).map_err(|_| "Invalid library address")?;
        if url.scheme() != "http"
            || !matches!(url.host(), Some(Host::Ipv4(ip)) if ip.is_loopback())
                && !matches!(url.host(), Some(Host::Ipv6(ip)) if ip.is_loopback())
            || url.origin().ascii_serialization() != raw
        {
            return Err("Invalid library origin");
        }
        Ok(Self(url))
    }

    pub fn allows(&self, url: &Url) -> bool {
        url.username().is_empty() && url.password().is_none() && url.origin() == self.0.origin()
    }

    pub fn local(&self, path: &str, window: &str) -> Result<Url, &'static str> {
        if !path.starts_with('/')
            || path.starts_with("//")
            || path.contains('\\')
            || path.chars().any(|c| c.is_control())
        {
            return Err("Invalid local link");
        }
        let url = self.0.join(path).map_err(|_| "Invalid local link")?;
        let valid = match window {
            "main" => true,
            "workbench" => url.path() == "/workbench" || url.path().starts_with("/workbench/"),
            "meetings" => url.path() == "/meetings" || url.path().starts_with("/meetings/"),
            "memory" => url.path() == "/memory",
            "reference-1" | "reference-2" => {
                url.path().strip_prefix("/reader/").is_some_and(|s| {
                    !s.is_empty()
                        && s.bytes().all(|c| c.is_ascii_digit())
                        && s.parse::<i64>().is_ok_and(|id| id > 0)
                }) && url
                    .query_pairs()
                    .all(|(k, _)| matches!(k.as_ref(), "page" | "q" | "pv" | "evidence"))
            }
            _ => false,
        };
        if !valid || !self.allows(&url) {
            return Err("Invalid desktop destination");
        }
        Ok(url)
    }
}

pub fn script(ready: &Ready, auth: &str, window: &str) -> String {
    include_str!("bridge.js")
        .replace("__PM_ORIGIN__", &json!(ready.origin).to_string())
        .replace("__PM_AUTH__", &json!(auth).to_string())
        .replace("__PM_WINDOW__", &json!(window).to_string())
        .replace(
            "__PM_MACOS__",
            if cfg!(target_os = "macos") {
                "true"
            } else {
                "false"
            },
        )
}

#[derive(Deserialize)]
#[serde(tag = "op", rename_all = "snake_case", deny_unknown_fields)]
pub enum Action {
    Ready,
    Saved {
        token: String,
        ok: bool,
    },
    Theme {
        mode: String,
    },
    #[cfg(target_os = "macos")]
    Chrome {
        stops: [[u8; 3]; 2],
        sidebar: Option<String>,
    },
    SaveText {
        name: String,
        data: String,
    },
    SaveData {
        name: String,
        data: String,
    },
    PickFolder,
    #[cfg(target_os = "macos")]
    Terminal {
        request: crate::terminal::Request,
    },
    Main {
        path: String,
    },
    Workbench {
        path: String,
    },
    Meetings {
        path: String,
    },
    Reference {
        path: String,
    },
    Memory {
        path: String,
    },
    CloseAfterSave,
    Close,
}

fn filename(name: &str) -> Result<&str, String> {
    if name.is_empty()
        || name.len() > 255
        || name.starts_with('.')
        || name.contains(['/', '\\', ':'])
        || name.chars().any(|c| c.is_control())
        || Path::new(name).components().count() != 1
    {
        return Err("Invalid export name".into());
    }
    Ok(name)
}

fn save(window: &WebviewWindow, name: &str, data: &[u8]) -> Result<Value, String> {
    let path = window
        .dialog()
        .file()
        .set_parent(window)
        .set_file_name(filename(name)?)
        .blocking_save_file();
    if let Some(selected) = path {
        let path = selected.into_path().map_err(|e| e.to_string())?;
        std::fs::write(&path, data).map_err(|e| e.to_string())?;
        return Ok(json!(path));
    }
    Ok(Value::Null)
}

#[tauri::command]
pub async fn native_action(
    window: WebviewWindow,
    auth: String,
    action: Action,
) -> Result<Value, String> {
    let state = window.state::<Shell>();
    if auth != state.auth
        || state.service.stopping.load(Ordering::Acquire)
        || !state
            .origin
            .allows(&window.url().map_err(|e| e.to_string())?)
    {
        return Err("Desktop action denied".into());
    }
    match action {
        #[cfg(target_os = "macos")]
        Action::Terminal { request } => {
            if window.label() != "workbench"
                || window.url().map_err(|e| e.to_string())?.path() != "/workbench"
            {
                return Err("Work in the dedicated workbench window".into());
            }
            return crate::terminal::handle(window.clone(), request).await;
        }
        Action::Ready => {
            if !state.bridge_ready.swap(true, Ordering::SeqCst) {
                eprintln!("PaperMap Tauri bridge ready");
            }
        }
        Action::Saved { token, ok } => crate::exit::reply(&window, &token, ok),
        Action::Theme { mode } => window
            .set_theme(windows::theme(&mode))
            .map_err(|e| e.to_string())?,
        #[cfg(target_os = "macos")]
        Action::Chrome { stops, sidebar } => {
            let target = window.clone();
            window
                .run_on_main_thread(move || {
                    crate::chrome::update(&target, stops, sidebar.as_deref());
                })
                .map_err(|e| e.to_string())?;
        }
        Action::Main { path } => windows::show(window.app_handle(), "main", Some(&path))?,
        Action::Workbench { path } => windows::show(window.app_handle(), "workbench", Some(&path))?,
        Action::Meetings { path } => windows::show(window.app_handle(), "meetings", Some(&path))?,
        Action::Reference { path } => {
            return windows::reference(window.app_handle(), &path).map(|opened| json!(opened));
        }
        Action::Memory { path } => windows::show(window.app_handle(), "memory", Some(&path))?,
        Action::CloseAfterSave => {
            if !windows::auxiliary(window.label()) && window.label() != "workbench" {
                return Err("Not a research window".into());
            }
            window.destroy().map_err(|e| e.to_string())?;
        }
        Action::Close => window.close().map_err(|e| e.to_string())?,
        Action::PickFolder | Action::SaveData { .. } | Action::SaveText { .. } => {
            // Modal sheet APIs wait for the UI thread, never run them on it.
            let parent = window.clone();
            return tauri::async_runtime::spawn_blocking(move || match action {
                Action::PickFolder => {
                    let path = parent
                        .dialog()
                        .file()
                        .set_parent(&parent)
                        .blocking_pick_folder();
                    Ok(path
                        .and_then(|p| p.into_path().ok())
                        .map_or(Value::Null, |p| json!(p)))
                }
                Action::SaveText { name, data } => save(&parent, &name, data.as_bytes()),
                Action::SaveData { name, data } => {
                    let raw = data.split_once(',').map_or(data.as_str(), |(_, raw)| raw);
                    let bytes = BASE64_STANDARD.decode(raw).map_err(|e| e.to_string())?;
                    save(&parent, &name, &bytes)
                }
                _ => Err("Invalid dialog".into()),
            })
            .await
            .map_err(|e| e.to_string())?;
        }
    }
    Ok(json!(true))
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn restrict_secondary_research_views() {
        let origin = Origin::parse("http://127.0.0.1:8765").unwrap();
        assert!(origin.local("/memory?project=21", "memory").is_ok());
        assert!(origin
            .local("/reader/1?page=8&pv=-4&evidence=9", "reference-1")
            .is_ok());
        assert!(origin
            .local("/reader/2?q=%E7%A0%94%E7%A9%B6", "reference-2")
            .is_ok());
        assert!(origin.local("/settings", "memory").is_err());
        for path in [
            "/api/backup",
            "/reader/-1",
            "/reader/0",
            "/reader/1?embed=1",
            "/reader/2/../settings",
            "/reader/1%2F2",
            "/reader/1/anything",
            "//bad.example/reader/1",
        ] {
            assert!(origin.local(path, "reference-1").is_err());
        }
    }

    #[test]
    fn restrict_navigation_and_file_hints() {
        let origin = Origin::parse("http://127.0.0.1:8765").unwrap();
        assert!(Origin::parse("http://[::1]:8877").is_ok());
        for path in [
            "https://example.com",
            "//example.com",
            "/\\example",
            "\n/workbench",
        ] {
            assert!(origin.local(path, "main").is_err());
        }
        for raw in [
            "http://localhost:8765",
            "http://127.0.0.1:7777",
            "http://a@127.0.0.1:8765",
        ] {
            assert!(!origin.allows(&Url::parse(raw).unwrap()));
        }
        assert!(origin.local("/meetings/73?win=1#notes", "meetings").is_ok());
        assert!(origin
            .local("/meetings/%2e%2e/settings", "meetings")
            .is_err());
        for name in ["/tmp/test", "../folder", "..\\file", ".env", "c:file", "\0"] {
            assert!(filename(name).is_err());
        }
        assert!(filename("实验记录.md").is_ok());
    }
}
