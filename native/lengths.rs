//! Dense phrase scans can merge document lengths on the same WAL snapshot
//! instead of seeking once per hit. Read-only, constant space, no persistent
//! cache. The blob format is documented in SQLite FTS5 section 9.3.
//! Unsupported formats and sparse runs use FTS5 xColumnSize as before.

const SAMPLE: u32 = 256;

#[derive(Default)]
struct Density {
    start: i64,
    count: u32,
}

impl Density {
    fn observe(&mut self, id: i64) -> bool {
        if self.count == 0 {
            self.start = id;
        }
        self.count += 1;
        if self.count != SAMPLE {
            return false;
        }
        self.count = 0;
        id.abs_diff(self.start) <= 2 * u64::from(SAMPLE)
    }
}

// Decode only this schema: four UNINDEXED columns followed by one
// non-negative 32-bit token count. Reject truncated or extra bytes.
fn decode(data: &[u8]) -> Option<i32> {
    let count = data.strip_prefix(&[0; 4])?;
    if !(1..=5).contains(&count.len()) || count[0] == 0x80 {
        return None;
    }
    let mut value = 0i64;
    for (i, &b) in count.iter().enumerate() {
        if (b < 128) != (i + 1 == count.len()) {
            return None;
        }
        value = (value << 7) + i64::from(b & 127);
    }
    i32::try_from(value).ok()
}

#[cfg(papermap_fts)]
mod cursor {
    use super::{decode, Density};
    use std::{
        ffi::{c_char, c_void},
        ptr, slice,
    };

    extern "C" {
        fn pm_size_open(scan: *mut c_void, sql: *const c_char, id: i64) -> i32;
        fn pm_size_step(scan: *mut c_void, id: *mut i64, data: *mut *const u8) -> i32;
        fn pm_size_close(scan: *mut c_void);
        fn pm_visit(scan: *mut c_void, cursor: *mut c_void) -> i32;
    }

    struct Stream {
        scan: *mut c_void,
        sample: Density,
        last: Option<i64>,
        disabled: bool,
    }

    impl Stream {
        fn read(&mut self, id: i64) -> Option<i32> {
            if self.disabled {
                return None;
            }
            if let Some(last) = self.last {
                if id.abs_diff(last) > 32 {
                    // A dense prefix followed by isolated matches must not
                    // turn into an unbounded walk through unrelated records.
                    unsafe { pm_size_close(self.scan) };
                    self.last = None;
                }
            }
            if self.last.is_none() {
                if !self.sample.observe(id) {
                    return None;
                }
                let sql = c"SELECT id,sz FROM main.search_index_docsize WHERE id>=? ORDER BY id";
                if unsafe { pm_size_open(self.scan, sql.as_ptr(), id) } != 0 {
                    self.disabled = true;
                    return None;
                }
            }
            for _ in 0..=32 {
                let mut rid = 0;
                let mut data = ptr::null();
                // Column storage stays valid only until step/finalize.
                let n = unsafe { pm_size_step(self.scan, &mut rid, &mut data) };
                if !(5..=9).contains(&n) || data.is_null() || rid > id {
                    break;
                }
                if rid == id {
                    let bytes = unsafe { slice::from_raw_parts(data, n as usize) };
                    if let Some(length) = decode(bytes) {
                        self.last = Some(rid);
                        return Some(length);
                    }
                    break;
                }
            }
            self.disabled = true;
            None
        }
    }

    /// # Safety
    /// The C adapter owns the scan and FTS5 cursor for this synchronous visit.
    /// No Rust reference to a stream exists while the C visitor runs.
    #[no_mangle]
    pub unsafe extern "C" fn pm_run_scan(scan: *mut c_void, compatible: i32) -> i32 {
        let mut stream = Stream {
            scan,
            sample: Density::default(),
            last: None,
            disabled: compatible == 0,
        };
        let rc = unsafe { pm_visit(scan, ptr::addr_of_mut!(stream).cast()) };
        unsafe { pm_size_close(scan) };
        rc
    }

    /// # Safety
    /// Called sequentially from pm_visit with its unmodified cursor argument.
    #[no_mangle]
    pub unsafe extern "C" fn pm_length(cursor: *mut c_void, id: i64) -> i32 {
        let stream = unsafe { &mut *cursor.cast::<Stream>() };
        stream.read(id).unwrap_or(0)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn exact_varints_and_invalid_sizes() {
        assert_eq!(decode(&[0, 0, 0, 0, 0]), Some(0));
        assert_eq!(decode(&[0, 0, 0, 0, 0x84, 0x53]), Some(595));
        assert_eq!(
            decode(&[0, 0, 0, 0, 0x87, 0xff, 0xff, 0xff, 127]),
            Some(i32::MAX)
        );
        for data in [
            &[0u8, 0, 0, 1, 1][..],
            &[0, 0, 0, 0, 0x82],
            &[0, 0, 0, 0, 5, 8],
            &[0, 0, 0, 0, 0x88, 0x80, 0x80, 0x80, 0],
            &[],
            &[0; 10],
        ] {
            assert_eq!(decode(data), None);
        }
    }
    #[test]
    fn sample_does_not_overflow_or_scan_sparse_ranges() {
        let mut d = Density::default();
        for i in 0..SAMPLE {
            assert!(!d.observe(i64::MIN + 50 * i64::from(i)));
        }
        for i in 0..SAMPLE {
            assert_eq!(d.observe(i64::MAX - i64::from(SAMPLE - i)), i == SAMPLE - 1);
        }
    }
}
