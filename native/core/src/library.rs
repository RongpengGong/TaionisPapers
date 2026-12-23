//! Library owner. Use *one* SQLite runtime for the whole application. The
//! host's public DB-API binding retains sqlite3.Row, online backup, FTS5,
//! trace callbacks and the existing file locks. Never cast CPython internals
//! or link a second SQLite into a process with the same database open.
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyTuple};
use std::sync::Mutex;

type Stamp = (i64, i64);
type Summary = Option<(Stamp, Py<PyTuple>)>;

#[pyclass(frozen, module = "papermap_core")]
pub struct Library {
    #[pyo3(get)]
    connection: Py<PyAny>,
    summary: Mutex<Summary>,
}

fn stamp(db: &Bound<'_, PyAny>) -> PyResult<Option<Stamp>> {
    if db.getattr("in_transaction")?.is_truthy()? {
        return Ok(None);
    }
    let changes = db.getattr("total_changes")?.extract()?;
    let version = db
        .call_method1("execute", ("PRAGMA data_version",))?
        .call_method0("fetchone")?
        .get_item(0)?
        .extract()?;
    Ok(Some((changes, version)))
}

fn finish(db: &Bound<'_, PyAny>, commit: bool) -> PyResult<()> {
    if commit {
        match db.call_method0("commit") {
            Ok(_) => return Ok(()),
            Err(error) => {
                // A failed deferred FK check must not leak a write lock.
                db.call_method0("rollback")?;
                return Err(error);
            }
        }
    }
    db.call_method0("rollback")?;
    Ok(())
}

#[pymethods]
impl Library {
    #[new]
    fn new(py: Python<'_>, path: &Bound<'_, PyAny>, readonly: bool) -> PyResult<Self> {
        let sql = py.import("sqlite3")?;
        let options = PyDict::new(py);
        options.set_item("check_same_thread", false)?;
        options.set_item("timeout", 30)?;
        let target = if readonly {
            options.set_item("uri", true)?;
            let uri: String = path
                .call_method0("resolve")?
                .call_method0("as_uri")?
                .extract()?;
            (uri + "?mode=ro").into_pyobject(py)?.into_any()
        } else {
            path.clone()
        };
        let db = sql.getattr("connect")?.call((target,), Some(&options))?;
        let configure = || -> PyResult<()> {
            db.setattr("row_factory", sql.getattr("Row")?)?;
            if readonly {
                db.call_method1("execute", ("PRAGMA query_only=ON",))?;
            } else {
                db.call_method1("execute", ("PRAGMA journal_mode=WAL",))?;
                db.call_method1("execute", ("PRAGMA foreign_keys=ON",))?;
            }
            Ok(())
        };
        if let Err(e) = configure() {
            db.call_method0("close")?;
            return Err(e);
        }
        Ok(Self {
            connection: db.unbind(),
            summary: Mutex::new(None),
        })
    }

    fn invalidate(&self) {
        let old = self.summary.lock().unwrap().take();
        drop(old);
    }

    fn close(&self, py: Python<'_>) -> PyResult<()> {
        self.invalidate();
        self.connection.bind(py).call_method0("close")?;
        Ok(())
    }

    // The host serializes the whole scope using a reentrant lock, including
    // callbacks that use this connection for reads during a transaction.
    fn begin(&self, py: Python<'_>) -> PyResult<()> {
        self.connection
            .bind(py)
            .call_method1("execute", ("BEGIN IMMEDIATE",))?;
        Ok(())
    }

    fn finish(&self, py: Python<'_>, commit: bool) -> PyResult<()> {
        finish(self.connection.bind(py), commit)
    }

    fn execute<'py>(
        &self,
        py: Python<'py>,
        sql: &Bound<'py, PyAny>,
        params: &Bound<'py, PyAny>,
    ) -> PyResult<Bound<'py, PyAny>> {
        let db = self.connection.bind(py);
        let nested = db.getattr("in_transaction")?.is_truthy()?;
        match db.call_method1("execute", (sql, params)) {
            Ok(cursor) => {
                if !nested {
                    finish(db, true)?;
                }
                Ok(cursor)
            }
            Err(error) => {
                if !nested {
                    finish(db, false)?;
                }
                Err(error)
            }
        }
    }

    fn query<'py>(
        &self,
        py: Python<'py>,
        sql: &Bound<'py, PyAny>,
        params: &Bound<'py, PyAny>,
        single: bool,
    ) -> PyResult<Bound<'py, PyAny>> {
        self.connection
            .bind(py)
            .call_method1("execute", (sql, params))?
            .call_method0(if single { "fetchone" } else { "fetchall" })
    }

    fn mapped<'py>(
        &self,
        py: Python<'py>,
        sql: &Bound<'py, PyAny>,
        params: &Bound<'py, PyAny>,
        transform: &Bound<'py, PyAny>,
    ) -> PyResult<Bound<'py, PyList>> {
        let cursor = self
            .connection
            .bind(py)
            .call_method1("execute", (sql, params))?;
        let result = PyList::empty(py);
        let visit = || -> PyResult<()> {
            for item in cursor.try_iter()? {
                result.append(transform.call1((item?,))?)?;
            }
            Ok(())
        };
        let status = visit();
        cursor.call_method0("close")?;
        status.map(|_| result)
    }

    fn change_token(&self, py: Python<'_>) -> PyResult<Option<Stamp>> {
        stamp(self.connection.bind(py))
    }

    fn library_counts<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyTuple>> {
        let db = self.connection.bind(py);
        let key = stamp(db)?;
        if let Some((old, rows)) = &*self.summary.lock().unwrap() {
            if Some(*old) == key {
                return Ok(rows.bind(py).clone());
            }
        }
        let rows = db
            .call_method1(
                "execute",
                (
                    "SELECT trial,status,read_status,count(*) AS n,sum(starred) AS starred \
             FROM papers GROUP BY trial,status,read_status",
                ),
            )?
            .call_method0("fetchall")?
            .cast_into::<PyList>()?
            .to_tuple();
        if let Some(key) = key {
            let old = self
                .summary
                .lock()
                .unwrap()
                .replace((key, rows.clone().unbind()));
            drop(old);
        }
        Ok(rows)
    }
}
