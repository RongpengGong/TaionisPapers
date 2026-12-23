//! PTYs live only in the macOS host. No HTTP, ACP or model tool can start or type into one.
use crate::{service::Ready, Shell};
use base64::prelude::*;
use serde::Deserialize;
use serde_json::{json, Value};
use std::collections::HashMap;
use std::fs::File;
use std::io::{self, Read, Write};
use std::os::fd::{AsRawFd, FromRawFd};
use std::os::unix::process::CommandExt;
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::sync::Mutex;
use tauri::{Manager, WebviewWindow};
use tauri_plugin_dialog::{DialogExt, MessageDialogButtons};
use uuid::Uuid;

const MAX_TERMINALS: usize = 6;
const MAX_INPUT: usize = 65536;

#[derive(Deserialize)]
#[serde(tag = "op", rename_all = "snake_case", deny_unknown_fields)]
pub enum Request {
    Open {
        cwd: PathBuf,
        rows: u16,
        cols: u16,
        check: Option<String>,
    },
    Read {
        id: String,
    },
    Write {
        id: String,
        data: String,
    },
    Resize {
        id: String,
        rows: u16,
        cols: u16,
    },
    Close {
        id: String,
    },
}

#[derive(Default)]
pub struct Sessions(Mutex<HashMap<String, Pty>>);

struct Pty {
    master: File,
    child: Child,
    exit: Option<i32>,
}

fn size(rows: u16, cols: u16) -> libc::winsize {
    libc::winsize {
        ws_row: rows.clamp(2, 500),
        ws_col: cols.clamp(8, 1000),
        ws_xpixel: 0,
        ws_ypixel: 0,
    }
}

fn approved_path(path: &Path, ready: &Ready) -> bool {
    if !path.is_absolute()
        || !path.is_dir()
        || path.parent().is_none()
        || path.to_string_lossy().chars().any(|c| c.is_control())
        || path.canonicalize().as_deref().ok() != Some(path)
    {
        return false;
    }
    for blocked in [&ready.data, &ready.knowledge] {
        let Ok(dir) = blocked.canonicalize() else {
            return false;
        };
        if path.starts_with(&dir) || dir.starts_with(path) {
            return false;
        }
    }
    true
}

impl Pty {
    fn open(cwd: &Path, rows: u16, cols: u16, check: Option<&str>) -> io::Result<Self> {
        let (mut master, mut slave) = (-1, -1);
        let mut dims = size(rows, cols);
        // SAFETY: openpty receives valid, unique output pointers. On success each descriptor
        // is owned exactly once. No name buffer or custom terminal attributes are passed.
        let (master, slave) = unsafe {
            if libc::openpty(
                &mut master,
                &mut slave,
                std::ptr::null_mut(),
                std::ptr::null_mut(),
                &mut dims,
            ) != 0
            {
                return Err(io::Error::last_os_error());
            }
            (File::from_raw_fd(master), File::from_raw_fd(slave))
        };
        // SAFETY: descriptors remain live while fcntl runs. Non-blocking only on the host side,
        // so a child that stops reading or producing output cannot block the UI.
        unsafe {
            for fd in [master.as_raw_fd(), slave.as_raw_fd()] {
                if libc::fcntl(fd, libc::F_SETFD, libc::FD_CLOEXEC) < 0 {
                    return Err(io::Error::last_os_error());
                }
            }
            let flags = libc::fcntl(master.as_raw_fd(), libc::F_GETFL);
            if flags < 0
                || libc::fcntl(master.as_raw_fd(), libc::F_SETFL, flags | libc::O_NONBLOCK) < 0
            {
                return Err(io::Error::last_os_error());
            }
        }
        let mut cmd = Command::new("/bin/zsh");
        if let Some(task) = check {
            cmd.args(["-f", "-c", task]);
        } else {
            cmd.arg("-il");
        }
        cmd.current_dir(cwd).env_clear();
        for key in [
            "HOME",
            "USER",
            "LOGNAME",
            "TMPDIR",
            "LANG",
            "LC_ALL",
            "LC_CTYPE",
            "SSH_AUTH_SOCK",
            "TZ",
        ] {
            if let Some(value) = std::env::var_os(key) {
                cmd.env(key, value);
            }
        }
        let mut paths = Vec::new();
        if let Some(home) = std::env::var_os("HOME") {
            for bin in [".cargo/bin", ".local/bin", ".bun/bin"] {
                paths.push(Path::new(&home).join(bin));
            }
        }
        paths.extend(
            [
                "/opt/homebrew/bin",
                "/usr/local/bin",
                "/usr/bin",
                "/bin",
                "/usr/sbin",
                "/sbin",
            ]
            .map(PathBuf::from),
        );
        cmd.env(
            "PATH",
            std::env::join_paths(paths).map_err(io::Error::other)?,
        )
        .env("PWD", cwd)
        .env("SHELL", "/bin/zsh")
        .env("TERM", "xterm-256color")
        .env("COLORTERM", "truecolor")
        .env("TERM_PROGRAM", "PaperMap")
        .stdin(Stdio::from(slave.try_clone()?))
        .stdout(Stdio::from(slave.try_clone()?))
        .stderr(Stdio::from(slave));
        // SAFETY: The post-fork child uses only async-signal-safe syscalls to create
        // a new session and make its own slave (already set up on fd 0) the controlling tty.
        unsafe {
            cmd.pre_exec(|| {
                if libc::setsid() == -1 || libc::ioctl(0, libc::TIOCSCTTY.into(), 0) == -1 {
                    return Err(io::Error::last_os_error());
                }
                Ok(())
            });
        }
        let child = cmd.spawn()?;
        Ok(Self {
            master,
            child,
            exit: None,
        })
    }

