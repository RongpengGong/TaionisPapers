//! Fixed-endian, versioned glyph geometry. No pointers or platform-sized
//! offsets are persisted. Only accept contiguous valid UTF-8 glyph ranges.
use super::{Bounds, Glyph, Line, PdfLayout};

const MAGIC: &[u8; 4] = b"PMG1";
const MAX_BYTES: usize = 8 << 20;
// Four f64s, one control byte and a u32 end offset in the worst case.
const MAX_ENTRY: usize = 37;

fn take<const N: usize>(input: &mut &[u8]) -> Option<[u8; N]> {
    let (value, rest) = input.split_first_chunk::<N>()?;
    *input = rest;
    Some(*value)
}

/// Two bits per coordinate. Reuse an identical value or store a float only
/// if widening it reproduces the exact bit pattern (including negative zero).
fn write_box(out: &mut Vec<u8>, last: &mut Bounds, bounds: Bounds) {
    let pos = out.len();
    out.push(0);
    for (i, v) in bounds.into_iter().enumerate() {
        if v.to_bits() == last[i].to_bits() {
            continue;
        }
        let short = v as f32;
        if f64::from(short).to_bits() == v.to_bits() {
            out[pos] |= 1 << (i * 2);
            out.extend_from_slice(&short.to_le_bytes());
        } else {
            out[pos] |= 2 << (i * 2);
            out.extend_from_slice(&v.to_le_bytes());
        }
    }
    *last = bounds;
}

fn read_box(input: &mut &[u8], last: &mut Bounds) -> Option<Bounds> {
    let [flags] = take(input)?;
    for (i, v) in last.iter_mut().enumerate() {
        *v = match (flags >> (i * 2)) & 3 {
            0 => continue,
            1 => f64::from(f32::from_le_bytes(take(input)?)),
            2 => f64::from_le_bytes(take(input)?),
            _ => return None,
        };
        if !v.is_finite() {
            return None;
        }
    }
    Some(*last)
}

impl PdfLayout {
    pub(super) fn pack(&self) -> Option<Vec<u8>> {
        let n = self.lines.len().checked_add(self.glyphs.len())?;
        let size = n
            .checked_mul(MAX_ENTRY)?
            .checked_add(16 + self.text.len())?;
        if size > MAX_BYTES {
            return None;
        }
        let mut out = Vec::with_capacity(size);
        out.extend_from_slice(MAGIC);
        out.extend_from_slice(&(self.lines.len() as u32).to_le_bytes());
        out.extend_from_slice(&(self.glyphs.len() as u32).to_le_bytes());
        let mut last = [0.0; 4];
        let mut entry = |bounds: Bounds, end: u32| {
            out.extend_from_slice(&end.to_le_bytes());
            write_box(&mut out, &mut last, bounds);
        };
        for line in &self.lines {
            entry(line.bounds, line.end as u32);
        }
        for g in &self.glyphs {
            entry(g.bounds, g.end);
        }
        out.extend_from_slice(self.text.as_bytes());
        out.extend_from_slice(&crc32fast::hash(&out).to_le_bytes());
        Some(out)
    }

