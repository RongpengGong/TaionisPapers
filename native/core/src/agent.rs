//! Stdio transport shared by the ACP and one-shot workbench adapters.
//! Reads and writes release the GIL. In particular a full pipe must never
//! hold the process lock needed by Stop, or block an unrelated conversation.
use pyo3::{prelude::*, types::PyBytes};
use std::collections::HashMap;
use std::io::{self, BufRead, BufReader, Read, Write};
use std::process::{Child, ChildStderr, ChildStdin, ChildStdout, Command, Stdio};
use std::sync::{Mutex, MutexGuard};

const MAX_LINE: u64 = 4 * 1024 * 1024;

fn lock<T>(value: &Mutex<T>) -> MutexGuard<'_, T> {
    value.lock().unwrap_or_else(|e| e.into_inner())
}

fn line(reader: &mut impl BufRead) -> io::Result<Vec<u8>> {
    let mut bytes = Vec::new();
    reader.take(MAX_LINE + 1).read_until(b'\n', &mut bytes)?;
    if bytes.len() as u64 > MAX_LINE {
        return Err(io::Error::new(
            io::ErrorKind::InvalidData,
            "agent frame exceeds 4 MiB",
        ));
    }
    Ok(bytes)
}

struct Managed {
    child: Child,
    exit: Option<i32>,
}

impl Managed {
    fn stop_group(&mut self) {
        #[cfg(unix)]
        {
            // SAFETY: this child is its own process group leader. The owner
            // calls this under the child mutex, at most once per process.
            let pid = self.child.id() as libc::pid_t;
            if pid > 1 {
                unsafe {
                    libc::killpg(pid, libc::SIGKILL);
                }
            }
        }
    }

    fn poll(&mut self, stop: bool) -> io::Result<Option<i32>> {
        if self.exit.is_some() {
            return Ok(self.exit);
        }
        let status = if stop {
            self.stop_group();
            let _ = self.child.kill();
            self.child.wait()?
        } else if let Some(status) = self.child.try_wait()? {
            // A CLI can exit while a helper is still holding the pipes open.
            self.stop_group();
            status
        } else {
            return Ok(None);
        };
        self.exit = Some(status.code().unwrap_or(-1));
        Ok(self.exit)
    }
}

impl Drop for Managed {
    fn drop(&mut self) {
        let _ = self.poll(true);
    }
}

#[pyclass(frozen)]
pub struct AgentProcess {
    child: Mutex<Managed>,
    input: Mutex<Option<ChildStdin>>,
    output: Mutex<BufReader<ChildStdout>>,
    errors: Mutex<BufReader<ChildStderr>>,
}

impl AgentProcess {
    fn spawn(argv: Vec<String>, cwd: String, env: HashMap<String, String>) -> io::Result<Self> {
        let exe = argv
            .first()
            .ok_or_else(|| io::Error::new(io::ErrorKind::InvalidInput, "empty command"))?;
        let mut cmd = Command::new(exe);
        cmd.args(&argv[1..])
            .current_dir(cwd)
            .env_clear()
            .envs(env)
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped());
        #[cfg(unix)]
        {
            use std::os::unix::process::CommandExt;
            cmd.process_group(0);
        }
        #[cfg(windows)]
        {
            use std::os::windows::process::CommandExt;
            cmd.creation_flags(0x0800_0000); // CREATE_NO_WINDOW
        }
        let mut child = cmd.spawn()?;
        Ok(Self {
            input: Mutex::new(child.stdin.take()),
            output: Mutex::new(BufReader::new(child.stdout.take().expect("piped stdout"))),
            errors: Mutex::new(BufReader::new(child.stderr.take().expect("piped stderr"))),
            child: Mutex::new(Managed { child, exit: None }),
        })
    }

    fn write_input(&self, bytes: &[u8], finish: bool) -> io::Result<()> {
        let mut input = lock(&self.input);
        let stdin = input
            .as_mut()
            .ok_or_else(|| io::Error::new(io::ErrorKind::BrokenPipe, "agent input closed"))?;
        stdin.write_all(bytes)?;
        stdin.flush()?;
        if finish {
            input.take();
        }
        Ok(())
    }
}