    fn resize(&self, rows: u16, cols: u16) -> io::Result<()> {
        let dims = size(rows, cols);
        // SAFETY: ioctl borrows a valid winsize for the duration of this call.
        if unsafe { libc::ioctl(self.master.as_raw_fd(), libc::TIOCSWINSZ, &dims) } < 0 {
            return Err(io::Error::last_os_error());
        }
        Ok(())
    }

    fn poll(&mut self) -> io::Result<(Vec<u8>, Option<i32>)> {
        let mut out = Vec::new();
        let mut buf = [0; 16384];
        while out.len() < 128 * 1024 {
            match self.master.read(&mut buf) {
                Ok(0) => break,
                Ok(n) => out.extend_from_slice(&buf[..n]),
                Err(e)
                    if e.kind() == io::ErrorKind::WouldBlock
                        || e.raw_os_error() == Some(libc::EIO) =>
                {
                    break
                }
                Err(e) if e.kind() == io::ErrorKind::Interrupted => continue,
                Err(e) => return Err(e),
            }
        }
        if self.exit.is_none() {
            self.exit = self.child.try_wait()?.map(|s| s.code().unwrap_or(-1));
        }
        // Only announce exit on an empty poll so buffered output is never truncated.
        let done = if out.is_empty() { self.exit } else { None };
        Ok((out, done))
    }

    fn write(&mut self, data: &[u8]) -> io::Result<usize> {
        if data.len() > MAX_INPUT || self.exit.is_some() {
            return Err(io::Error::other("Terminal input unavailable"));
        }
        match self.master.write(data) {
            Err(e) if e.kind() == io::ErrorKind::WouldBlock => Ok(0),
            result => result,
        }
    }
}

impl Drop for Pty {
    fn drop(&mut self) {
        if self.exit.is_some() || !matches!(self.child.try_wait(), Ok(None)) {
            return;
        }
        let pid = self.child.id() as libc::pid_t;
        // SAFETY: this live child owns a separate session, and the foreground group is
        // queried from its controlling PTY only. Never signal the desktop's process group.
        unsafe {
            let foreground = libc::tcgetpgrp(self.master.as_raw_fd());
            if foreground > 1 && foreground != pid && foreground != libc::getpgrp() {
                libc::killpg(foreground, libc::SIGHUP);
            }
            if pid > 1 && pid != libc::getpgrp() {
                libc::killpg(pid, libc::SIGHUP);
            }
        }
        let _ = self.child.kill();
        let _ = self.child.wait();
    }
}

impl Sessions {
    pub fn stop_all(&self) {
        let mut sessions = self.0.lock().unwrap_or_else(|e| e.into_inner());
        let gone = std::mem::take(&mut *sessions);
        drop(sessions);
        drop(gone);
    }

    fn run(&self, request: Request) -> io::Result<Value> {
        let mut sessions = self.0.lock().unwrap_or_else(|e| e.into_inner());
        let missing = || io::Error::other("Terminal closed");
        match request {
            Request::Open {
                cwd,
                rows,
                cols,
                check,
            } => {
                if sessions.len() >= MAX_TERMINALS {
                    return Err(io::Error::other("Terminal limit reached"));
                }
                let pty = Pty::open(&cwd, rows, cols, check.as_deref())?;
                let id = Uuid::new_v4().simple().to_string();
                sessions.insert(id.clone(), pty);
                Ok(json!({"id":id}))
            }
            Request::Read { id } => {
                let (data, exit) = sessions.get_mut(&id).ok_or_else(missing)?.poll()?;
                if exit.is_some() {
                    sessions.remove(&id);
                }
                Ok(json!({"data": BASE64_STANDARD.encode(data),"exit":exit}))
            }
            Request::Write { id, data } => {
                if data.len() > MAX_INPUT * 2 {
                    return Err(io::Error::other("Terminal input too large"));
                }
                let data = BASE64_STANDARD.decode(data).map_err(io::Error::other)?;
                Ok(json!(sessions
                    .get_mut(&id)
                    .ok_or_else(missing)?
                    .write(&data)?))
            }
            Request::Resize { id, rows, cols } => {
                sessions.get(&id).ok_or_else(missing)?.resize(rows, cols)?;
                Ok(Value::Null)
            }
            Request::Close { id } => {
                let old = sessions.remove(&id);
                drop(sessions);
                drop(old);
                Ok(Value::Null)
            }
        }
    }
}

