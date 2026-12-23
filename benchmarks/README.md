# PaperMap desktop performance tests

These tools create temporary libraries. They never need an account or a real library. Run the same script and interpreter against each source tree. Install the project with `python -m pip install -e ".[dev,build]"` in an activated virtual environment. For a standard 0.4.0 developer build run `python packaging/build_native.py --test` first. The benchmark logs identify the actual matcher.

## Comparing source trees

Use a clean source snapshot for the older version. Run these commands from 0.4.0 on macOS. For 0.3.3, use commit `f52ccd4`. Use commit `44f0cdd` instead of `26323eb` to compare with 0.3.0, `673c98a` for 0.3.1 or `49e6de7` for 0.3.2. Build its native library in that snapshot before comparing subscription matching.

```bash
old=$(mktemp -d)
git archive 26323eb | tar -xf - -C "$old"
for tree in "$old" "$PWD"
do
  python benchmarks/desktop.py --repo "$tree" --reps 12 --profile
  python benchmarks/desktop.py --repo "$tree" --mode library --papers 100000 --indexed 0 --reps 10 --profile
  python benchmarks/desktop.py --repo "$tree" --mode library --chinese-step 1 --reps 8 --profile
  python benchmarks/desktop.py --repo "$tree" --mode library --papers 100000 --indexed 100000 --reps 6 --profile
  python benchmarks/desktop.py --repo "$tree" --mode library --papers 100000 --indexed 100000 --abbreviations --reps 6
  python benchmarks/maintenance.py --repo "$tree"
  python benchmarks/candidates.py --repo "$tree"
  python benchmarks/startup.py --repo "$tree" --reps 7
  python benchmarks/pdf.py --repo "$tree" --reps 6 /path/to/first.pdf /path/to/second.pdf
done
PAPERMAP_DISABLE_NATIVE=1 python benchmarks/desktop.py --mode tracking --reps 12
```

- `desktop.py` generates metadata and two text records per indexed paper. Every fourth synthetic paper has one Chinese translation by default. Change `--chinese-step` to 1 for a 50% share of Chinese records. With `--abbreviations`, the first page of every 8th, 293rd and 1,877th document receives CD8+, H2O and aI respectively. X9 is absent. The library suite measures FastAPI TestClient requests, raw search and updating one note. It warms each operation twice. The SQL profile is a separate request. The seed includes test-data generation and inserts in one transaction. `added_bytes` is the change in allocated SQLite pages during the auxiliary build. It excludes general metadata indexes created earlier and can reflect free-page reuse.
- The tracking suite measures normalization, parsing and local filtering of 6,000 generated preprints. It excludes downloads, persistent candidate writes and model ranking. Check the result digests and hit counts alongside the times.
- `candidates.py` times the next step separately. It inserts 50 new same-year records into a queue starting at 6,000, creating a new title cache for each batch. It also measures repeated synchronization with 100,000 unchanged library references. The final digest includes IDs, DOIs, normalized titles and statuses. The 350 additional candidates include two warm-up batches and five measured batches.
- `maintenance.py` counts SHA-256 file reads on generated one-page PDFs at 64, 65 and 96 papers. The third pass clears the process cache. A separate unit test reopens SQLite on another connection.
- `startup.py` measures imports, the pipeline, app creation and a first response for an empty library in a fresh Python process. RSS is sampled in the main process. It excludes interpreter launch, the packaged executable, background work and drawing a native window.
- `pdf.py` uses local text PDFs supplied by the tester. Use the same files in the same order. It times in-document search and translation preparation, including result transfer. The 25 ms probe measures main-process wake-up delay. The preparation time ends when the probe observes completion. Worker startup is reported separately. No PDF text is logged.

## Ranking a million text records

The new benchmark seeds one synthetic index with the older source tree. It needs a new, non-existing target directory and about 4 GB of free space. A record is a PDF page or translation. The example creates 100,000 paper records and 1,000,000 text records. Use the same interpreter for both checkouts. Build both native modules so that both versions can use Rust previews.

```bash
work=$(mktemp -d)
mkdir "$work/old"
git archive 49e6de7 | tar -xf - -C "$work/old"
python "$work/old/packaging/build_native.py" --test
python packaging/build_native.py --test
python benchmarks/ranking.py seed "$work/million" --repo "$work/old" --papers 100000 --pages 10
for tree in "$work/old" "$PWD"
do
  python benchmarks/ranking.py run "$work/million" --repo "$tree" --reps 5
  python benchmarks/ranking.py run "$work/million" --repo "$tree" --reps 5 --refine
done
```

