//! Compact discovery index and batched candidate scoring. A fingerprint is
//! a lookup accelerator only. The caller must compare the original title.
use pyo3::prelude::*;

fn title_tag(title: &str) -> u32 {
    let mut key = [0; 200];
    let mut n = 0;
    if title.is_ascii() {
        for byte in title.bytes().filter(u8::is_ascii_alphanumeric).take(200) {
            key[n] = byte.to_ascii_lowercase();
            n += 1;
        }
        return crc32fast::hash(&key[..n]);
    }
    for c in title.chars().flat_map(char::to_lowercase) {
        if c.is_ascii_alphanumeric() {
            key[n] = c as u8;
            n += 1;
            if n == key.len() {
                break;
            }
        }
    }
    crc32fast::hash(&key[..n])
}

#[pyfunction]
pub fn title_tags(py: Python<'_>, titles: Vec<(i64, String)>) -> Vec<(i64, u32)> {
    py.detach(move || {
        titles
            .into_iter()
            .map(|(id, title)| (id, title_tag(&title)))
            .collect()
    })
}

// Sorted (candidate, #citations, #gaps, recent, model score), and
// (candidate, watch, is_author). A watch is worth the same across sources.
type Candidate = (i64, u32, u32, bool, f64);
type Match = (i64, i64, bool);

fn score(candidates: &[Candidate], hits: &[Match]) -> Vec<f64> {
    let mut cursor = 0;
    let mut scores = Vec::with_capacity(candidates.len());
    for &(id, citations, gaps, recent, model) in candidates {
        let (mut author, mut field) = (0_u32, 0_u32);
        let mut last = None;
        while cursor < hits.len() && hits[cursor].0 <= id {
            let (candidate, watch, by_author) = hits[cursor];
            cursor += 1;
            if candidate != id || Some(watch) == last {
                continue;
            }
            last = Some(watch);
            if by_author {
                author += 1;
            } else {
                field += 1;
            }
        }
        let topic = if field == 0 {
            0.
        } else {
            (1.5 + 0.5 * field as f64).min(3.5)
        };
        scores.push(
            3. * citations.min(5) as f64
                + 5. * author as f64
                + 4. * gaps as f64
                + topic
                + u8::from(recent) as f64
                + model,
        );
    }
    scores
}

#[pyfunction]
pub fn discovery_scores(py: Python<'_>, candidates: Vec<Candidate>, hits: Vec<Match>) -> Vec<f64> {
    py.detach(move || score(&candidates, &hits))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn exact_ascii_runs_unicode_and_bound() {
        assert_eq!(title_tag("T、K-1：细胞"), crc32fast::hash(b"tk1"));
        assert_eq!(title_tag("医学"), 0);
        assert_eq!(title_tag(&"A".repeat(220)), crc32fast::hash(&[b'a'; 200]));
    }

    #[test]
    fn sparse_candidates_repeated_sources_and_caps() {
        let papers = [
            (1, 0, 0, false, 0.),
            (4, 9, 2, true, 0.75),
            (8, 1, 0, false, 0.),
        ];
        let hits = [
            (1, 1, true),
            (1, 1, true),
            (2, 1, false),
            (4, 2, true),
            (4, 3, false),
            (4, 4, false),
            (4, 5, false),
            (4, 6, false),
            (4, 7, false),
        ];
        assert_eq!(score(&papers, &hits), vec![5., 33.25, 3.]);
    }
}