pub async fn handle(window: WebviewWindow, request: Request) -> Result<Value, String> {
    tauri::async_runtime::spawn_blocking(move || {
        let state=window.state::<Shell>();
        if let Request::Open{cwd,check,..}=&request {
            let ready=&state.ready;
            if !approved_path(cwd,ready) || check.as_ref().is_some_and(|s|s.trim().is_empty() ||
                s.len()>1000 || s.chars().any(|c|c.is_control() || matches!(c,'\u{202a}'..='\u{202e}'|'\u{2066}'..='\u{2069}'))) {
                return Err("Select a project folder and check your command.".into());
            }
            let verb=ready.t(if check.is_some(){"运行检查"}else{"打开终端"});
            let warning=ready.t("终端以你的本机账户权限运行，可访问项目外文件。只运行可信命令，手动改动不在 Agent 撤销范围内。");
            let message=format!("{warning}\n\n{}\n\n{}",cwd.display(),check.as_deref().unwrap_or("/bin/zsh"));
            if !window.dialog().message(message).parent(&window).title(ready.t("项目终端"))
                .buttons(MessageDialogButtons::OkCancelCustom(verb.into(),ready.t("取消").into())).blocking_show(){
                return Ok(Value::Null);
            }
            if !approved_path(cwd,ready) || !state.origin.allows(&window.url().map_err(|e|e.to_string())?)
               || window.url().map_err(|e|e.to_string())?.path()!="/workbench" ||
               state.service.stopping.load(std::sync::atomic::Ordering::Acquire){
                return Err("Workbench no longer available".into());
            }
        }
        state.terminals.run(request).map_err(|e|e.to_string())
    }).await.map_err(|e|e.to_string())?
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::thread;
    use std::time::{Duration, Instant};

    fn output(p: &mut Pty, goal: &str) -> (String, Option<i32>) {
        let start = Instant::now();
        let mut bytes = Vec::new();
        loop {
            let (block, exit) = p.poll().unwrap();
            bytes.extend_from_slice(&block);
            let text = String::from_utf8_lossy(&bytes);
            if exit.is_some() || !goal.is_empty() && text.contains(goal) {
                return (text.into_owned(), exit);
            }
            assert!(
                start.elapsed() < Duration::from_secs(30),
                "timeout waiting for a terminal"
            );
            thread::sleep(Duration::from_millis(10));
        }
    }

    #[test]
    fn real_tty_two_way_resize_and_nonzero_exit() {
        let path = std::env::temp_dir();
        let mut p=Pty::open(&path,23,80,Some("test -t 0 && test -t 1 || exit 1; stty size; read name; stty size; print \"hello $name\"; exit 9")).unwrap();
        assert!(output(&mut p, "23 80").0.contains("23 80"));
        p.resize(41, 104).unwrap();
        let msg = "论文\n".as_bytes();
        assert_eq!(p.write(msg).unwrap(), msg.len());
        let (printed, exit) = output(&mut p, "");
        assert!(printed.contains("41 104") && printed.contains("hello 论文"));
        assert_eq!(exit, Some(9));
    }

    #[test]
    fn exit_zero_and_complete_high_volume_output() {
        let mut p = Pty::open(
            &std::env::temp_dir(),
            20,
            40,
            // Stream a full payload without making zsh emit each padding byte separately.
            Some("/usr/bin/awk 'BEGIN { for (i=0;i<2600;i++) printf \"%100s\", \".\" }'; print 'Finished.'"),
        )
        .unwrap();
        let (text, code) = output(&mut p, "");
        assert!(text.len() > 260000 && text.contains("Finished."));
        assert_eq!(code, Some(0));
    }

    #[test]
    fn rejects_protected_roots_and_unissued_session_ids() {
        let temp = std::env::temp_dir()
            .canonicalize()
            .unwrap()
            .join(Uuid::new_v4().simple().to_string());
        let project = temp.join("test project");
        let data = temp.join("library");
        let nested = data.join("papers");
        std::fs::create_dir_all(&nested).unwrap();
        std::fs::create_dir(&project).unwrap();
        let ready = Ready {
            origin: "".into(),
            page: "".into(),
            data: data.clone(),
            knowledge: nested.clone(),
            labels: Default::default(),
            mode: "".into(),
            background: false,
        };
        assert!(approved_path(&project, &ready));
        for forbidden in [&data, &nested, &temp, &temp.join("missing")] {
            assert!(!approved_path(forbidden, &ready));
        }
        let sessions = Sessions::default();
        assert!(sessions
            .run(Request::Write {
                id: "fake".into(),
                data: "".into()
            })
            .is_err());
        let pid;
        {
            let mut p = Pty::open(&project, 22, 44, Some("print ready; exec sleep 15")).unwrap();
            assert!(output(&mut p, "ready").0.contains("ready"));
            pid = p.child.id();
        }
        // SAFETY: signal 0 does not deliver a signal. Only check that Drop reaped our test child.
        assert_ne!(unsafe { libc::kill(pid as i32, 0) }, 0);
        std::fs::remove_dir_all(temp).unwrap();
    }
}
