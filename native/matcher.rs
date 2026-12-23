//! PaperMap's local text kernels. Python owns query syntax and filtering.
//! The optional FTS5 adapter reads statistics on the caller's connection.
use std::{slice, str, thread};
use tokens::{han_tokens, is_han, pair_mask, MASK_LEN};

mod tokens;

#[cfg(any(papermap_fts, test))]
mod lengths;
mod rank;

enum Expr<'a> {
    Term(&'a str),
    And(Vec<Expr<'a>>),
    Or(Vec<Expr<'a>>),
}

fn parse<'a>(tokens: &mut impl Iterator<Item = &'a str>, depth: u8) -> Option<Expr<'a>> {
    if depth > 64 {
        return None;
    }
    match tokens.next()? {
        "t" => {
            let term = tokens.next()?;
            if term.is_empty() {
                return None;
            }
            Some(Expr::Term(term))
        }
        op @ ("and" | "or") => {
            let count = tokens.next()?.parse::<u16>().ok()?;
            if count == 0 {
                return None;
            }
            let mut children = Vec::new();
            for _ in 0..count {
                children.push(parse(tokens, depth + 1)?);
            }
            Some(if op == "and" {
                Expr::And(children)
            } else {
                Expr::Or(children)
            })
        }
        _ => None,
    }
}

fn word(b: u8) -> bool {
    b.is_ascii_lowercase() || b.is_ascii_digit()
}

fn contains(text: &str, term: &str) -> bool {
    // Match the original (?<![a-z0-9]) ... (?![a-z0-9]) after Python lower().
    // An adjacent byte within a UTF-8 character can never be ASCII.
    let mut start = 0;
    while let Some(index) = text[start..].find(term) {
        let first = start + index;
        let end = first + term.len();
        if (first == 0 || !word(text.as_bytes()[first - 1]))
            && (end == text.len() || !word(text.as_bytes()[end]))
        {
            return true;
        }
        // Keep overlapping matches, advancing on a character boundary.
        start = first + term.chars().next().unwrap().len_utf8();
    }
    false
}

impl Expr<'_> {
    fn matches(&self, text: &str) -> bool {
        match self {
            Self::Term(t) => contains(text, t),
            Self::And(xs) => xs.iter().all(|q| q.matches(text)),
            Self::Or(xs) => xs.iter().any(|q| q.matches(text)),
        }
    }
}

fn filter(data: &[u8], query: &[u8], hits: &mut [u8]) -> Option<()> {
    let mut tokens = str::from_utf8(query).ok()?.split('\0');
    let expr = parse(&mut tokens, 0)?;
    if tokens.next().is_some() || hits.is_empty() {
        return None;
    }
    let rows: Vec<_> = str::from_utf8(data).ok()?.split('\0').collect();
    if rows.len() != hits.len() {
        return None;
    }
    let run = |input: &[&str], out: &mut [u8]| {
        for (text, hit) in input.iter().zip(out) {
            *hit = u8::from(expr.matches(text));
        }
    };
    let workers = thread::available_parallelism()
        .map_or(1, |n| n.get())
        .min(4);
    if workers == 1 || data.len() < 512 * 1024 || rows.len() < 128 {
        run(&rows, hits);
    } else {
        let step = rows.len().div_ceil(workers);
        thread::scope(|scope| {
            // Reserve one chunk for this thread. Thread creation can fail under
            // resource pressure; in that case ask Python to retry this batch.
            let mut parts = rows.chunks(step).zip(hits.chunks_mut(step));
            let (first, dst) = parts.next().unwrap();
            for (input, output) in parts {
                thread::Builder::new()
                    .spawn_scoped(scope, move || run(input, output))
                    .ok()?;
            }
            run(first, dst);
            Some(())
        })?;
    }
    Some(())
}

/// # Safety
/// Caller owns valid UTF-8 byte buffers of the indicated lengths and a
/// non-overlapping, exclusively borrowed result buffer. No pointer is retained.
/// A nonzero result asks Python to discard all output and use its fallback.
#[no_mangle]
pub unsafe extern "C" fn papermap_match_v1(
    data: *const u8,
    n: usize,
    query: *const u8,
    m: usize,
    out: *mut u8,
    size: usize,
) -> i32 {
    if data.is_null()
        || query.is_null()
        || out.is_null()
        || n > isize::MAX as usize
        || m > isize::MAX as usize
        || size > isize::MAX as usize
    {
        return -1;
    }
    let result = std::panic::catch_unwind(|| {
        filter(
            slice::from_raw_parts(data, n),
            slice::from_raw_parts(query, m),
            slice::from_raw_parts_mut(out, size),
        )
    });
    if matches!(result, Ok(Some(()))) {
        0
    } else {
        -2
    }
}

