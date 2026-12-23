//! Search a bounded batch of page texts from selected papers. The host owns
//! the SQLite snapshot and the PDFs. Workers only borrow immutable strings.
use pyo3::prelude::*;
use std::thread;

type Hit = (usize, usize, String);

struct Query {
    keys: Vec<String>,
    phrase: String,
    require_all: bool,
    width: usize,
}

impl Query {
    fn new(terms: Vec<String>, require_all: bool, width: usize) -> Self {
        let mut keys = Vec::new();
        for term in terms {
            let lower = term.trim().to_lowercase();
            if !lower.is_empty() && !keys.contains(&lower) {
                keys.push(lower);
            }
        }
        Self {
            phrase: keys.join(" "),
            keys,
            require_all,
            width: width.clamp(1, 2048),
        }
    }

    /// Prefer a short passage containing several concepts to a running
    /// header mentioning just one of them. At most six offsets per term.
    fn cluster(&self, text: &str, hits: &mut [(usize, usize)]) -> (usize, usize) {
        hits.sort_unstable();
        let mut lengths = Vec::with_capacity(hits.len());
        let (mut last, mut characters) = (0, 0);
        for &(byte, _) in hits.iter() {
            characters += text[last..byte].chars().count();
            lengths.push(characters);
            last = byte;
        }
        let mut counts = vec![0usize; self.keys.len()];
        let (mut start, mut distinct) = (0, 0);
        let (mut best, mut span, mut first) = (0, usize::MAX, hits[0].0);
        for (i, &(_, key)) in hits.iter().enumerate() {
            distinct += usize::from(counts[key] == 0);
            counts[key] += 1;
            while lengths[i] - lengths[start] > self.width / 2 || counts[hits[start].1] > 1 {
                let left = hits[start].1;
                counts[left] -= 1;
                distinct -= usize::from(counts[left] == 0);
                start += 1;
            }
            let distance = lengths[i] - lengths[start];
            if distinct > best || (distinct == best && distance < span) {
                best = distinct;
                first = hits[start].0;
                span = distance;
            }
        }
        (first, best)
    }

    fn page(&self, index: usize, text: &str) -> Option<Hit> {
        if text.is_empty() || (self.require_all && self.keys.is_empty()) {
            return None;
        }
        let lower = text.to_lowercase();
        let mut first = usize::MAX;
        let mut score = 0;
        let mut hits = Vec::new();
        let collect = !self.require_all && self.keys.len() > 1;
        for (k, key) in self.keys.iter().enumerate() {
            let mut found = lower.match_indices(key);
            if let Some((offset, _)) = found.next() {
                first = first.min(offset);
                // Reward coverage more than raw counts in a long appendix.
                score += 101;
                if collect {
                    hits.push((offset, k));
                }
                for (offset, _) in found.take(5) {
                    score += 1;
                    if collect {
                        hits.push((offset, k));
                    }
                }
            } else if self.require_all {
                return None;
            }
        }
        if self.keys.len() > 1 {
            if let Some(start) = lower.find(&self.phrase) {
                first = start;
                score += 35;
            } else if hits.len() > 1 {
                let (start, distinct) = self.cluster(&lower, &mut hits);
                first = start;
                score += (distinct - 1).min(6) * 5;
            }
        }
        // Return original characters, even when a lowercase mapping expands
        // (e.g. İ). Compute the start in code points rather than UTF-8 bytes.
        let pos = if first == usize::MAX {
            0
        } else if text.is_ascii() {
            first
        } else {
            let mut written = 0;
            text.chars()
                .take_while(|c| {
                    written += c.to_lowercase().map(char::len_utf8).sum::<usize>();
                    written <= first
                })
                .count()
        };
        let start = pos.saturating_sub(self.width / 3);
        let excerpt = text.chars().skip(start).take(self.width).collect();
        Some((index, score, excerpt))
    }

    fn scan(&self, pages: &[String], lanes: usize) -> Vec<Hit> {
        let chunk = pages.len().div_ceil(lanes.max(1)).max(1);
        let run = |start: usize, part: &[String]| {
            part.iter()
                .enumerate()
                .filter_map(|(i, s)| self.page(start + i, s))
                .collect::<Vec<_>>()
        };
        if chunk >= pages.len() {
            return run(0, pages);
        }
        // Join in input order. If a thread cannot be created, finish that
        // shard locally. No persistent thread pool per document or query.
        thread::scope(|scope| {
            let tasks: Vec<_> = pages
                .chunks(chunk)
                .enumerate()
                .map(|(i, part)| {
                    let start = i * chunk;
                    let scan = &run;
                    let task =
                        thread::Builder::new().spawn_scoped(scope, move || scan(start, part));
                    (start, part, task)
                })
                .collect();
            tasks
                .into_iter()
                .flat_map(|(start, part, task)| {
                    task.ok()
                        .and_then(|t| t.join().ok())
                        .unwrap_or_else(|| run(start, part))
                })
                .collect()
        })
    }
}

#[pyfunction]
pub fn study_pages(
    py: Python<'_>,
    terms: Vec<String>,
    pages: Vec<String>,
    require_all: bool,
    width: usize,
) -> Vec<Hit> {
    py.detach(move || {
        let query = Query::new(terms, require_all, width);
        let lanes = if pages.len() < 8 || pages.iter().map(String::len).sum::<usize>() < 96 * 1024 {
            1
        } else {
            thread::available_parallelism().map_or(1, |n| n.get().min(4))
        };
        query.scan(&pages, lanes)
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn coverage_beats_repetition_and_preserves_case() {
        let pages = vec![
            "CD8 ".repeat(120),
            "CD8 细胞".to_string(),
            "no match".into(),
        ];
        let query = Query::new(vec!["cd8".into(), "细胞".into(), "CD8".into()], true, 250);
        assert_eq!(query.scan(&pages, 1), [(1, 237, "CD8 细胞".to_string())]);
        let relaxed = Query {
            require_all: false,
            ..query
        };
        let hits = relaxed.scan(&pages, 2);
        assert_eq!([hits[0].1, hits[1].1, hits[2].1], [106, 237, 0]);
    }

    #[test]
    fn answer_passages_favor_related_terms_over_a_repeated_heading() {
        let q = Query::new(vec!["CD8".into(), "response".into()], false, 90);
        let page = format!("CD8 heading {} CD8 specific response", "组".repeat(900));
        let (_, score, text) = q.page(0, &page).unwrap();
        assert_eq!(score, 208);
        assert!(text.contains("CD8 specific response"));
        assert!(!text.contains("heading"));
    }

    #[test]
    fn utf8_offsets_and_order_survive_parallel_extraction() {
        let query = Query::new(vec!["K".into()], true, 6);
        let pages = vec!["İ💡abc𠀀K西🧪文".to_string(); 101];
        let serial = query.scan(&pages, 1);
        assert_eq!(serial[0].2, "c𠀀K西🧪文");
        assert_eq!(serial, query.scan(&pages, 4));
        assert_eq!(serial.last().unwrap().0, 100);
        assert!(query.scan(&[], 3).is_empty());
    }
}
