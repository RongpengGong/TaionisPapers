//! Plan the MATCH/LIKE split and build reusable, lossless candidate filters.
use crate::tokens::{han_tokens, is_han, pair_mask};
use pyo3::{exceptions::PyValueError, prelude::*, types::PyBytes};
use std::collections::HashSet;
use std::thread;

type Plan = (Vec<String>, bool, bool, String, Vec<String>, Option<String>);

#[pyfunction]
pub fn plan(terms: Vec<String>, union: bool) -> Plan {
    let join = if union { " OR " } else { " AND " };
    let (long, short): (Vec<_>, Vec<_>) =
        terms.into_iter().partition(|s| s.chars().nth(2).is_some());
    let mixed = union && !long.is_empty() && !short.is_empty();
    let mut clauses = Vec::new();
    let mut bindings = Vec::new();
    if !long.is_empty() {
        clauses.push(if mixed {
            "rowid IN (SELECT rowid FROM search_index WHERE search_index MATCH ?)"
        } else {
            "search_index MATCH ?"
        });
        let phrases: Vec<_> = long
            .iter()
            .map(|s| format!("\"{}\"", s.replace('"', "\"\"")))
            .collect();
        bindings.push(phrases.join(join));
    }
    for text in &short {
        clauses.push("body LIKE ?");
        bindings.push(format!("%{text}%"));
    }
    let han = if long.is_empty()
        && !short.is_empty()
        && short.iter().all(|s| !s.is_empty() && s.chars().all(is_han))
    {
        let mut seen = HashSet::new();
        Some(
            short
                .iter()
                .map(String::as_str)
                .filter(|s| seen.insert(*s))
                .collect::<Vec<_>>()
                .join(join),
        )
    } else {
        None
    };
    (
        long,
        !short.is_empty(),
        mixed,
        format!("({})", clauses.join(join)),
        bindings,
        han,
    )
}

type Prepared = (String, Vec<u8>, i64);

fn features(text: &str) -> Option<Prepared> {
    let bytes = text.as_bytes();
    let mask = pair_mask(bytes);
    let len = mask.iter().rposition(|&b| b != 0).map_or(0, |i| i + 1);
    let pairs = if text.is_ascii() {
        String::new()
    } else {
        // Each ideograph contributes its own bytes, at most two copies in
        // adjacent pairs and at most two one-byte delimiters.
        let mut tokens = Vec::new();
        let capacity = bytes.len().checked_mul(4)?;
        tokens.try_reserve_exact(capacity).ok()?;
        tokens.resize(capacity, 0);
        let used = han_tokens(bytes, &mut tokens, true)?;
        tokens.truncate(used);
        tokens.shrink_to_fit();
        String::from_utf8(tokens).ok()?
    };
    let tag = if pairs.is_empty() {
        0
    } else {
        i64::from(crc32fast::hash(pairs.as_bytes())) + 1
    };
    Some((pairs, mask[..len].to_vec(), tag))
}

fn batch(texts: &[String]) -> Option<Vec<Prepared>> {
    let workers = thread::available_parallelism()
        .map_or(1, usize::from)
        .min(4);
    if workers == 1 || texts.len() < 16 || texts.iter().map(String::len).sum::<usize>() < 256 * 1024
    {
        return texts.iter().map(|s| features(s)).collect();
    }
    thread::scope(|scope| {
        let mut tasks = Vec::new();
        let mut chunks = texts.chunks(texts.len().div_ceil(workers));
        let local = chunks.next()?;
        for chunk in chunks {
            tasks.push(
                thread::Builder::new()
                    .spawn_scoped(scope, move || {
                        chunk
                            .iter()
                            .map(|s| features(s))
                            .collect::<Option<Vec<_>>>()
                    })
                    .ok()?,
            );
        }
        let mut rows = local
            .iter()
            .map(|s| features(s))
            .collect::<Option<Vec<_>>>()?;
        for task in tasks {
            rows.extend(task.join().ok()??);
        }
        Some(rows)
    })
}

type Output<'py> = (String, Bound<'py, PyBytes>, i64);

#[pyfunction]
pub fn prepare(py: Python<'_>, texts: Vec<String>) -> PyResult<Vec<Output<'_>>> {
    let rows = py
        .detach(|| batch(&texts))
        .ok_or_else(|| PyValueError::new_err("native index batch unavailable"))?;
    Ok(rows
        .into_iter()
        .map(|(pairs, mask, tag)| (pairs, PyBytes::new(py, &mask), tag))
        .collect())
}

// SQLite builds one bounded integer array. Pack it once instead of allocating
// a Python Row and int per id, and preserve the signed SQLite order.
#[pyfunction]
pub fn scope_ids<'py>(
    py: Python<'py>,
    json: &str,
    limit: usize,
) -> PyResult<Option<Bound<'py, PyBytes>>> {
    let bad = || PyValueError::new_err("invalid row directory");
    let values = json
        .strip_prefix('[')
        .and_then(|v| v.strip_suffix(']'))
        .ok_or_else(bad)?;
    let mut bytes = Vec::with_capacity((values.len() * 2).min(limit.min(262144) * 8));
    let mut previous = None;
    if !values.is_empty() {
        for value in values.split(',') {
            if bytes.len() / 8 >= limit.min(262144) {
                return Ok(None);
            }
            let id = value.parse::<i64>().map_err(|_| bad())?;
            if Some(id) <= previous {
                return Err(bad());
            }
            previous = Some(id);
            bytes.extend_from_slice(&id.to_ne_bytes());
        }
    }
    Ok(Some(PyBytes::new(py, &bytes)))
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn unicode_boundaries_and_placeholder_order() {
        let (long, short, mixed, clause, parameters, han) =
            plan(vec!["原".into(), "a\"b".into(), "𠀁a".into()], true);
        assert!(short && mixed && han.is_none() && clause.contains("IN (SELECT"));
        assert_eq!(long, ["a\"b"]);
        assert_eq!(parameters, ["\"a\"\"b\"", "%原%", "%𠀁a%"]);
        let q = plan(vec!["𠀁".into(), "细胞".into(), "𠀁".into()], false);
        assert_eq!(q.5.as_deref(), Some("𠀁 AND 细胞"));
    }
    #[test]
    fn index_order_and_delimiters_survive_parallel_work() {
        let input: Vec<_> = (0..83)
            .map(|i| format!("{i}{}细胞𠀁", "中abc".repeat(730)))
            .collect();
        let rows = batch(&input).unwrap();
        assert_eq!(rows.len(), input.len());
        for (row, text) in rows.iter().zip(input.iter()) {
            assert_eq!(row, &features(text).unwrap());
            assert_eq!(row.0, "中 细 胞 细胞 𠀁 胞𠀁");
        }
        assert_eq!(features("！").unwrap(), (String::new(), vec![], 0));
    }
}
