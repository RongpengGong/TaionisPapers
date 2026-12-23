//! Manage exactly one private companion. No HTTP endpoint can issue native
//! commands. The first message proves the companion knows a per-launch secret.
//! On normal exit, startup failure or loss of the host, closing the control
//! socket shuts down the web listener and the inbox watcher together.
use serde::Deserialize;
use serde_json::{json, Value};
use std::collections::BTreeMap;
use std::ffi::OsString;
use std::io::{self, BufRead, BufReader, Read, Write};
use std::net::{Ipv4Addr, Shutdown, TcpListener, TcpStream};
use std::path::{Path, PathBuf};
use std::process::{Child, Command};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Mutex;
use std::thread;
use std::time::{Duration, Instant};
use uuid::Uuid;

const VERSION: &str = env!("CARGO_PKG_VERSION");
type Result<T> = std::result::Result<T, Box<dyn std::error::Error>>;

#[derive(Clone, Debug, Deserialize)]
pub struct Ready {
    pub origin: String,
    pub page: String,
    pub data: PathBuf,
    pub knowledge: PathBuf,
    pub labels: BTreeMap<String, String>,
    pub mode: String,
    pub background: bool,
}

impl Ready {
    pub fn t<'a>(&'a self, key: &'a str) -> &'a str {
        self.labels.get(key).map(String::as_str).unwrap_or(key)
    }
}

pub struct Service {
    channel: Mutex<Option<TcpStream>>,
    child: Mutex<Option<Child>>,
    pub stopping: AtomicBool,
}

pub type Reader = BufReader<TcpStream>;

pub fn receive(reader: &mut Reader) -> io::Result<Value> {
    let mut line = Vec::new();
    reader.take(128 * 1024).read_until(b'\n', &mut line)?;
    if line.last() != Some(&b'\n') {
        return Err(io::Error::new(
            io::ErrorKind::UnexpectedEof,
            "PaperMap service disconnected",
        ));
    }
    serde_json::from_slice(&line).map_err(Into::into)
}

fn handshake(listener: TcpListener, child: &mut Child, secret: &str) -> Result<Reader> {
    let deadline = Instant::now() + Duration::from_secs(30);
    listener.set_nonblocking(true)?;
    while Instant::now() < deadline {
        if let Some(status) = child.try_wait()? {
            return Err(format!("Library service exited during startup ({status})").into());
        }
        match listener.accept() {
            Ok((socket, _)) => {
                socket.set_nonblocking(false)?;
                socket.set_nodelay(true)?;
                socket.set_read_timeout(Some(Duration::from_secs(2)))?;
                let mut reader = BufReader::new(socket);
                if let Ok(hello) = receive(&mut reader) {
                    if hello["type"] == "hello"
                        && hello["key"] == secret
                        && hello["version"] == VERSION
                    {
                        return Ok(reader);
                    }
                }
            }
            Err(error) if error.kind() == io::ErrorKind::WouldBlock => {
                thread::sleep(Duration::from_millis(12))
            }
            Err(error) => return Err(error.into()),
        }
    }
    Err("Timed out connecting to the library service".into())
}

impl Service {
    pub fn launch(executable: &Path, args: &[OsString]) -> Result<Option<(Self, Ready, Reader)>> {
        let listener = TcpListener::bind((Ipv4Addr::LOCALHOST, 0))?;
        let secret = Uuid::new_v4().simple().to_string();
        let child = Command::new(executable)
            .arg("--desktop-service")
            .args(args)
            .env(
                "PAPERMAP_HOST_PORT",
                listener.local_addr()?.port().to_string(),
            )
            .env("PAPERMAP_HOST_KEY", &secret)
            .spawn()?;
        let mut service = Self {
            channel: Mutex::new(None),
            child: Mutex::new(Some(child)),
            stopping: AtomicBool::new(false),
        };
        let mut reader = handshake(
            listener,
            service.child.get_mut().unwrap().as_mut().unwrap(),
            &secret,
        )?;
        let channel = reader.get_ref().try_clone()?;
        channel.set_write_timeout(Some(Duration::from_secs(3)))?;
        *service.channel.get_mut().unwrap() = Some(channel);
        reader
            .get_ref()
            .set_read_timeout(Some(Duration::from_secs(90)))?;
        let message = receive(&mut reader)?;
        match message["type"].as_str() {
            Some("ready") => {
                let ready = serde_json::from_value(message)?;
                reader.get_ref().set_read_timeout(None)?;
                Ok(Some((service, ready, reader)))
            }
            Some("existing") => Ok(None),
            Some("error") => Err(message["message"]
                .as_str()
                .unwrap_or("Library unavailable")
                .to_owned()
                .into()),
            _ => Err("Invalid library handshake".into()),
        }
    }

    pub fn send(&self, message: Value) -> io::Result<()> {
        let mut line = serde_json::to_vec(&message)?;
        if line.len() >= 4 * 1024 * 1024 {
            return Err(io::Error::new(
                io::ErrorKind::InvalidInput,
                "Too many paths",
            ));
        }
        line.push(b'\n');
        if let Some(socket) = self.channel.lock().unwrap().as_mut() {
            socket.write_all(&line)?;
        }
        Ok(())
    }

    pub fn close(&self) {
        if self.stopping.swap(true, Ordering::SeqCst) {
            return;
        }
        let _ = self.send(json!({"type":"quit"}));
        if let Some(channel) = self.channel.lock().unwrap().take() {
            let _ = channel.shutdown(Shutdown::Both);
        }
        if let Some(mut child) = self.child.lock().unwrap().take() {
            let until = Instant::now() + Duration::from_secs(12);
            loop {
                match child.try_wait() {
                    Ok(Some(_)) => break,
                    Ok(None) if Instant::now() < until => thread::sleep(Duration::from_millis(20)),
                    _ => {
                        eprintln!("PaperMap library service did not finish shutting down");
                        let _ = child.kill();
                        let _ = child.wait();
                        break;
                    }
                }
            }
        }
    }
}

impl Drop for Service {
    fn drop(&mut self) {
        self.close();
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn rejects_partial_messages_and_preserves_coalesced_frames() {
        let listener = TcpListener::bind((Ipv4Addr::LOCALHOST, 0)).unwrap();
        let mut client = TcpStream::connect(listener.local_addr().unwrap()).unwrap();
        let mut reader = BufReader::new(listener.accept().unwrap().0);
        client.write_all(b"1\n2\n3").unwrap();
        drop(client);
        assert_eq!(receive(&mut reader).unwrap(), 1);
        assert_eq!(receive(&mut reader).unwrap(), 2);
        assert!(receive(&mut reader).is_err());
    }
}
