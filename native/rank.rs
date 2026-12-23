//! Rank FTS5 phrase postings without visiting the document bodies.
//! The caller owns all buffers. Nothing is retained between calls.
use std::cmp::Ordering;
use std::collections::BinaryHeap;
use std::slice;

#[cfg(papermap_fts)]
mod extension {
    use std::ffi::{c_char, c_int, c_void};

    extern "C" {
        fn papermap_install_fts(db: *mut c_void, api: *const c_void) -> c_int;
    }

    /// # Safety
    /// SQLite supplies a live connection and its matching extension API.
    #[no_mangle]
    pub unsafe extern "C" fn sqlite3_papermapmatcher_init(
        db: *mut c_void,
        _error: *mut *mut c_char,
        api: *const c_void,
    ) -> c_int {
        if db.is_null() || api.is_null() {
            return 1;
        }
        unsafe { papermap_install_fts(db, api) }
    }
}

const MAX_TERMS: usize = 8;
const MAX_INPUT: usize = 32 * 1024 * 1024;
const MAX_SCOPE: usize = 262144 * 8;
const MAX_TOP: usize = 8192;

#[repr(C)]
pub struct Input {
    data: *const u8,
    size: usize,
}

#[derive(Clone, Copy, Debug)]
#[repr(C)]
pub struct Ranked {
    rid: i64,
    score: f64,
}

// SQLite's negative BM25 is best first. The largest (worst) entry sits
// at the root, so a heap of k entries is enough even for millions of hits.
impl Ord for Ranked {
    fn cmp(&self, other: &Self) -> Ordering {
        self.score
            .total_cmp(&other.score)
            .then_with(|| self.rid.cmp(&other.rid))
    }
}
impl PartialOrd for Ranked {
    fn partial_cmp(&self, other: &Self) -> Option<Ordering> {
        Some(self.cmp(other))
    }
}
impl Eq for Ranked {}
impl PartialEq for Ranked {
    fn eq(&self, other: &Self) -> bool {
        self.cmp(other) == Ordering::Equal
    }
}

struct Phrase<'a> {
    rows: slice::ChunksExact<'a, u8>,
    idf: f64,
    rid: Option<i64>,
    hits: u32,
    tokens: u32,
}

impl<'a> Phrase<'a> {
    fn new(data: &'a [u8], docs: i64) -> Option<Self> {
        let width = match i64::from_ne_bytes(data.get(24..32)?.try_into().ok()?) {
            8 => 8,
            16 => 16,
            _ => return None,
        };
        let entries = data[32..].chunks_exact(width);
        if entries.len() == 0 || !entries.remainder().is_empty() {
            return None;
        }
        // The global frequency counts rows even when the caller supplied a
        // smaller set of eligible documents. Filters cannot change the IDF.
        let count = i64::from_ne_bytes(data[16..24].try_into().ok()?);
        if count > docs || count < entries.len() as i64 {
            return None;
        }
        let idf = (((docs - count) as f64 + 0.5) / (count as f64 + 0.5)).ln();
        let mut phrase = Self {
            rows: entries,
            idf: if idf > 0.0 { idf } else { 1e-6 },
            rid: None,
            hits: 0,
            tokens: 0,
        };
        phrase.advance()?;
        Some(phrase)
    }

    // Narrowing a million hits to a few selected papers must not walk the
    // full cached list. ChunksExact::nth seeks in constant time.
    fn seek(&mut self, target: i64) -> Option<()> {
        let Some(id) = self.rid else { return Some(()) };
        if id >= target {
            return Some(());
        }
        let (mut lo, mut hi) = (0, self.rows.len());
        while lo < hi {
            let mid = lo + (hi - lo) / 2;
            let row = self.rows.clone().nth(mid)?;
            let id = if row.len() == 8 {
                i32::from_ne_bytes(row[..4].try_into().ok()?) as i64
            } else {
                i64::from_ne_bytes(row[..8].try_into().ok()?)
            };
            if id < target {
                lo = mid + 1;
            } else {
                hi = mid;
            }
        }
        if lo != 0 {
            self.rows.nth(lo - 1)?;
        }
        self.advance()
    }

