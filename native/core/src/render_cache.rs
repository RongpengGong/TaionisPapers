//! Choose expendable page images from metadata only. The caller validates
//! cache paths again and holds the render lock before removing any file.
use pyo3::prelude::*;
use std::cmp::Reverse;
use std::collections::HashMap;

// (document-page group, last use in ns, bytes on disk, recently used / pinned)
type Entry = (usize, u64, u64, bool);

fn plan(entries: &[Entry], budget: u64) -> Vec<usize> {
    let mut total: u128 = entries.iter().map(|e| u128::from(e.2)).sum();
    let mut keep = HashMap::<usize, usize>::new();
    let mut candidates = Vec::new();
    for (i, &(page, stamp, _, pinned)) in entries.iter().enumerate() {
        let best = keep.entry(page).or_insert(i);
        if (pinned, stamp) > (entries[*best].3, entries[*best].1) {
            *best = i;
        }
        if !pinned {
            candidates.push(i);
        }
    }
    // Discard redundant scales first. For the last image of each page, prefer
    // recency. An in-flight response takes precedence over the space target.
    candidates.sort_unstable_by_key(|&i| {
        let (page, stamp, bytes, _) = entries[i];
        (keep[&page] == i, stamp, Reverse(bytes), i)
    });
    let mut count = 0;
    for &i in &candidates {
        if total <= u128::from(budget) {
            break;
        }
        total -= u128::from(entries[i].2);
        count += 1;
    }
    candidates.truncate(count);
    candidates
}

#[pyfunction]
pub fn render_victims(py: Python<'_>, entries: Vec<Entry>, budget: u64) -> Vec<usize> {
    py.detach(move || plan(&entries, budget))
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn prefer_redundant_scales_before_the_last_copy() {
        let entries = [
            (0, 10, 4, false),
            (1, 20, 3, false),
            (1, 30, 2, false),
            (2, 40, 8, true),
        ];
        assert_eq!(plan(&entries, 14), [1]);
        assert_eq!(plan(&entries, 10), [1, 0]);
        assert_eq!(plan(&entries, 0), [1, 0, 2]);
        assert!(plan(&entries, 17).is_empty());
    }
    #[test]
    fn respect_pins_and_sum_large_sizes_without_wrapping() {
        let entries = [(0, 2, u64::MAX, false), (0, 1, 1, true)];
        assert_eq!(plan(&entries, u64::MAX), [0]);
        assert!(plan(&[(0, 1, u64::MAX, true)], 0).is_empty());
        assert!(plan(&[], 0).is_empty());
    }
}