/// # Safety
/// The caller supplies n readable bytes and a separate, writable buffer of
/// capacity bytes. The return value is the UTF-8 byte count. Discard output
/// on a negative result, including malformed input or insufficient capacity.
/// Pass 0 for 0.3.0 deletion tokens, 1 for the current character/pair index.
#[no_mangle]
pub unsafe extern "C" fn papermap_han_v2(
    data: *const u8,
    n: usize,
    out: *mut u8,
    capacity: usize,
    singles: i32,
) -> isize {
    if data.is_null()
        || out.is_null()
        || n > isize::MAX as usize
        || capacity > isize::MAX as usize
        || !matches!(singles, 0 | 1)
    {
        return -1;
    }
    std::panic::catch_unwind(|| {
        han_tokens(
            slice::from_raw_parts(data, n),
            slice::from_raw_parts_mut(out, capacity),
            singles != 0,
        )
    })
    .ok()
    .flatten()
    .map_or(-1, |len| len as isize)
}

/// # Safety
/// Caller supplies n readable bytes and a separate writable buffer of
/// capacity bytes. On failure the output is not written.
#[no_mangle]
pub unsafe extern "C" fn papermap_ascii_pairs_v1(
    data: *const u8,
    n: usize,
    out: *mut u8,
    capacity: usize,
) -> i32 {
    if data.is_null() || out.is_null() || n > isize::MAX as usize || capacity != MASK_LEN {
        return -1;
    }
    let Ok(mask) = std::panic::catch_unwind(|| pair_mask(slice::from_raw_parts(data, n))) else {
        return -2;
    };
    slice::from_raw_parts_mut(out, capacity).copy_from_slice(&mask);
    0
}

// Return the UTF-8 byte interval corresponding to Python's code-point slice
// [first_hit - width : first_hit + 2 * width]. Search terms are literals.
// SQLite supplies bytes so a short preview need not decode the entire paper.
fn snippet_range(data: &[u8], query: &[u8], width: usize) -> Option<[usize; 2]> {
    let right = width.checked_mul(2)?;
    if width == 0 {
        return None;
    }
    let mut best = data.len();
    for term in str::from_utf8(query).ok()?.split('\0') {
        if term.is_empty() || !term.chars().all(|c| c.is_ascii() || is_han(c)) {
            return None;
        }
        let needle = term.as_bytes();
        let Some(last) = data.len().checked_sub(needle.len()) else {
            continue;
        };
        for (i, &c) in data[..best.min(last + 1)].iter().enumerate() {
            if c.eq_ignore_ascii_case(&needle[0])
                && data[i..i + needle.len()].eq_ignore_ascii_case(needle)
            {
                best = i;
                break;
            }
        }
    }
    // The only non-ASCII lowercase mappings that expand or produce ASCII.
    // A longer term may overlap an earlier match, so check past its start.
    let prefix = best.saturating_add(query.len()).min(data.len());
    for (i, &c) in data[..prefix].iter().enumerate() {
        if (c == 0xc4 && data[i..].starts_with("İ".as_bytes()))
            || (c == 0xe2 && data[i..].starts_with("K".as_bytes()))
        {
            return None;
        }
    }
    let pos = if best == data.len() { 0 } else { best };
    // UTF-8 continuation bytes (10xxxxxx) are never character boundaries.
    let start = (0..pos)
        .rev()
        .filter(|&i| data[i] & 0xc0 != 0x80)
        .nth(width - 1)
        .unwrap_or(0);
    let end = (pos..data.len())
        .filter(|&i| data[i] & 0xc0 != 0x80)
        .nth(right)
        .unwrap_or(data.len());
    str::from_utf8(&data[start..end]).ok()?;
    Some([start, end])
}