    fn advance(&mut self) -> Option<()> {
        if let Some(row) = self.rows.next() {
            let rid = if row.len() == 8 {
                self.hits = u16::from_ne_bytes(row[4..6].try_into().ok()?) as u32;
                self.tokens = u16::from_ne_bytes(row[6..].try_into().ok()?) as u32;
                i32::from_ne_bytes(row[..4].try_into().ok()?) as i64
            } else {
                self.hits = u32::from_ne_bytes(row[8..12].try_into().ok()?);
                self.tokens = u32::from_ne_bytes(row[12..].try_into().ok()?);
                i64::from_ne_bytes(row[..8].try_into().ok()?)
            };
            if Some(rid) <= self.rid
                || self.hits == 0
                || self.hits > self.tokens
                || self.tokens > i32::MAX as u32
            {
                return None;
            }
            self.rid = Some(rid);
        } else {
            self.rid = None;
        }
        Some(())
    }
}

#[inline]
fn product_sum(a: f64, b: f64, c: f64, fused: bool) -> f64 {
    if fused {
        a.mul_add(b, c)
    } else {
        a * b + c
    }
}

// Some SQLite builds contract one or both multiply-adds. The caller probes
// the actual library before using this path. Keep the operation order intact.
#[inline]
fn contribution(tf: u32, length: u32, avg: f64, fused: bool) -> f64 {
    let freq = tf as f64;
    let norm = 0.25 + 0.75 * length as f64 / avg;
    (freq * 2.2) / product_sum(1.2, norm, freq, fused)
}

#[inline]
fn insert(top: &mut BinaryHeap<Ranked>, k: usize, item: Ranked) {
    if top.len() < k {
        top.push(item);
    } else if let Some(mut worst) = top.peek_mut() {
        if item < *worst {
            *worst = item;
        }
    }
}

fn rank_in_scope(
    data: &[&[u8]],
    any: bool,
    mode: u32,
    k: usize,
    scope: &[u8],
) -> Option<Vec<Ranked>> {
    if data.is_empty() || data.len() > MAX_TERMS || k == 0 || k > MAX_TOP || mode > 3 {
        return None;
    }
    let rows = scope.chunks_exact(8);
    if scope.len() > MAX_SCOPE || !rows.remainder().is_empty() {
        return None;
    }
    // A cached full list may be reused after selecting papers or kinds.
    // Merge the sorted allowed rowids without copying the posting lists.
    let mut ids = rows
        .map(|b| i64::from_ne_bytes(b.try_into().unwrap()))
        .peekable();
    let mut eligible = |rid: i64| {
        if scope.is_empty() {
            return true;
        }
        while ids.next_if(|&id| id < rid).is_some() {}
        ids.peek() == Some(&rid)
    };
    let header = data[0].get(..16)?;
    let docs = i64::from_ne_bytes(header[..8].try_into().ok()?);
    let total = i64::from_ne_bytes(header[8..].try_into().ok()?);
    if docs <= 0 || total <= 0 {
        return None;
    }
    let avg = total as f64 / docs as f64;
    let mut phrases = Vec::with_capacity(data.len());
    for bytes in data {
        if bytes.get(..16)? != header {
            return None;
        }
        phrases.push(Phrase::new(bytes, docs)?);
    }
    let mut top = BinaryHeap::with_capacity(k);
    let fused = mode & 1 != 0;
    if !scope.is_empty() && phrases.iter().any(|term| term.rows.len() > scope.len() * 4) {
        let mut previous = None;
        for bytes in scope.chunks_exact(8) {
            let rid = i64::from_ne_bytes(bytes.try_into().ok()?);
            if Some(rid) <= previous {
                return None;
            }
            previous = Some(rid);
            let mut matched = 0;
            let mut length = 0;
            let mut score = 0.0;
            for term in &mut phrases {
                term.seek(rid)?;
                if term.rid == Some(rid) {
                    if matched > 0 && term.tokens != length {
                        return None;
                    }
                    matched += 1;
                    length = term.tokens;
                    let value = contribution(term.hits, length, avg, fused);
                    score = product_sum(term.idf, value, score, mode & 2 != 0);
                }
            }
            if matched > 0 && (any || matched == phrases.len()) {
                insert(&mut top, k, Ranked { rid, score: -score });
            }
        }
    } else if let [term] = phrases.as_mut_slice() {
        while let Some(rid) = term.rid {
            if eligible(rid) {
                let score = -term.idf * contribution(term.hits, term.tokens, avg, fused);
                insert(&mut top, k, Ranked { rid, score });
            }
            term.advance()?;
        }
    } else {
        // Each stream has one entry per matching row. Merge in rowid order,
        // preserving the input phrase order for floating-point accumulation.
        while let Some(rid) = phrases.iter().filter_map(|p| p.rid).min() {
            if !eligible(rid) {
                for term in &mut phrases {
                    if term.rid == Some(rid) {
                        term.advance()?;
                    }
                }
                continue;
            }
            let mut matched = 0;
            let mut length = 0;
            let mut score = 0.0;
            for term in &mut phrases {
                if term.rid == Some(rid) {
                    if matched > 0 && term.tokens != length {
                        return None;
                    }
                    matched += 1;
                    length = term.tokens;
                    let value = contribution(term.hits, length, avg, fused);
                    score = product_sum(term.idf, value, score, mode & 2 != 0);
                    term.advance()?;
                }
            }
            if any || matched == phrases.len() {
                insert(&mut top, k, Ranked { rid, score: -score });
            }
        }
    }
    Some(top.into_sorted_vec())
}

