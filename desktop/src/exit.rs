//! A real desktop quit must wait for the page's debounced editors. Only the
//! active request can authorize exit. A late reply cannot close a reopened UI.
use crate::{windows, Shell};
use serde_json::json;
use std::collections::BTreeSet;
use std::sync::atomic::Ordering;
use std::sync::Mutex;
use std::time::Duration;
use tauri::{AppHandle, Manager, WebviewWindow};

#[derive(Default)]
enum Phase {
    #[default]
    Running,
    Saving {
        token: String,
        pending: BTreeSet<String>,
    },
    Saved,
}

#[derive(Default)]
pub struct Guard(Mutex<Phase>);

#[derive(Debug, PartialEq)]
enum Response {
    Wait,
    Cancel,
    Exit,
}

impl Guard {
    fn begin(&self, token: &str, windows: BTreeSet<String>) -> bool {
        let mut state = self.0.lock().unwrap();
        if !matches!(*state, Phase::Running) || windows.is_empty() {
            return false;
        }
        *state = Phase::Saving {
            token: token.to_string(),
            pending: windows,
        };
        true
    }

    fn finish(&self, id: &str, label: &str, saved: bool) -> Response {
        let mut state = self.0.lock().unwrap();
        let Phase::Saving { token, pending } = &mut *state else {
            return Response::Wait;
        };
        if id != token || !pending.remove(label) {
            return Response::Wait;
        }
        if !saved {
            *state = Phase::Running;
            return Response::Cancel;
        }
        if pending.is_empty() {
            *state = Phase::Saved;
            return Response::Exit;
        }
        Response::Wait
    }

    fn expire(&self, id: &str) -> bool {
        let mut state = self.0.lock().unwrap();
        if matches!(&*state, Phase::Saving { token, .. } if token == id) {
            *state = Phase::Running;
            return true;
        }
        false
    }
}

fn warn(w: &WebviewWindow) {
    #[cfg(target_os = "macos")]
    crate::appkit::complete(false);
    windows::raise(w);
    let _ = w.eval("window.pmToast?.(window.t?.('保存失败，已取消退出。'))");
}

pub fn reply(w: &WebviewWindow, token: &str, saved: bool) {
    match w.state::<Shell>().quit.finish(token, w.label(), saved) {
        Response::Wait => (),
        Response::Cancel => warn(w),
        Response::Exit => {
            eprintln!("PaperMap desktop editors saved");
            #[cfg(target_os = "macos")]
            if crate::appkit::complete(true) {
                return;
            }
            w.app_handle().exit(0);
        }
    }
}

pub fn defer(app: &AppHandle) -> bool {
    let state = app.state::<Shell>();
    if !state.bridge_ready.load(Ordering::Acquire) || state.service.stopping.load(Ordering::Acquire)
    {
        return false;
    }
    let windows = app.webview_windows();
    if windows.is_empty() || matches!(*state.quit.0.lock().unwrap(), Phase::Saved) {
        return false;
    }
    let id = uuid::Uuid::new_v4().simple().to_string();
    if !state.quit.begin(&id, windows.keys().cloned().collect()) {
        return true;
    }
    let script = format!("window.pmDesktop?.prepareQuit({})", json!(id));
    for w in windows.values() {
        if w.eval(&script).is_err() {
            reply(w, &id, false);
        }
    }
    let app = app.clone();
    std::thread::spawn(move || {
        std::thread::sleep(Duration::from_secs(10));
        if app.state::<Shell>().quit.expire(&id) {
            if let Some(main) = app.get_webview_window("main") {
                warn(&main);
            }
        }
    });
    true
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn only_a_current_complete_save_can_quit() {
        let guard = Guard::default();
        let labels = || BTreeSet::from(["main".to_owned(), "workbench".to_owned()]);
        assert!(guard.begin("a", labels()));
        assert!(!guard.begin("b", labels()));
        assert_eq!(guard.finish("a", "main", false), Response::Cancel);
        assert!(guard.begin("b", labels()));
        assert!(!guard.expire("a"));
        assert!(guard.expire("b"));
        assert!(guard.begin("c", labels()));
        assert_eq!(guard.finish("a", "workbench", true), Response::Wait);
        assert_eq!(guard.finish("c", "workbench", true), Response::Wait);
        assert_eq!(guard.finish("c", "workbench", true), Response::Wait);
        assert_eq!(guard.finish("c", "main", true), Response::Exit);
        assert!(!guard.expire("c"));
        assert!(!guard.begin("d", labels()));
    }
}