#[pymethods]
impl AgentProcess {
    #[new]
    fn new(
        py: Python<'_>,
        argv: Vec<String>,
        cwd: String,
        env: HashMap<String, String>,
    ) -> PyResult<Self> {
        Ok(py.detach(move || Self::spawn(argv, cwd, env))?)
    }

    #[getter]
    fn pid(&self) -> u32 {
        lock(&self.child).child.id()
    }

    fn send(&self, py: Python<'_>, data: &[u8], finish: bool) -> PyResult<()> {
        Ok(py.detach(|| self.write_input(data, finish))?)
    }

    fn readline<'py>(&self, py: Python<'py>, error: bool) -> PyResult<Bound<'py, PyBytes>> {
        let bytes = py.detach(|| {
            if error {
                line(&mut *lock(&self.errors))
            } else {
                line(&mut *lock(&self.output))
            }
        })?;
        Ok(PyBytes::new(py, &bytes))
    }

    /// Project commands can print progress bars or very long lines. Read raw
    /// chunks without the JSON transport's newline and frame requirements.
    fn read_chunk<'py>(&self, py: Python<'py>, error: bool) -> PyResult<Bound<'py, PyBytes>> {
        let mut bytes = vec![0_u8; 16 * 1024];
        let count = py.detach(|| {
            if error {
                lock(&self.errors).read(&mut bytes)
            } else {
                lock(&self.output).read(&mut bytes)
            }
        })?;
        Ok(PyBytes::new(py, &bytes[..count]))
    }

    fn poll(&self, py: Python<'_>) -> PyResult<Option<i32>> {
        Ok(py.detach(|| lock(&self.child).poll(false))?)
    }

    fn terminate(&self, py: Python<'_>) -> PyResult<()> {
        py.detach(|| lock(&self.child).poll(true))?;
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn keeps_frame_boundaries_and_limits_unterminated_lines() {
        let mut pipe = &b"first\nsecond"[..];
        assert_eq!(line(&mut pipe).unwrap(), b"first\n");
        assert_eq!(line(&mut pipe).unwrap(), b"second");
        assert!(line(&mut pipe).unwrap().is_empty());
        assert_eq!(
            line(&mut BufReader::new(io::repeat(0))).unwrap_err().kind(),
            io::ErrorKind::InvalidData
        );
    }

    #[cfg(unix)]
    #[test]
    fn passes_argv_and_stdin_verbatim_and_reaps_only_once() {
        let agent = AgentProcess::spawn(
            vec!["/bin/cat".into(), "-".into()],
            "/".into(),
            HashMap::new(),
        )
        .unwrap();
        agent.write_input("题目\n".as_bytes(), true).unwrap();
        assert_eq!(
            line(&mut *lock(&agent.output)).unwrap(),
            "题目\n".as_bytes()
        );
        assert!(line(&mut *lock(&agent.output)).unwrap().is_empty());
        assert!(agent.write_input(b"closed", false).is_err());
        let mut child = lock(&agent.child);
        let code = child.poll(true).unwrap();
        assert!(code.is_some());
        assert_eq!(child.poll(true).unwrap(), code);
    }

    #[cfg(unix)]
    #[test]
    fn stop_interrupts_a_blocked_reader() {
        let agent =
            AgentProcess::spawn(vec!["/bin/cat".into()], "/".into(), HashMap::new()).unwrap();
        std::thread::scope(|s| {
            let read = s.spawn(|| line(&mut *lock(&agent.output)));
            let mut child = lock(&agent.child);
            assert_eq!(child.poll(false).unwrap(), None);
            assert_eq!(child.poll(true).unwrap(), Some(-1));
            assert!(read.join().unwrap().unwrap().is_empty());
        });
    }
}
