//! Geometry for PDF search snippets. PyMuPDF retains responsibility for matching,
//! including ligatures, line breaks, rotation and dehyphenation.
mod storage;

use pyo3::{exceptions::PyOverflowError, prelude::*, types::PyBytes};
use std::mem::size_of;

type Bounds = [f64; 4];

struct Line {
    bounds: Bounds,
    first: usize,
    end: usize,
}

struct Glyph {
    bounds: Bounds,
    first: u32,
    end: u32,
}

fn offset(text: &str) -> PyResult<u32> {
    u32::try_from(text.len()).map_err(|_| PyOverflowError::new_err("PDF text exceeds page limit"))
}

/// Store one string per page. Byte offsets also preserve glyphs made up of
/// several Unicode scalars, and the original (unrounded) geometry is retained.
#[pyclass(frozen)]
#[derive(Default)]
pub struct PdfLayout {
    text: String,
    lines: Vec<Line>,
    glyphs: Vec<Glyph>,
}

impl PdfLayout {
    fn push(&mut self, bounds: Bounds, text: &str) -> PyResult<()> {
        let first = offset(&self.text)?;
        self.text.push_str(text);
        self.glyphs.push(Glyph {
            bounds,
            first,
            end: offset(&self.text)?,
        });
        Ok(())
    }
}

#[pymethods]
impl PdfLayout {
    #[new]
    fn new(raw: &Bound<'_, PyAny>) -> PyResult<Self> {
        let mut layout = Self::default();
        let bbox = pyo3::intern!(raw.py(), "bbox");
        let glyph = pyo3::intern!(raw.py(), "c");
        for block in raw.get_item("blocks")?.try_iter()? {
            let block = block?;
            if block.get_item("type")?.extract::<usize>()? != 0 {
                continue;
            }
            for line in block.get_item("lines")?.try_iter()? {
                let line = line?;
                let first = layout.glyphs.len();
                for span in line.get_item("spans")?.try_iter()? {
                    for ch in span?.get_item("chars")?.try_iter()? {
                        let ch = ch?;
                        let text = ch.get_item(glyph)?;
                        layout.push(ch.get_item(bbox)?.extract()?, text.extract::<&str>()?)?;
                    }
                }
                layout.lines.push(Line {
                    bounds: line.get_item(bbox)?.extract()?,
                    first,
                    end: layout.glyphs.len(),
                });
            }
        }
        Ok(layout)
    }

    #[getter]
    fn byte_size(&self) -> usize {
        size_of::<Self>()
            + self.text.capacity()
            + self.lines.capacity() * size_of::<Line>()
            + self.glyphs.capacity() * size_of::<Glyph>()
    }

    fn packed<'py>(&self, py: Python<'py>) -> Option<Bound<'py, PyBytes>> {
        self.pack().map(|payload| PyBytes::new(py, &payload))
    }

    #[staticmethod]
    fn from_packed(raw: &[u8]) -> Option<Self> {
        Self::unpack(raw)
    }

    /// Batch a page of rectangles so dense matches cross the Python boundary once.
    fn snippets(&self, py: Python<'_>, boxes: Vec<Bounds>) -> Vec<String> {
        py.detach(|| {
            boxes
                .into_iter()
                .map(|[a, b, c, d]| self.snippet(a, b, c, d))
                .collect()
        })
    }

    /// Match the reader's original " ".join(text.split())[:160], including
    /// Python's extra ASCII whitespace and the strict rectangle edge rules.
    fn snippet(&self, x0: f64, y0: f64, x1: f64, y1: f64) -> String {
        let (left, top, right, bottom) = (x0 - 120.0, y0 - 2.0, x1 + 120.0, y1 + 2.0);
        let mut out = String::new();
        let mut count = 0;
        for line in &self.lines {
            let [x0, y0, x1, y1] = line.bounds;
            if x1 <= left || y1 <= top || x0 >= right || y0 >= bottom {
                continue;
            }
            let mut gap = !out.is_empty();
            for g in &self.glyphs[line.first..line.end] {
                let [x0, y0, x1, y1] = g.bounds;
                if !(x1 > left && y1 > top && x0 < right && y0 < bottom) {
                    continue;
                }
                for ch in self.text[g.first as usize..g.end as usize].chars() {
                    if ch.is_whitespace() || matches!(ch, '\u{1c}'..='\u{1f}') {
                        gap = !out.is_empty();
                        continue;
                    }
                    if gap {
                        gap = false;
                        out.push(' ');
                        count += 1;
                        if count == 160 {
                            return out;
                        }
                    }
                    out.push(ch);
                    count += 1;
                    if count == 160 {
                        return out;
                    }
                }
            }
        }
        out
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn line(layout: &mut PdfLayout, y: f64, glyphs: &[&str]) {
        let first = layout.glyphs.len();
        for (i, glyph) in glyphs.iter().enumerate() {
            let x = i as f64 * 10.0;
            layout.push([x, y, x + 10.0, y + 6.0], glyph).unwrap();
        }
        layout.lines.push(Line {
            bounds: [0.0, y, 1000.0, y + 6.0],
            first,
            end: layout.glyphs.len(),
        });
    }

    #[test]
    fn skip_touching_glyphs_and_unrelated_lines() {
        let mut a = PdfLayout::default();
        line(&mut a, 2.0, &["top", "edge"]);
        line(
            &mut a,
            10.0,
            &["left", "\u{1c}细胞", "\t", "𠀀", "\u{3000}"],
        );
        line(&mut a, 18.0, &["left", " a", "b", "c "]);
        line(&mut a, 22.0, &["lower", "edge"]);
        assert_eq!(a.snippet(130., 10., 145., 20.), "细胞 𠀀 abc");
        assert_eq!(a.snippet(170., 10., 180., 20.), "");
    }

    #[test]
    fn cap_by_scalar_not_byte_and_keep_trailing_separator_at_limit() {
        let mut a = PdfLayout::default();
        line(&mut a, 1., &[&"肝".repeat(159), " ", "𠀀"]);
        assert_eq!(a.snippet(0., 0., 1., 6.), "肝".repeat(159) + " ");
        let mut b = PdfLayout::default();
        line(&mut b, 1., &[&"𠀀".repeat(200)]);
        assert_eq!(b.snippet(0., 0., 1., 6.), "𠀀".repeat(160));
        assert!(b.byte_size() >= 800);
    }
}
