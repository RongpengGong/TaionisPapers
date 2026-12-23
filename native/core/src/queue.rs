//! Durable, single-owner FIFO. The host acquires the OS file lease *inside*
//! BEGIN IMMEDIATE. No handler or network operation runs with that lock held
//! on SQLite. An idle owner drops the lease before releasing the transaction.
use pyo3::{exceptions::PyRuntimeError, prelude::*};

type Request = (String, i64, String, String);
const MATCH: &str = "kind=? AND paper_id=? AND arg=? AND (options_json=? OR options_json='')";

fn write_scope(db: &Bound<'_, PyAny>) -> PyResult<()> {
    if !db.getattr("in_transaction")?.is_truthy()? {
        return Err(PyRuntimeError::new_err("job queue requires a transaction"));
    }
    Ok(())
}

fn enqueue(db: &Bound<'_, PyAny>, request: Request, now: &str) -> PyResult<i64> {
    let (kind, paper, arg, options) = request;
    let key = (&kind, paper, &arg, &options);
    let active = db.call_method1("execute", (
        format!("SELECT id FROM jobs WHERE {MATCH} AND status IN ('queued','running') ORDER BY id LIMIT 1"), key
    ))?.call_method0("fetchone")?;
    if !active.is_none() {
        return active.get_item(0)?.extract();
    }
    if kind == "translate" {
        // Reuse only the latest failed translation. Its checkpoints are keyed
        // by job id. A newer success or review must never be replayed.
        let prior = db
            .call_method1(
                "execute",
                (
                    format!("SELECT id,status FROM jobs WHERE {MATCH} ORDER BY id DESC LIMIT 1"),
                    key,
                ),
            )?
            .call_method0("fetchone")?;
        if !prior.is_none() && prior.get_item(1)?.extract::<String>()? == "error" {
            let id: i64 = prior.get_item(0)?.extract()?;
            db.call_method1(
                "execute",
                (
                    "UPDATE jobs SET status='queued',message='',updated_at=? WHERE id=?",
                    (now, id),
                ),
            )?;
            return Ok(id);
        }
    }
    db.call_method1(
        "execute",
        (
            "INSERT INTO jobs(kind,paper_id,arg,options_json,status,created_at,updated_at) \
         VALUES(?,?,?,?,'queued',?,?)",
            (kind, paper, arg, options, now, now),
        ),
    )?
    .getattr("lastrowid")?
    .extract()
}

#[pyfunction]
#[pyo3(signature = (db, owner, request, now))]
pub fn schedule(
    db: &Bound<'_, PyAny>,
    owner: bool,
    request: Option<Request>,
    now: &str,
) -> PyResult<(i64, bool)> {
    write_scope(db)?;
    if owner {
        db.call_method1(
            "execute",
            (
                "UPDATE jobs SET status='error', message='interrupted (app closed)', updated_at=? \
             WHERE kind NOT IN ('translate','recard') AND status IN ('queued','running')",
                (now,),
            ),
        )?;
        db.call_method1(
            "execute",
            (
                "UPDATE jobs SET status='queued',message='',updated_at=? \
             WHERE kind IN ('translate','recard') AND status='running'",
                (now,),
            ),
        )?;
    }
    let id = match request {
        Some(request) => enqueue(db, request, now)?,
        None => 0,
    };
    let pending = owner
        && !db
            .call_method1(
                "execute",
                ("SELECT 1 FROM jobs WHERE status='queued' LIMIT 1",),
            )?
            .call_method0("fetchone")?
            .is_none();
    Ok((id, pending))
}

#[pyfunction]
pub fn claim<'py>(db: &Bound<'py, PyAny>, now: &str) -> PyResult<Bound<'py, PyAny>> {
    write_scope(db)?;
    let row = db
        .call_method1(
            "execute",
            ("SELECT * FROM jobs WHERE status='queued' ORDER BY id LIMIT 1",),
        )?
        .call_method0("fetchone")?;
    if !row.is_none() {
        let changed = db
            .call_method1(
                "execute",
                (
                    "UPDATE jobs SET status='running',updated_at=? WHERE id=? AND status='queued'",
                    (now, row.get_item("id")?),
                ),
            )?
            .getattr("rowcount")?
            .extract::<i64>()?;
        if changed != 1 {
            return Err(PyRuntimeError::new_err("lost job claim"));
        }
    }
    Ok(row)
}

#[pyfunction]
pub fn complete(
    db: &Bound<'_, PyAny>,
    id: i64,
    status: &str,
    message: &str,
    now: &str,
) -> PyResult<bool> {
    write_scope(db)?;
    if !matches!(status, "done" | "needs_review" | "error") {
        return Err(PyRuntimeError::new_err("invalid terminal job status"));
    }
    let changed = db
        .call_method1(
            "execute",
            (
                "UPDATE jobs SET status=?,message=?,updated_at=? WHERE id=? AND status='running'",
                (status, message, now, id),
            ),
        )?
        .getattr("rowcount")?
        .extract::<i64>()?;
    if changed == 0 {
        return Ok(false);
    }
    if status != "error" {
        let translation = db
            .call_method1(
                "execute",
                ("SELECT 1 FROM jobs WHERE id=? AND kind='translate'", (id,)),
            )?
            .call_method0("fetchone")?;
        if !translation.is_none() {
            for sql in [
                "DELETE FROM translation_parts WHERE job_id=?",
                "DELETE FROM translation_inputs WHERE job_id=?",
            ] {
                db.call_method1("execute", (sql, (id,)))?;
            }
        }
    }
    Ok(true)
}