/// # Safety
/// The caller supplies n valid buffer descriptors whose byte ranges stay
/// readable for this call, a sorted array of signed 64-bit rowids (zero
/// bytes for all rows) and a separate writable array of k Ranked entries.
#[no_mangle]
pub unsafe extern "C" fn papermap_rank_v1(
    inputs: *const Input,
    n: usize,
    any: i32,
    mode: u32,
    out: *mut Ranked,
    k: usize,
    scope: *const u8,
    scope_size: usize,
) -> isize {
    if inputs.is_null() || out.is_null() || n == 0 || n > MAX_TERMS || scope_size > MAX_SCOPE {
        return -1;
    }
    let allowed = if scope_size == 0 {
        &[][..]
    } else if scope.is_null() {
        return -1;
    } else {
        unsafe { slice::from_raw_parts(scope, scope_size) }
    };
    let mut data = Vec::with_capacity(n);
    let mut remaining = MAX_INPUT;
    for entry in unsafe { slice::from_raw_parts(inputs, n) } {
        if entry.data.is_null() || entry.size > remaining {
            return -1;
        }
        remaining -= entry.size;
        data.push(unsafe { slice::from_raw_parts(entry.data, entry.size) });
    }
    if let Some(hits) = rank_in_scope(&data, any != 0, mode, k, allowed) {
        unsafe { std::ptr::copy_nonoverlapping(hits.as_ptr(), out, hits.len()) };
        hits.len() as isize
    } else {
        -1
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn rank(data: &[&[u8]], any: bool, mode: u32, k: usize) -> Option<Vec<Ranked>> {
        rank_in_scope(data, any, mode, k, &[])
    }

    #[test]
    fn scope_is_applied_before_top_k_to_all_cached_streams() {
        let a = part(10, &[(-5, 1, 10), (2, 8, 10), (3, 5, 10), (6, 1, 8)]);
        let b = part(10, &[(2, 2, 10), (3, 1, 10), (7, 7, 10)]);
        let scope: Vec<u8> = [-6i64, -5, 3, 7]
            .into_iter()
            .flat_map(i64::to_ne_bytes)
            .collect();
        assert_eq!(
            ids(&rank_in_scope(&[&a], false, 1, 2, &scope).unwrap()),
            vec![3, -5]
        );
        assert_eq!(
            ids(&rank_in_scope(&[&a, &b], false, 1, 1, &scope).unwrap()),
            vec![3]
        );
        assert_eq!(
            ids(&rank_in_scope(&[&a, &b], true, 1, 3, &scope).unwrap()),
            vec![3, 7, -5]
        );
        assert!(rank_in_scope(&[&a], true, 1, 1, &scope[1..]).is_none());
    }

    #[test]
    fn sparse_seeks_keep_ties_and_negative_rowids() {
        let rows: Vec<_> = (-50..50).map(|id| (id, 1, 10)).collect();
        let data = part(100, &rows);
        let b = part(1, &[(13, 1, 10)]);
        for id in [-60i64, -50, -49, -1, 0, 13, 49, 50, i64::MAX] {
            let scope = id.to_ne_bytes();
            for any in [true, false] {
                let hits = rank_in_scope(&[&data, &b], any, 3, 10, &scope).unwrap();
                let expected = rank(&[&data, &b], any, 3, 100).unwrap();
                assert_eq!(
                    hits,
                    expected
                        .into_iter()
                        .filter(|x| x.rid == id)
                        .collect::<Vec<_>>()
                );
            }
        }
    }

    fn part(df: i64, data: &[(i64, u32, u32)]) -> Vec<u8> {
        let mut bytes = vec![];
        for n in [100, 1000, df, 16] {
            bytes.extend_from_slice(&n.to_ne_bytes());
        }
        for (rid, n, len) in data {
            bytes.extend_from_slice(&rid.to_ne_bytes());
            bytes.extend_from_slice(&n.to_ne_bytes());
            bytes.extend_from_slice(&len.to_ne_bytes());
        }
        bytes
    }

    fn ids(hits: &[Ranked]) -> Vec<i64> {
        hits.iter().map(|r| r.rid).collect()
    }

    #[test]
    fn compact_and_wide_rows_produce_identical_scores() {
        let rows = [(-12, 1, 150), (0, 3, 10), (7, 4, u16::MAX as u32)];
        let wide = part(8, &rows);
        let mut compact = wide[..24].to_vec();
        compact.extend_from_slice(&8i64.to_ne_bytes());
        for (rid, hits, tokens) in rows {
            compact.extend_from_slice(&(rid as i32).to_ne_bytes());
            compact.extend_from_slice(&(hits as u16).to_ne_bytes());
            compact.extend_from_slice(&(tokens as u16).to_ne_bytes());
        }
        for mode in 0..4 {
            let both = rank(&[&compact, &wide], false, mode, 3).unwrap();
            assert_eq!(both, rank(&[&wide, &wide], true, mode, 3).unwrap());
        }
        compact.pop();
        assert!(rank(&[&compact], true, 0, 3).is_none());
    }

    #[test]
    fn exact_ties_use_signed_rowid_and_top_k() {
        let a = part(8, &[(-9, 2, 10), (1, 2, 10), (4, 3, 10), (9, 2, 10)]);
        assert_eq!(ids(&rank(&[&a], false, 1, 3).unwrap()), vec![4, -9, 1]);
        assert_eq!(ids(&rank(&[&a], false, 0, 1).unwrap()), vec![4]);
    }

    #[test]
    fn global_frequency_survives_restrictions() {
        let a = part(70, &[(1, 3, 10), (7, 2, 8), (17, 1, 3)]);
        let restricted = part(70, &[(7, 2, 8)]);
        let b = part(2, &[(7, 1, 8), (20, 2, 8)]);
        for mode in 0..4 {
            let hits = rank(&[&a, &b], false, mode, 20).unwrap();
            assert_eq!(ids(&hits), vec![7]);
            assert_eq!(rank(&[&restricted, &b], false, mode, 20).unwrap(), hits);
            assert_eq!(ids(&rank(&[&a, &b], true, mode, 2).unwrap()), vec![20, 7]);
            let dup = rank(&[&a, &a], true, mode, 7).unwrap();
            assert_eq!(ids(&dup), ids(&rank(&[&a], true, mode, 7).unwrap()));
        }
    }

    #[test]
    fn malformed_inconsistent_or_excessive_inputs_declined() {
        let a = part(2, &[(1, 1, 3), (3, 2, 5)]);
        for k in [0, MAX_TOP + 1] {
            assert!(rank(&[&a], false, 0, k).is_none());
        }
        for n in 0..48 {
            assert!(rank(&[&a[..n]], false, 0, 1).is_none());
        }
        for bad in [
            part(3, &[(1, 0, 3)]),
            part(3, &[(1, 4, 3)]),
            part(0, &[(1, 1, 4)]),
            part(101, &[(1, 1, 4)]),
            part(2, &[(2, 1, 4), (1, 1, 4)]),
            part(2, &[(1, 1, 3), (1, 1, 3)]),
        ] {
            assert!(rank(&[&bad], false, 0, 1).is_none());
        }
        let other_size = part(1, &[(1, 1, 4)]);
        assert!(rank(&[&a, &other_size], false, 0, 1).is_none());
        let mut other_db = a.clone();
        other_db[8] ^= 1;
        assert!(rank(&[&a, &other_db], false, 0, 1).is_none());
    }

    #[test]
    fn heap_matches_full_sort_at_boundaries() {
        let rows: Vec<_> = (0..100)
            .map(|i| (i, ((i * 11) % 7 + 1) as u32, 12 + (i % 13) as u32))
            .collect();
        let data = part(100, &rows);
        let all = rank(&[&data], false, 1, 100).unwrap();
        for k in [1, 2, 3, 11, 99] {
            assert_eq!(rank(&[&data], false, 1, k).unwrap(), &all[..k]);
        }
    }
}
