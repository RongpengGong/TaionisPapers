//! Candidate filter for a batch of bibliography entries without identifiers.
//! Index snippets of the small manuscript once, stream only library IDs and
//! titles through the filter, and leave the final title comparison to Python.
use pyo3::prelude::*;
use std::collections::HashMap;

const WIDTH: usize = 10;
type Slice = [u8; WIDTH];

fn normalize(s: &str) -> Vec<u8> {
    if s.is_ascii() {
        return s
            .bytes()
            .filter(u8::is_ascii_alphanumeric)
            .map(|c| c.to_ascii_lowercase())
            .collect();
    }
    s.to_lowercase()
        .chars()
        .filter(|c| c.is_alphanumeric())
        .collect::<String>()
        .into_bytes()
}

#[pyclass(frozen)]
pub struct ReferenceIndex {
    windows: HashMap<Slice, Vec<usize>>,
    count: usize,
}

impl ReferenceIndex {
    fn build(entries: &[String]) -> Self {
        let mut windows: HashMap<Slice, Vec<usize>> = HashMap::new();
        for (i, entry) in entries.iter().enumerate() {
            for slice in normalize(entry).windows(WIDTH) {
                let hits = windows.entry(slice.try_into().unwrap()).or_default();
                if hits.last() != Some(&i) {
                    hits.push(i);
                }
            }
        }
        Self {
            windows,
            count: entries.len(),
        }
    }

    fn search(&self, titles: Vec<(i64, String)>) -> Vec<(usize, i64)> {
        let mut counts = vec![0_u8; self.count];
        let mut touched = Vec::new();
        let mut pairs = Vec::new();
        for (pid, title) in titles {
            let key = normalize(&title);
            if key.len() < WIDTH {
                continue;
            }
            // Distributed anchors tolerate punctuation and isolated edits.
            // Byte slices are used as keys only; never cut a UTF-8 string here.
            let span = key.len() - WIDTH;
            let (last, minimum) = if span >= 50 { (8, 4) } else { (4, 2) };
            for step in 0..=last {
                let start = span * step / last;
                if let Some(hits) = self.windows.get(&key[start..start + WIDTH]) {
                    for &index in hits {
                        if counts[index] == 0 {
                            touched.push(index);
                        }
                        counts[index] += 1;
                    }
                }
            }
            for i in touched.drain(..) {
                if counts[i] >= minimum {
                    pairs.push((i, pid));
                }
                counts[i] = 0;
            }
        }
        pairs
    }
}

#[pymethods]
impl ReferenceIndex {
    #[new]
    fn new(py: Python<'_>, entries: Vec<String>) -> Self {
        py.detach(move || Self::build(&entries))
    }

    fn candidates(&self, py: Python<'_>, titles: Vec<(i64, String)>) -> Vec<(usize, i64)> {
        py.detach(move || self.search(titles))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn filter_preserves_ambiguity_unicode_and_typographical_variants() {
        let entries = [
            "M. F. Molecular basis of cell migration. 2025.".to_owned(),
            "王，研究：神经元的空间排列，2024".to_owned(),
            "W. Molecular basis of cell migration.".to_owned(),
        ];
        let index = ReferenceIndex::build(&entries);
        let mut hits = index.search(vec![
            (3, "Molecular basis of cell-migration".to_owned()),
            (6, "Molecular basis of cell migratoin".to_owned()),
            (8, "神经元的空间排列".to_owned()),
            (9, "a different study".to_owned()),
        ]);
        hits.sort();
        assert_eq!(hits, [(0, 3), (0, 6), (1, 8), (2, 3), (2, 6)]);
    }

    #[test]
    fn empty_and_short_or_repetitive_titles() {
        let idx = ReferenceIndex::build(&["a".repeat(300)]);
        assert_eq!(
            idx.search(vec![
                (2, String::new()),
                (3, "abc".into()),
                (4, "a".repeat(60))
            ]),
            [(0, 4)]
        );
    }
}
