//! AppKit's standard Quit command and Dock quit go through NSApplication's
//! delegate, outside the Tauri request_exit path. Use the same save barrier.
use crate::{exit, windows};
use dispatch2::DispatchQueue;
use objc2::runtime::{AnyObject, Imp, Sel};
use objc2::{ffi, sel, MainThreadMarker};
use objc2_app_kit::{NSApplication, NSApplicationTerminateReply as Reply};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::OnceLock;
use tauri::{AppHandle, Manager};

static HOST: OnceLock<AppHandle> = OnceLock::new();
static WAITING: AtomicBool = AtomicBool::new(false);

extern "C-unwind" fn should_terminate(_: &AnyObject, _: Sel, _: &NSApplication) -> Reply {
    let Some(app) = HOST.get() else {
        return Reply::TerminateNow;
    };
    for window in app.webview_windows().into_values() {
        windows::save_size(&window);
    }
    WAITING.store(true, Ordering::SeqCst);
    if exit::defer(app) {
        Reply::TerminateLater
    } else {
        WAITING.store(false, Ordering::SeqCst);
        Reply::TerminateNow
    }
}

pub fn complete(saved: bool) -> bool {
    if !WAITING.swap(false, Ordering::SeqCst) {
        return false;
    }
    DispatchQueue::main().exec_async(move || {
        let mtm = MainThreadMarker::new().expect("AppKit main queue");
        NSApplication::sharedApplication(mtm).replyToApplicationShouldTerminate(saved);
    });
    true
}

pub fn install(app: &AppHandle) {
    let Some(mtm) = MainThreadMarker::new() else {
        return;
    };
    let Some(delegate) = NSApplication::sharedApplication(mtm).delegate() else {
        return;
    };
    let object: &AnyObject = (*delegate).as_ref();
    let class = object.class();
    let selector = sel!(applicationShouldTerminate:);
    if class.instance_method(selector).is_some() || HOST.set(app.clone()).is_err() {
        return; // Never replace another delegate's implementation.
    }
    // SAFETY: optional NSApplicationDelegate method for this process only.
    // 64-bit macOS encodes its NSUInteger reply as Q, followed by self,
    // the selector and the NSApplication object. Both function and encoding
    // have static lifetime. No existing Objective-C method is replaced.
    let added = unsafe {
        let implementation: Imp = std::mem::transmute(should_terminate as *const ());
        ffi::class_addMethod(
            std::ptr::from_ref(class).cast_mut(),
            selector,
            implementation,
            c"Q@:@".as_ptr(),
        )
    };
    if !added.as_bool() {
        eprintln!("AppKit quit handler unavailable");
    }
}
