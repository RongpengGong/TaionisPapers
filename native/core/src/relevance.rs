//! Library search only. Quoted phrases are kept intact by the caller.
//! Ranking consumes the original FTS order without modifying the index.
use crate::tokens::is_han;
use pyo3::prelude::*;
use std::cmp::Reverse;

/// Split an unquoted mixed term into script runs. Retain scientific names
/// (PD-1, CD8+, single-cell), supplementary Han and pure numeric identifiers.
#[pyfunction]
pub fn split_mixed<'a>(text: &'a str) -> Vec<&'a str> {
    if !text.contains(is_han) || !text.contains(|c: char| c.is_ascii_alphabetic()) {
        return vec![text];
    }
    let mut parts = Vec::new();
    let mut start = 0;
    let mut han = false;
    let mut emit = |part: &'a str| {
        let part = part.trim_matches([',', '，', '、', ':', '：', ';', '；', '/', '|']);
        if part.contains(|c: char| c.is_alphanumeric()) {
            parts.push(part);
        }
    };
    for (i, ch) in text.char_indices() {
        if i > 0 && is_han(ch) != han {
            emit(&text[start..i]);
            start = i;
        }
        han = is_han(ch);
    }
    emit(&text[start..]);
    parts
}

// title, first matching passage, zero-based position in original order, hit count
type Paper = (String, String, usize, usize);

fn word(c: char) -> bool {
    c.is_ascii_alphanumeric() || c == '_'
}

fn quality(text: &str, term: &str) -> usize {
    let mut partial = 0;
    // Do not reward "CAR" inside "carcinoma" as strongly as a complete word.
    for (i, _) in text.match_indices(term) {
        let end = i + term.len();
        if !(term.starts_with(word) && text[..i].ends_with(word)
            || term.ends_with(word) && text[end..].starts_with(word))
        {
            return 3;
        }
        partial = 1;
    }
    partial
}

fn score(row: &Paper, terms: &[String], phrase: &str) -> usize {
    let title = row.0.to_lowercase();
    let passage = row.1.to_lowercase();
    let coverage = terms.iter().map(|t| quality(&title, t)).sum::<usize>();
    let title_bonus = 160 * coverage / terms.len().max(1)
        + if title.trim() == phrase {
            320
        } else if terms.len() > 1 && quality(&title, phrase) == 3 {
            120
        } else {
            0
        };
    let passage_bonus = 20 * quality(&passage, phrase);
    // Preserve the best FTS position as a diminishing prior. Further matches
    // saturate quickly: a long appendix cannot drown out a good title match.
    let prior = 2400 / (12 + row.2.min(2400));
    let support = 6 * row.3.saturating_sub(1).min(6);
    title_bonus + passage_bonus + prior + support
}

fn order(terms: Vec<String>, rows: Vec<Paper>) -> Vec<usize> {
    let terms: Vec<String> = terms
        .into_iter()
        .filter(|t| !t.is_empty())
        .map(|t| t.to_lowercase())
        .collect();
    let phrase = terms.join(" ");
    let mut positions: Vec<_> = (0..rows.len()).collect();
    if !terms.is_empty() {
        positions.sort_by_cached_key(|&i| Reverse(score(&rows[i], &terms, &phrase)));
    }
    positions
}

#[pyfunction]
pub fn paper_order(py: Python<'_>, terms: Vec<String>, rows: Vec<Paper>) -> Vec<usize> {
    py.detach(move || order(terms, rows))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn scientific_names_and_mixed_scripts() {
        assert_eq!(split_mixed("免疫CD8+细胞"), ["免疫", "CD8+", "细胞"]);
        assert_eq!(split_mixed("PD-1信号𠀀"), ["PD-1", "信号𠀀"]);
        assert_eq!(split_mixed("第2组"), ["第2组"]);
        assert_eq!(split_mixed("免疫：single-cell"), ["免疫", "single-cell"]);
        assert_eq!(split_mixed("IL-2"), ["IL-2"]);
    }

    #[test]
    fn field_coverage_boundaries_and_stable_ties() {
        assert_eq!(quality("carcinoma", "car"), 1);
        assert_eq!(quality("carcinoma / car-t", "car"), 3);
        assert_eq!(quality("肝癌研究", "肝癌"), 3);
        assert_eq!(quality("none", "car"), 0);
        let row = |title: &str, pos, n| (title.to_string(), "car".to_string(), pos, n);
        let rows = vec![
            row("carcinoma", 0, 1000),
            row("CAR", 90, 1),
            row("CAR-T", 30, 2),
            row("CAR-T", 30, 2),
        ];
        assert_eq!(order(vec!["CAR".into()], rows), [1, 2, 3, 0]);
    }

    #[test]
    fn phrase_and_saturation() {
        let example = |s: &str, hits| (s.to_string(), String::new(), 0, hits);
        let rows = vec![
            example("liver and cancer", 500),
            example("new liver cancer", 1),
        ];
        assert_eq!(order(vec!["liver".into(), "cancer".into()], rows), [1, 0]);
    }
}
