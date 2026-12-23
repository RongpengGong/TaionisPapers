use std::{collections::HashSet, str};

// Keep in sync with search_aux._HAN. Space-separated tokens are consumed by
// SQLite's ascii tokenizer. A non-Han character always breaks a pair.
pub(crate) fn is_han(c: char) -> bool {
    matches!(c as u32, 0x3400..=0x4dbf | 0x4e00..=0x9fff | 0xf900..=0xfaff | 0x20000..=0x323af)
}

pub(crate) fn han_tokens(input: &[u8], output: &mut [u8], singles: bool) -> Option<usize> {
    let text = str::from_utf8(input).ok()?;
    let mut seen = HashSet::new();
    let mut previous: Option<(usize, char)> = None;
    let mut used = 0;
    let mut append = |key: u64, token: &str| -> Option<()> {
        if seen.insert(key) {
            if used > 0 {
                *output.get_mut(used)? = b' ';
                used += 1;
            }
            let end = used.checked_add(token.len())?;
            output.get_mut(used..end)?.copy_from_slice(token.as_bytes());
            used = end;
        }
        Some(())
    };
    for (i, c) in text.char_indices() {
        if !is_han(c) {
            previous = None;
            continue;
        }
        let end = i + c.len_utf8();
        if singles {
            append(c as u64, &text[i..end])?;
        }
        if let Some((j, prev)) = previous {
            append(((prev as u64) << 32) | c as u64, &text[j..end])?;
        }
        previous = Some((i, c));
    }
    Some(used)
}

// Seven bits per byte keep every byte in the ASCII range for SQLite's
// unicode(substr(blob, index, 1)) expression. A missing bit rejects a row;
// SQL still checks LIKE on the actual text for each candidate.
pub(crate) const MASK_LEN: usize = (36usize * 36).div_ceil(7);

pub(crate) fn pair_mask(data: &[u8]) -> [u8; MASK_LEN] {
    let mut out = [0; MASK_LEN];
    let mut prev = None;
    for &byte in data {
        let next = match byte.to_ascii_lowercase() {
            b @ b'a'..=b'z' => usize::from(b - b'a'),
            b @ b'0'..=b'9' => usize::from(b - b'0') + 26,
            _ => {
                prev = None;
                continue;
            }
        };
        if let Some(first) = prev {
            let bit: usize = first * 36 + next;
            out[bit / 7] |= 1 << (bit % 7);
        }
        prev = Some(next);
    }
    out
}