    pub(super) fn unpack(raw: &[u8]) -> Option<Self> {
        if raw.len() < 16 || raw.len() > MAX_BYTES || !raw.starts_with(MAGIC) {
            return None;
        }
        let (body, crc) = raw.split_last_chunk::<4>()?;
        if crc32fast::hash(body) != u32::from_le_bytes(*crc) {
            return None;
        }
        let mut input = &body[4..];
        let nl = u32::from_le_bytes(take(&mut input)?) as usize;
        let ng = u32::from_le_bytes(take(&mut input)?) as usize;
        // Validate counts before allocating. Each record requires at least
        // four bytes for the end offset and one byte for the box mask.
        let n = nl.checked_add(ng)?;
        if n > MAX_BYTES / MAX_ENTRY || n * 5 > input.len() {
            return None;
        }
        let mut last = [0.0; 4];
        let mut lines = Vec::with_capacity(nl);
        let mut glyphs = Vec::with_capacity(ng);
        let mut first = 0;
        for _ in 0..nl {
            let end = u32::from_le_bytes(take(&mut input)?) as usize;
            let bounds = read_box(&mut input, &mut last)?;
            if end < first || end > ng {
                return None;
            }
            lines.push(Line { bounds, first, end });
            first = end;
        }
        if first != ng {
            return None;
        }
        let mut first = 0;
        for _ in 0..ng {
            let end = u32::from_le_bytes(take(&mut input)?);
            let bounds = read_box(&mut input, &mut last)?;
            if end < first {
                return None;
            }
            glyphs.push(Glyph { bounds, first, end });
            first = end;
        }
        let text = std::str::from_utf8(input).ok()?;
        if first as usize != text.len()
            || glyphs
                .iter()
                .any(|g| !text.is_char_boundary(g.end as usize))
        {
            return None;
        }
        Some(Self {
            text: text.to_owned(),
            lines,
            glyphs,
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    fn sample() -> PdfLayout {
        let mut a = PdfLayout::default();
        for word in ["A", "🧪", "𠀀", "", "e\u{301}", "ff"] {
            a.push([0.0, -0.5, 6.123456, 7.25], word).unwrap();
        }
        a.lines.push(Line {
            bounds: [0.0, -0.5, 6.123456, 7.25],
            first: 0,
            end: a.glyphs.len(),
        });
        a
    }

    #[test]
    fn coordinate_bits_survive_repetition_and_precision_changes() {
        let cases = [
            [0.0, -0.0, 7.25, 1.0 / 3.0],
            [0.0, -0.0, 7.25, 1.0 / 3.0],
            [-0.0, 0.0, 7.250000000000001, f64::MAX],
            [
                f64::MIN_POSITIVE,
                f64::from_bits(1),
                f64::from(f32::MAX),
                0.0,
            ],
        ];
        let mut bytes = vec![];
        let mut last = [0.; 4];
        for b in cases {
            write_box(&mut bytes, &mut last, b);
        }
        let mut data = bytes.as_slice();
        let mut prev = [0.; 4];
        for expected in cases {
            let actual = read_box(&mut data, &mut prev).unwrap();
            assert_eq!(actual.map(f64::to_bits), expected.map(f64::to_bits));
        }
        assert!(data.is_empty());
    }

    #[test]
    fn exact_geometry_roundtrip() {
        for a in [PdfLayout::default(), sample()] {
            let bytes = a.pack().unwrap();
            let b = PdfLayout::unpack(&bytes).unwrap();
            assert_eq!(b.pack().unwrap(), bytes);
            assert_eq!(a.snippet(0., 0., 1., 1.), b.snippet(0., 0., 1., 1.));
            for i in 0..bytes.len() {
                assert!(PdfLayout::unpack(&bytes[..i]).is_none());
            }
        }
    }

    #[test]
    fn bad_offsets_with_valid_checksums_are_cache_misses() {
        let bytes = sample().pack().unwrap();
        let change = |pos: usize, n: u32| {
            let mut data = bytes.clone();
            data[pos..pos + 4].copy_from_slice(&n.to_le_bytes());
            let end = data.len() - 4;
            let crc = crc32fast::hash(&data[..end]);
            data[end..].copy_from_slice(&crc.to_le_bytes());
            assert!(PdfLayout::unpack(&data).is_none());
        };
        change(4, u32::MAX);
        change(8, u32::MAX);
        change(12, 99);
        change(16, 3); // invalid coordinate encoding
                       // One initial line with a zero, two f32 and one f64. The sample
                       // repeats the same rectangle, so each glyph takes just five bytes.
        let glyph = 12 + 5 + 2 * 4 + 8;
        change(glyph, 2); // inside a multi-byte glyph
        change(glyph + 5, 0); // decreasing text offset
        change(glyph + 10, u32::MAX);
        change(glyph + 25, 12); // trailing unaccounted text
    }
}