The default suite measures `search.search` with previews. Each measured pair opens a fresh reader, issues one query and immediately repeats it. One warm-up pair is discarded. The optional `--refine` run changes filters on the same reader and opens a fresh reader for the next sequence. Compare the ordered result digests for every case before comparing times. The numbers include snippet extraction and exclude HTTP, page rendering, process startup, native calibration and index construction. The OS may cache file pages. A reused connection with no writes represents a best case for repeated queries.

### Ranking guarantees and limits

- [SQLite FTS5](https://www.sqlite.org/fts5.html#custom_auxiliary_functions) supplies matches, counts and document lengths through its public extension API. The optional adapter uses the host's SQLite runtime. Only a fixed library is loaded on private readers through the [C API permission](https://www.sqlite.org/c3ref/enable_load_extension.html). The SQL function for loading extensions stays disabled.
- Rust merges the sorted lists and selects the best results by [BM25](https://www.sqlite.org/fts5.html#the_bm25_function) and signed row ID. Frequencies are measured across the corpus even when papers or types are selected. Matches use the same phrase order as the SQL query. An in-memory test compares actual scores against SQLite for each supported phrase count. The SQL path handles unsupported floating-point behavior and custom rank functions.
- One to eight terms of 3–256 characters are eligible. The Rust input limit is 32 MiB for phrase lists, with a separate 2 MiB limit for selected row IDs. The maximum prefix is 8,192 hits. If this cannot fill a filtered page, SQLite executes the complete query. These limits never truncate a result page. Mixed short and long terms keep the existing query paths.
- A persistent reader caches up to 16 MiB of phrase lists, 16 ranked prefixes and four selection lists. No full document text enters those caches. [PRAGMA data_version](https://www.sqlite.org/pragma.html#pragma_data_version) is checked inside the pinned read transaction. Commits from other connections invalidate cached results. Restoration and closing release the reader. A private MCP request retains its existing read-only transaction for both hits and paper details.
- Build with a C compiler, `sqlite3ext.h` and a Python 3.12+ installation that supports SQLite extension loading. Verify the last line of `python -m papermap --check-native` shows `Rust + FTS5`. If only the adapter is missing, the four other Rust functions still work. `PAPERMAP_DISABLE_NATIVE=1` disables all five.

## Running the packaged upgrade test

Build on the target OS with `python packaging/build.py`. Use a non-confidential text PDF that yields translatable paragraphs. The old checkout creates a disposable 100,000-paper fixture with 25 PDFs and saved notes. The new executable runs twice on a random loopback port with a local translation test double. The test checks repeated ranked searches, notes, evidence, page images, text layers, translation, restart behavior, SQLite integrity and foreign keys.

```bash
app="$PWD/dist/macos.noindex/PaperMap.app/Contents/MacOS/PaperMap"
"$app" --version
"$app" --check-native
python benchmarks/upgrade.py --repo "$old" --app "$app" --pdf /path/to/text.pdf --desktop --browser --webkit
```

`--desktop` starts the packaged desktop app in background mode. The default uses the packaged server. `--browser` needs Node.js, Playwright and its Chromium browser, or set `CHROMIUM_PATH` to an installed executable. It measures switching papers, typing to the next animation frame, page turns and requests during a local mock translation. It also checks the saved text after a restart. `--webkit` adds an offscreen macOS WKWebView check and requires PyObjC-WebKit. Omit the browser flags for a direct HTTP smoke test. `--python-only` disables all native text functions. On macOS `--desktop --graceful-quit` exercises the normal app quit delegate after both opens. This requires PyObjC. For Windows use the executable under `dist/PaperMap` and omit `--webkit`.

Use `--baseline` only with a 0.2.50 executable. It omits the assertions on new tables that do not exist in that version. For a separate 0.3.x test, `--idle` checks that the actual PDF workers exit after inactivity and that the next in-document search returns the same results. This takes about two minutes. Summed process RSS can count shared pages more than once.

The test stops only its own child processes and deletes the temporary library. The test PDF, model outputs and database stay outside source control. For functional checks run `python -m pytest -q`. For isolated synthetic browser checks, run `node tests/browser/reader_interactions.cjs` and `node tests/browser/library_layout.cjs` with the same Playwright installation. No test uses absolute interaction latency thresholds for different hardware.

## Index maintenance

The canonical trigram index stores the original text. A row directory and a [contentless FTS5 table](https://www.sqlite.org/fts5.html#contentless_tables) provide candidates for single Han characters, adjacent pairs and mixtures of these terms. The caller verifies the original text before returning a hit. Replacement supplies the old tokens to the [FTS5 delete command](https://www.sqlite.org/fts5.html#the_delete_command) while the canonical row is still present. A token checksum guards against a mismatched delete. The singles flag distinguishes old rows. The migration replaces their tokens in small transactions without disabling pair queries. Only after the last row commits can a query that needs single characters use this index. Write all search changes through `papermap.search`. A forced rebuild recreates derived data. Database changes outside these APIs, including writes by old clients, are unsupported.

For short ASCII queries, the row directory includes a bitmap of adjacent alphanumeric characters. Seven bits per byte keep every byte in ASCII for SQLite. A NULL mask signals pending work. An empty blob is a finished row without a pair. The mask is a candidate filter, so SQLite LIKE still checks the original text, including its behavior at embedded NULs. An interrupted upgrade resumes in small transactions. Updated rows always supersede pending work.

The preview path returns snippets without full document bodies. On UTF-8 databases the Rust routine selects byte boundaries by counting Unicode code points. For unsupported terms, ambiguous lowercase mappings or unavailable native functions, Python produces the snippet. Full-body access for evidence and question answering is unchanged.

## Comparing 0.3.3 and 0.4.0

Seed the million-row data set with the old tree. Run the new tree against the unchanged database for a direct, read-only comparison. To test the extra type index as well, make a copy with SQLite backup and open it once with `Registry` and `search.ensure_schema` before running the new tree on that copy. The read-only CLI intentionally does no migrations. Compare every digest in both the regular and `--refine` runs before comparing medians. These figures measure Python API calls with snippets, not application launch or UI rendering.

## Checking the 0.5.0 desktop and workspace

The Chromium and macOS WebKit probes also check the rendered library. They sample panel opacity at all four glass levels, check toolbar highlights and shading, apply a custom backdrop, exercise reduced transparency and check the alternative sidebar controls. The probes only change styles on the disposable page.

Build the new app first. Point `old` at the checkout that creates the fixture. The workspace test requires at least 501 records and the disposable fixture generated by the upgrade test. It exercises rapid scrolling, numeric jumps, selection and RIS export across page boundaries, editor save failures, two live readers, page and zoom restoration, and the eight-tab cap. On macOS the packaged test also checks the Tauri bridge and confirms that a normal quit waits for editor acknowledgements.

```bash
python benchmarks/upgrade.py --repo "$old" --app "$app" --pdf /path/to/text.pdf \
  --desktop --browser --workspace --webkit --idle --graceful-quit --papers 100000
python benchmarks/workspace.py --repo "$old" --papers 100000 --reps 10
python benchmarks/workspace.py --repo "$PWD" --papers 100000 --reps 10
```

The last two commands use independent synthetic libraries with 16 projects and 32 nested collections. Compare the panel request medians, SQL statement counts and the SHA-256 digest of the complete RIS export. The panel timing covers server-side handling in the in-process test client. Browser switching, first HTTP readiness, rendering and mock translation have separate measurements. For the compatibility path use `PAPERMAP_DISABLE_NATIVE=1`. Run with the same interpreter, native module settings and machine when comparing versions.

## Comparing PDF reading in 0.5.0 and 0.6.0

Use the same Python environment, matching Rust extensions for each checkout and identical, non-confidential text PDFs in the same order. The 0.5.0 baseline is `4f03ca4`. The benchmark starts a fresh reader pool for each document and repetition. It reports wall time through the worker and a hash of each ordered list of page numbers, rectangles and snippets. Timings exclude the web view. The first request includes worker startup. The next seven use different terms, and the final one repeats the second term.

```bash
python benchmarks/reader_search.py --repo "$old" --reps 3 /path/to/samples/*.pdf > old.jsonl
python benchmarks/reader_search.py --repo "$PWD" --reps 3 /path/to/samples/*.pdf > new.jsonl
node tests/browser/reader_interactions.cjs
READER_BASELINE=1 READER_ASSETS="$old/src/papermap/web/static" node tests/browser/reader_long.cjs
node tests/browser/reader_long.cjs
```

Compare every query's `count` and `sha256` before comparing medians. The synthetic browser case exercises 3,000 mixed-size pages and 9,000 annotations. Its zoom timer measures eight synchronous button handlers, including forced layout, with no network or paint time. Both Node scripts require Playwright and Chromium.

For the packaged application add `--long-reader` to the macOS command above with `--webkit`. A disposable 360-page PDF with 1,080 stored highlights exercises navigation, text loading, highlight geometry and an actual jump to a search hit in macOS WebKit. Use `--idle` to wait for the real worker timeouts and test search after restart.

## Comparing search in 0.6.0 and 0.7.0

Use the same interpreter, PDFs and machine for both checkouts. Build each checkout's own native modules. Set `old` to an extracted 0.6.0 tree. The ranking fixture needs several gigabytes of free space.

```bash
data=$(mktemp -d)
for tree in "$old" "$PWD"
do
  (cd "$tree" && python packaging/build_native.py --test)
done
python benchmarks/reader_stream.py --repo "$old" --reps 3 /path/to/samples/*.pdf > "$data/old.jsonl"
python benchmarks/reader_stream.py --repo "$PWD" --reps 3 /path/to/samples/*.pdf > "$data/new.jsonl"
python benchmarks/ranking.py seed "$data/mixed" --repo "$old" --papers 100000 --pages 10 --mixed
for tree in "$old" "$PWD"
do
  python benchmarks/ranking.py run "$data/mixed" --repo "$tree" --reps 3
done
node tests/browser/reader_interactions.cjs
```

Compare every 0.7.0 PDF result hash with the matching uncapped 0.6.0 `reference` record. The original interface stopped at 300 and returned results only at completion. The new `first` metric is the first nonempty batch. `total` includes the tail. These are worker timings with no browser or network overhead. Each cold test uses a new worker and a new geometry folder. The OS may still cache file contents. `prepared` excludes prefetch time and uses a fresh geometry folder. `reopened` starts another worker, prefetches, and reuses the geometry written by the cold scan. `repeat` reuses the same process and query.

The mixed benchmark uses identical space-separated terms for both versions, including queries with no matches and searches with offsets, visibility, kind and paper filters. Check hashes and match counts before comparing latencies. It measures the underlying retrieval order. The library UI separately ranks groups on each page. The macOS `--webkit --long-reader` check on 0.7.0 includes 360 matches, 60 mounted rows and wraparound navigation in a real WebKit view.

## Checking multi-paper reading in 0.8.0

Run `upgrade.py` from the 0.8.0 checkout with a disposable library created by 0.7.0. On macOS, supply a local non-confidential text PDF for the loopback translation fixture.

```sh
python benchmarks/upgrade.py --repo "$PAPERMAP_070" \
  --app "$PAPERMAP_080_APP/Contents/MacOS/PaperMap" --pdf "$TEST_PDF" \
  --desktop --browser --workspace --webkit --study --graceful-quit --papers 100000 --idle
```

- `--study` enables the 360-page mixed-size fixture. The browser test selects papers, switches the panes, edits independent annotations, checks the evidence link and follows page 316 of a 372-page set. It checks the visible search window, resize, reload, keyboard shortcuts, single-pane layout and a record without a PDF.
- With `--webkit`, the native macOS WebKit test repeats the search, checks the highlight and restores pages 2 and 316. With `--desktop --graceful-quit` on macOS, the harness seeds a second-launch snapshot, moves that file aside after startup and verifies the state written by the actual desktop on quit. It expects pages 4 and 316, two zoom factors and the saved split ratio.
- The translation endpoint accepts only synthetic tests. The packaged upgrade test leaves model questions off. Run `python -m pytest tests/test_study.py tests/test_tracking_recovery.py` to exercise invented quotations, missing PDFs, changes during a response, transport errors, rate limits and source-specific retries with local test doubles.
- The `query_ui_ms` timer includes input, local requests and rendering the first 24 result rows. `two_pdfs_ms` ends once both reader controls report ready. It does not measure paint completion. Keep hardware, thermal state, library, queries and cache state constant for comparisons.

## Checking source recovery in 0.9.0

Use the repository Python environment and Node with Playwright and Chromium available. This fixture starts a disposable library on loopback with mocked HTTP responses. The screenshot directory must be new.

```sh
python -m pytest -q tests/test_source_health.py tests/test_tracking.py
python benchmarks/tracking_recovery.py --language zh-CN --screenshots /tmp/papermap-source-test
```

Repeat with `zh-TW`, `de` or `en` in a separate directory. Check diagnostics, the saved switch, partial retries, source filters and responsive layouts. The browser test verifies that the PubMed progress date stays unchanged and the fixture makes no model calls.

`python -m papermap --check-sources` is a separate **live** network test. It sends fixed public queries to the four providers, without opening a library. A nonzero exit status indicates at least one unavailable provider. Record the per-source categories alongside latency measurements.

## PaperMap 1.0.0

Run these commands from a checkout with the development dependencies installed. Build the appropriate extension in each tree before comparing native performance. `--repo` accepts an absolute path to the checkout to measure. Keep the clock date, host, scale, fixtures and repetition count the same across runs.

```sh
python packaging/build_native.py --test
python -m papermap --check-native
python benchmarks/research_index.py --repo "$PWD" --papers 100000 --candidates 10000 --reps 5
python benchmarks/research_index.py --repo "$PWD" --papers 1000000 --candidates 100000 --reps 5
python benchmarks/reference_matching.py --repo "$PWD" --count 8 --reps 5
python benchmarks/reference_matching.py --repo "$PWD" --count 200 --reps 5
PAPERMAP_DISABLE_NATIVE=1 python benchmarks/reference_matching.py --repo "$PWD" --count 200 --reps 5
```

For the 0.9.0 baseline run the same benchmark scripts from 1.0 with `--repo` pointing at a separate 0.9.0 source export. The index case builds synthetic metadata, not one million PDFs. Cold setup runs once. Warm and single-edit cases repeat membership probes against an existing database. Compare the score digest for every candidate and the digest of the 200-row result page as well as lookup probes. Peak RSS covers the whole benchmark process. Reference fixtures omit DOIs. Report the 8-reference comparison separately from the 200-reference Rust and Python compatibility paths.

### Offline and packaged checks

```sh
python -m pytest -q
PAPERMAP_DISABLE_NATIVE=1 python -m pytest -q
python benchmarks/research_flow.py --language zh-CN
python benchmarks/tracking_recovery.py --language en
python benchmarks/portable_roundtrip.py --service "$APP/Contents/MacOS/PaperMap-service"
python benchmarks/windows_macos.py --app "$APP/Contents/MacOS/PaperMap"
```

Set `APP` to a **disposable built bundle**. The round-trip test creates a fresh home and opens the packaged local service three times. It checks both Office formats, wrong password rejection, successful import, next-start selection, edits that stay in the original library and switching back. On macOS add `--webkit` to the portable round-trip command for a native offscreen check of filter alignment, bilingual abstracts and storage details. The two browser checks need Node, Playwright and its Chromium build. The research flow also tests eight window widths, delayed translation, targeted retry and preserving the visible original. Add `--screenshots` followed by a fresh directory to save synthetic screens. The window test needs a free foreground session on macOS and permission to send test events. It only targets the fixture process, never an app in `/Applications`. Screen capture permission is only needed with screenshots enabled. Test a new profile and an existing profile. Avoid real provider keys.

For the desktop upgrade exercise use a non-confidential text PDF, a separate 0.9.0 checkout and a packaged app. The local model fixture keeps jobs offline. Setting `--idle` adds just over two minutes for worker retirement and restart.

```sh
python benchmarks/upgrade.py --repo "$BASE" --app "$APP/Contents/MacOS/PaperMap" --pdf "$PDF" \
    --desktop --browser --workspace --webkit --study --graceful-quit --papers 100000 --idle
```

### Shortlists and toolbar alignment

```sh
python benchmarks/shortlist.py
python benchmarks/research_flow.py --language zh-CN --webkit
for lang in zh-CN zh-TW en de
do
    python benchmarks/research_flow.py --language "$lang" --layout
done
```

The local shortlist fixture has 100,000 candidates and 200,000 precomputed ratings. It checks stable ordering and deduplication for the first five results with one and two lenses. The median covers nine warm calls, with the first call reported separately. It excludes scoring, translation and rendering.

The optional layout sweep checks desktop routes and open panels at 17 widths from 330 to 1,740 CSS pixels using Chromium. Set `PM_LAYOUT_DARK=1` to check dark mode and `PM_LAYOUT_HEIGHT=600` to test the minimum main window height instead of 920. The fixtures include a trial paper without a PDF, version review, a stopped team run and a local draft with two revisions.

The sweep measures the centers of adjacent and nested controls, horizontal overlap and unintended overflow. It scrolls the active panes to the end and checks for controls obscured by floating buttons. The tolerance for vertical centers is one CSS pixel. It skips intentional scrollers, PDF gutters and user-supplied Markdown. The macOS WebKit run checks the new-paper controls on both the full feed and the five-paper list, including a 330 px viewport. These commands create disposable libraries. No configured model is needed.