/// # Safety
/// The caller owns n and m readable bytes, respectively, and a separate,
/// aligned, writable array of two usize values. No pointers are retained.
/// A nonzero result asks Python to generate the preview instead.
#[no_mangle]
pub unsafe extern "C" fn papermap_snippet_v1(
    data: *const u8,
    n: usize,
    query: *const u8,
    m: usize,
    width: usize,
    out: *mut usize,
) -> i32 {
    if data.is_null()
        || query.is_null()
        || out.is_null()
        || n > isize::MAX as usize
        || m > isize::MAX as usize
    {
        return -1;
    }
    let result = std::panic::catch_unwind(|| {
        snippet_range(
            slice::from_raw_parts(data, n),
            slice::from_raw_parts(query, m),
            width,
        )
    });
    if let Ok(Some(bounds)) = result {
        slice::from_raw_parts_mut(out, 2).copy_from_slice(&bounds);
        0
    } else {
        -2
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn preview_coordinates_are_in_bytes_but_width_counts_codepoints() {
        for (body, terms, expected) in [
            ("xyzβ𠀁肝😀a中end", "end\0肝", "β𠀁肝😀a中"),
            ("🌏\0封HcC/end", "HCC\0封", "🌏\0封HcC"),
            ("text", "absent", "text"),
            ("tissue", "Sue\0Ti", "tiss"),
            ("", "T", ""),
        ] {
            let [a, b] = snippet_range(body.as_bytes(), terms.as_bytes(), 2).unwrap();
            assert_eq!(&body[a..b], expected);
        }
    }

    #[test]
    fn preview_declines_ambiguous_offsets_and_invalid_input() {
        for (body, query) in [
            ("İ中", "中"),
            ("K k", "k"),
            ("aBK", "b\0abk"),
            ("δ", "Δ"),
            ("text", ""),
            ("text", "t\0"),
        ] {
            assert!(snippet_range(body.as_bytes(), query.as_bytes(), 2).is_none());
        }
        assert!(snippet_range(b"\xff", b"t", 2).is_none());
        assert!(snippet_range(b"x", b"t", usize::MAX).is_none());
        assert!(snippet_range(b"x", b"t", 0).is_none());
        let mut out = [8, 9];
        assert_ne!(
            unsafe {
                papermap_snippet_v1(std::ptr::null(), 0, b"t".as_ptr(), 1, 2, out.as_mut_ptr())
            },
            0
        );
        assert_eq!(out, [8, 9]);
    }

    #[test]
    fn han_unigrams_and_bigrams_preserve_first_occurrence() {
        let mut out = [0; 128];
        for (text, expected) in [
            ("English only", ""),
            ("肝癌肝癌、细 胞\0肝", "肝 癌 肝癌 癌肝 细 胞"),
            ("𠀀𠀁𠀀", "𠀀 𠀁 𠀀𠀁 𠀁𠀀"),
            ("㐀豈", "㐀 豈 㐀豈"),
        ] {
            let len = han_tokens(text.as_bytes(), &mut out, true).unwrap();
            assert_eq!(&out[..len], expected.as_bytes());
            let len = han_tokens(text.as_bytes(), &mut out, false).unwrap();
            let legacy = expected
                .split_whitespace()
                .filter(|t| t.chars().count() == 2)
                .collect::<Vec<_>>()
                .join(" ");
            assert_eq!(&out[..len], legacy.as_bytes());
        }
    }

    #[test]
    fn adjacent_pairs_are_case_insensitive_but_not_across_non_ascii() {
        assert_eq!(MASK_LEN, 186);
        let mask = pair_mask("Aa,cd-H2肝99\nC.D\0h2".as_bytes());
        let mut expected = [0; MASK_LEN];
        for i in [0, 2 * 36 + 3, 7 * 36 + 28, 35 * 36 + 35] {
            expected[i / 7] |= 1 << (i % 7);
        }
        assert_eq!(mask, expected);
        assert_eq!(pair_mask("ßa,Kb.×C 6".as_bytes()), [0; MASK_LEN]);
        let mut out = [255; MASK_LEN];
        assert_ne!(
            unsafe { papermap_ascii_pairs_v1(b"cc".as_ptr(), 2, out.as_mut_ptr(), MASK_LEN - 1) },
            0
        );
        assert_eq!(out, [255; MASK_LEN]);
    }

    #[test]
    fn malformed_or_short_buffers_fail_closed() {
        assert_eq!(han_tokens(b"\xff", &mut [0; 4], true), None);
        assert_eq!(han_tokens("肝癌".as_bytes(), &mut [0; 13], true), None);
        assert_eq!(han_tokens("肝癌".as_bytes(), &mut [0; 14], true), Some(14));
        assert_eq!(
            unsafe { papermap_han_v2(std::ptr::null(), 0, std::ptr::null_mut(), 0, 1) },
            -1
        );
    }

    #[test]
    fn word_boundaries_and_boolean_tree() {
        let query = "and\x002\0or\x002\0t\0hcc\0t\0肝癌\0t\0x-y";
        let mut out = [0; 4];
        filter(
            "hcc1 x-y\0肝癌，x-y\0[hcc] x-y\0hcc x-y2".as_bytes(),
            query.as_bytes(),
            &mut out,
        )
        .unwrap();
        assert_eq!(out, [0, 1, 1, 0]);
    }
    #[test]
    fn invalid_inputs_return_fallback() {
        for q in ["", "t\0", "t\0x\0trailing", "and\x003\0t\0x", "or\x000"] {
            assert!(filter(b"text", q.as_bytes(), &mut [0]).is_none());
        }
        assert!(filter(b"\xff", b"t\0x", &mut [0]).is_none());
        assert!(filter(b"x\0y", b"t\0x", &mut [0]).is_none());
    }
    #[test]
    fn parallel_order() {
        let data = (0..4097)
            .map(|i| format!("{} {}", "a".repeat(256), if i % 3 == 0 { "a" } else { "b" }))
            .collect::<Vec<_>>()
            .join("\0");
        let mut out = vec![0; 4097];
        filter(data.as_bytes(), b"t\0a", &mut out).unwrap();
        assert!(out
            .iter()
            .enumerate()
            .all(|(i, &x)| x == u8::from(i % 3 == 0)));
    }
}
