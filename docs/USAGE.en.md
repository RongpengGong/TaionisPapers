# Taionis Papers usage guide (details)

Previously **PaperMap**. Existing libraries stay in `~/PaperMap`. Older downloads still contain `PaperMap.app` or `PaperMap.exe`.

[← Back to README](../README.en.md) · [中文](USAGE.md)


Taionis Papers runs on your own computer. Drop paper PDFs into a folder and it will:

1. **Detect new papers** – read the DOI, verify it with Crossref / OpenAlex, and skip duplicates (renamed or moved copies, preprint vs. published version);
2. **Write a paper card** – one-sentence takeaway, study design, methods and software, key findings, limitations;
3. **Classify by research paradigm** – single-cell, spatial transcriptomics, wet-lab mechanism, clinical cohort, prediction model… (multi-label; the taxonomy is editable);
4. **Build a knowledge map** – one page per field with key papers, common tools, method progress and conflicting results between papers;
5. **Spot new directions** – when something does not fit the taxonomy, it collects a few papers, asks whether to create a new field, and writes a **study handbook**.

The Markdown cards can be opened in [Obsidian](https://obsidian.md). Projects, evidence, research memory and annotations also depend on a local SQLite database. Preserve the database, knowledge folder and attachments when migrating.

> **Privacy**: the text of each new paper (title, abstract, key sections) is sent to **the AI provider you choose** (e.g. DeepSeek). PDFs in excluded sub-folders (default `_private`, `drafts`) are never read or sent. Taionis Papers ships with no keys and sends nothing to its author.

## Install

**Download (recommended for non-programmers):** on macOS drag `Taionis Papers.app` into Applications and open it; on Windows double-click `TaionisPapers\TaionisPapers.exe`. On macOS, if you see "cannot verify developer", allow it under System Settings → Privacy & Security, and allow access to Documents/Downloads if asked. Taionis Papers opens its own window (with a Dock icon). Closing the window keeps it watching your import folders in the background; click the Dock icon or open the app again to bring the window back. Quit with ⌘Q.

**With Python ≥ 3.10:** `pip install .` (or `uv tool install .`) in the source folder, then run `papermap`.

## First use

1. **Connect a model** in Settings → AI services → Models and accounts. For a ChatGPT plan, select **Continue with ChatGPT**, authorize plan usage in the system browser, select an available model and its reasoning effort, then save. For a Claude subscription, install Claude Code on your computer and click **Sign in with official Claude Code**. Claude Code opens a browser from the terminal. Return to Settings after signing in and the account status refreshes automatically. Choose a model and reasoning effort, then click **Test connection** to send that model a short test message. Usage follows your local Claude Code account. For metered Anthropic API usage, select **Anthropic Claude API** separately and enter your API key. [Claude Code setup](https://code.claude.com/docs/en/setup). For an **Antigravity subscription**, install the official Antigravity CLI (`agy`), select this provider and sign in with Google. Choose a model and reasoning effort from the CLI catalog, or keep the current CLI model. Test the connection, then save to use it for chat, paper cards and translations that use the main model. [Antigravity CLI setup](https://antigravity.google/docs/getting-started?tab=cli). Each subscription remembers its own choice. The default option uses the model’s normal behavior. Taionis Papers sends the paper text through the selected service. See [ChatGPT plan eligibility](https://developers.openai.com/siwc/quickstart). For API access, choose *DeepSeek official* and paste a key from <https://platform.deepseek.com/api_keys>, or *Custom* with Base URL, key, protocol (OpenAI Chat Completions / OpenAI Responses / Anthropic Messages / Gemini API) and model name. Click **Test connection**, then save.
2. **Inbox folder** – open Settings → Library → Import and folders. The default is `~/PaperMap/inbox`. You can point it at Zotero's storage folder (`~/Zotero/storage`) – Taionis Papers only reads, never moves or renames files – or your downloads folder. Several folders are allowed.
3. **Add PDFs** – sub-folders are scanned too. Large batches (5+ papers by default) wait for you to confirm a cost estimate on the home page; interrupted runs resume where they stopped.

## Pages

Papers · Knowledge map (blue = method, orange = topic, grey = paper) · Fields (hub pages; "Consolidate now" rewrites overview/disagreements with citations) · Handbooks (part A only cites your library with DOIs; part B is labelled LLM background to verify) · Tools · Review (uncertain labels, unverified DOIs, proposed fields: establish / merge / reject) · Taxonomy editor · Costs · Settings.

Your own notes ("Relevance to me" in cards, "My notes" in field pages and handbooks) are never overwritten.

Use **继续阅读** in the library to return to your last reading position. To collect evidence across papers, select a passage in the PDF reader, click **摘到证据笔记**, and choose or create a research question. You can record whether the passage supports or challenges your interpretation, or flag it for review. You can also keep evidence from an AI answer: in 问 AI or a meeting, click the ❝ button after a page number, or **存为证据…** below the answer. Taionis Papers finds the matching sentences in the PDF, and you choose which to save under a research question. Open **证据笔记** in the sidebar and click **定位原文** to see the highlighted passage in its original PDF. You can also export the question and its excerpts as Markdown. Open the evidence comparison for a question to compare sample sources, units of analysis, methods, results and limitations across papers. Click a quotation to check the PDF, then record your assessment and any gaps.

Use the reader's figure and table selection tool to save a panel or table row with its label and your interpretation. To read an attached supplementary PDF, open the paper's files and logs. From the evidence notebook, a passage or region can be linked to another question with a separate stance and note. When papers under one question name a common dataset accession, open their source passages side by side and record your judgment about sample overlap.

On macOS, scanned pages gain a selectable text layer through Apple Vision on your Mac. Use **识别本页** to recognize a mixed-content page manually. Excerpts from recognized text carry an OCR label so you can check the transcription against the scan.

Under **设置 → AI 服务 → 翻译**, choose the default service for selected text. NiuTrans requires an App ID and API key. Zhipu's free GLM-4.7-Flash model requires a standard model API key. Tencent HY-MT2-Lite uses a Tencent Cloud TokenHub API key for Guangzhou. The settings page links to each provider. You can also choose a service for an individual paper under **翻译全文**. Taionis Papers saves completed passages and resumes the translation queue when you reopen the app. If a service fails, retry with the same settings to reuse the saved passages.

### Newer tools

- **New literature**: daily searches of OpenAlex, PubMed and bioRxiv/medRxiv around your fields, evidence gaps and followed authors, with a weekly digest notification. Titles and abstracts are translated automatically when your translation target is not English. "Put on trial" fetches a legal open-access PDF into the trial area; "Add to library" skips the trial.
- **On trial**: below "All papers" in the sidebar. Read, translate, take notes and ask AI about a paper before it joins the library; it is not classified and stays off field pages and the knowledge map. "Keep in library" classifies it; "Drop" moves it to the trash and it is not suggested again. Papers waiting more than two weeks are mentioned once in the weekly recap.
- **Writing**: pick papers (starred, purpose tag, group, field) and the model drafts a passage from their cards only, with every claim cited; export Word and BibTeX.
- **Citation check**: upload a Word manuscript; each citing sentence is checked against the cited paper's own text, with a verbatim quotation and page.
- **Clippings**: right-click any selected text to save it; a weekly AI digest groups clippings into cited knowledge points.
- **Ask AI** beside the paper title opens or closes the right-hand conversation. In the bilingual view, select original or translated text, right-click **Ask AI**, then send your question. You can choose any configured model and set the reasoning effort on supported subscription models. Ending a discussion keeps it under “Earlier discussions” and lets you review its summary for your notes.
- In the figure viewer, click **Ask AI** to discuss the figure while looking at it. Each question includes the current image, its caption and any AI explanation already saved. You can ask about a figure before generating an explanation.
- The bilingual view remembers your paragraph for each paper and translation in the current window, including when you switch papers, open the chat, or resize the window.
- **Right-click formatting** in cards (highlight, custom colours, bold) without opening the editor; every change can be undone from the card's version history.
- **Models never to use**: pick a model at the bottom of Settings → Models & accounts, or right-click a member that uses it in the meeting room or Ask AI and choose "Never use … again". It is then skipped everywhere, including automatic picks and stand-ins; members that used it move to their next model. "Allow again" brings it back. Your main model has to be changed before it can be excluded.
- **⌘K** (Ctrl+K) jumps to any page, paper, field or question; the sidebar folds into sections; one card on top of the paper list has three tabs (click again to fold it): three new papers a day (five or none in Settings), what to read today, and what you did today; candidates older than two weeks with low scores are folded away, never dismissed for you; **Missing PDFs** (in the sidebar, below On trial) looks for free copies again and then walks you through the publisher pages; near the end of a paper the reader offers to mark it read and keep one sentence as a note; **Status** (under More) checks model, index, backups, sync and background jobs.
- **Safety**: right-click a meeting or squad run in the Meeting room list to delete it, and restore it from "Recently deleted" below the list; deleted papers go to a trash for 30 days; the whole knowledge folder can be mirrored daily to an external drive or cloud folder.
- **Add by ID**: click **#** next to "Import PDF" (or press ⌘V outside a text box) and paste DOIs, PubMed IDs, PMC IDs, arXiv IDs or links. Open-access PDFs are downloaded and imported; the others wait under New papers → To download until you drag in the PDF.
- **Figure library**: click a plot type (UMAP, heatmap, spatial map, survival curve…), a purpose tag such as "figure reference", a group or a field; search the legends or show main figures only. In a figure, **Keep as reference** saves it with a note under "My reference figures", and the plot-type buttons correct the automatic guess.
- **Data resources**: click a repository, a use (generated / reused) or a paper scope, or search accessions, titles and context; the CSV export keeps the filters.
- **Agent squads** (in Meeting room: write the topic and choose "Have a squad write a report"): topic review, evidence check and new-paper triage; from a paper's AI chat, deep reading. Results are sourced reports plus proposals you accept one by one. "Models per member" picks a model per role and a cost cap.
- **Recap** (sidebar): today's activity, weekly and monthly reports with questions worth pursuing, next week's plan and a lab-meeting outline.
- **Languages**: the interface follows the system until you choose one (Settings → Appearance). Card language and translation target are set separately (Settings → Paper processing / Translate); "Language of existing cards" regenerates old cards in a new language after showing the cost.

## Plugins and local API

Open Skills to choose how Taionis Papers reads a paper. The list includes the built-in close-reading skill, skills installed for the current Taionis Papers library, and skills provided by enabled Taionis Papers plugins. Use Add skill to install a separate copy of a folder containing `SKILL.md`.

Open Settings → Application → Plugins and API to install the reading-club export template or Python event inspector. Issue a token there to let local tools query papers, import PDFs and subscribe to events. [Plugin guide and examples (Chinese)](../src/papermap/extension_examples/GUIDE.md)

To look up evidence from Claude Code or another local MCP client, create a read-only MCP token on the same settings page. Copy the Streamable HTTP configuration and keep Taionis Papers open. Ask the client to find excerpts marked as opposing your research question and return their page numbers and links to the original PDF. [Claude Code configuration example (Chinese)](../src/papermap/extension_examples/GUIDE.md#从-claude-code-查询-papermap-证据)

## Start at login

`papermap autostart install | status | uninstall` (macOS launchd, Windows Task Scheduler, Linux systemd). Then open <http://127.0.0.1:8765>. Quit from the bottom of the Settings page.

## Where data lives

`~/PaperMap/` – `config.yaml`, `papermap.db`, optional `taxonomy.yaml`, `logs/`, and `knowledge/` (papers, fields, handbooks, concepts, _pending) which you can open as an Obsidian vault. Back up the knowledge folder and database. The configuration may contain API keys. When moving to a new device, exclude the ChatGPT credential folder (`chatgpt/`) and sign in again. Optional git versioning of `knowledge/` is in Settings.

## Workbench in 1.0.2

Start with a library question such as “Which five papers did I add most recently?” No project folder is required. Choose a model above the composer. Review proposed edits or select read-only for a search task. Results go to the selected provider. See [access modes and model options](releases/v1.0.2.md#english).

In Meetings, open the material picker and select a collection to include papers in nested collections. Check the list before sending.

Open AI Assistant → Workbench or press ⌘2. Press ⌘1 for the library and ⌘3 for Meetings. Use Ask AI while reading, Meetings to discuss and Workbench to produce or review files and code.

1. Use ＋ beside Contacts to manage local agents. Add roles for installed tools or configure trusted ACP and standard input/output commands.
2. Start a task or create a group. Choose recipients with @ or the member buttons. With two or more recipients you can relay answers in order. Preview selected papers, saved comparisons, meeting discussions, minutes, memories and task history before sending.
3. For file tasks, link a trusted folder under File projects. Enable coding tools if needed. Review permission requests and inspect changes before keeping or reverting them.
4. The Mac workbench offers interactive zsh terminals and one-off checks. Verify the directory and command in the confirmation. Manual commands run with your account permissions.

See [permissions, quotas, file projects and undo](releases/v1.0.1.md#english). Upgrading from 1.0.0 retains existing workbench conversations and projects.

## Upgrading to 1.0.0

See the [1.0.0 workflow and recovery notes](releases/v1.0.0.md#english). Upgrading an existing 0.9.0 library retains its appearance, subscription progress and Europe PMC recovery choice.

- Open Research memory and create a project from papers. Add your first question, save a PDF passage under it and select a judgment on the map to revisit its history.
- Asking a question sends it and matching project PDF passages to the configured model. Only the writing role gets the background notes you choose. Inspect what each role receives before starting a two-role review. Check claims against the actual pages.
- In New papers, compare discovery and publication dates. Under Writing, choose papers and write locally or request a draft. The workbench previews Word text, revisions, spreadsheet cells and formula text offline.
- Open Settings → Backup to run a health check and create an encrypted `.pmap` package. Restore into an independent directory and choose the library for the next launch. Keep the password separately and store a second copy on another device.

Save your work and quit the old app. Back up the database, settings, external originals and entire knowledge folder. The ordinary database backup does not include PDFs, translations or Markdown files. Use one app version at a time with a given library. To roll back, keep any new work separately and use a pre-upgrade backup with the older app.

[Sources and recovery in 0.9.0](releases/v0.9.0.md) works with an existing 0.8.0 library. Open **New papers → Sources and recovery** and select **Test connections** to check fixed public queries. You can run a one-time check or opt in to automatic recovery when PubMed is temporarily unavailable. This sends affected search terms to Europe PMC. Only MED records are searched. Date coverage and syntax differ, so results can be incomplete. Choose **View results** to review them and retry PubMed independently when it recovers. Automatic recovery is off by default.

[Multi-paper reading in 0.8.0](releases/v0.8.0.md) opens an existing 0.7.0 library. Command-click or Ctrl-click to select 2–32 papers and choose **Read together**. Use **Side by side** in the tab strip to read the open papers. Each pane has its own page, zoom and annotations. Change papers using the titles. Drag a divider to resize or double-click to reset.

Press Shift-Command-F or Ctrl+Shift+F to find pages containing all terms across the selected main PDFs. Open a match on either side. **Compare evidence** filters methods, sample sizes, findings and saved quotations locally. Submitting a question sends your question, selected titles and relevant passages to the configured model and can incur charges. The app verifies quotation text and assigns source pages. Check whether each passage supports the conclusion yourself.

A normal desktop quit saves the layout and reading positions. A PDF replacement invalidates the corresponding zoom snapshot. Literature tracking can retry a failed source independently. Optional Europe PMC catch-up sends failed PubMed watch queries to that service once and preserves the PubMed progress date.

[Search in 0.7.0](releases/v0.7.0.md) works with the existing 0.6.0 library. In a PDF, press Command-F or Ctrl-F, type the text and press Enter. Start reading as soon as the first result arrives. Enter moves forward, Shift+Enter moves back and Esc clears the search. Use the left and right buttons to browse 60 results at a time. Changing the query cancels the previous search after the current batch.

In library search, `CD8+细胞` looks for both `CD8+` and `细胞` on the same PDF page or within the same indexed item. Use `"CD8+细胞"` to require the exact phrase. Related terms from the current taxonomy are optional. Each page contains up to 300 matches grouped and ranked by paper on that page. Expand a group to view every match, and follow a passage link to the original page. Jots have a separate list.

[The 0.6.0 reader](releases/v0.6.0.md) keeps the 0.5.0 schema, search index and desktop appearance. Include externally stored PDFs in your backup. Press Command-F or Ctrl-F to search a PDF. The reader can reuse text from the last two documents searched. Long documents load near the viewport. Scroll through the annotations panel to see more entries. Above 1 GiB of generated page images, background cleanup prioritizes duplicate scales and protects recent and in-flight responses.

[Version 0.5.0](releases/v0.5.0.md) includes the [0.4.0 core](releases/v0.4.0.md). Upgrade directly from 0.3.3. The first open adds missing indexes. For a list longer than one page, enter a result number and press Return. Open a second paper to show up to eight tabs. On macOS press Command-1, 2 or 3 for the library, workbench or meetings. Command-W closes the current tab or hides the last main window. Command-Q saves and quits.

[Version 0.3.3](releases/v0.3.3.md) reuses the 0.3.2 full-text index without rebuilding it or reimporting PDFs. For common queries with at least three characters per term, Rust selects the leading hits using the existing BM25 order. An active search sees a consistent snapshot while you edit notes. The next search sees committed changes. Repeated and refined searches can reuse statistics and row IDs in memory. Closing the library or restoring a backup clears the cache. Short and mixed terms, deep pages and queries over the memory budget still work through the existing search paths.

Upgrading from versions before 0.3.2 builds an index for two-character ASCII alphanumeric queries such as H2, CD and NK from existing text in the background. It uses up to 186 bytes per text record plus database page overhead. The original lookup stays available until indexing finishes. Each candidate is verified against the original text. Search previews decode just the excerpt where possible.

Upgrading an earlier library also indexes individual Han characters and adjacent pairs in the background from existing text. It keeps two-character searches on the existing 0.3.0 index, uses the previous lookup until single-character indexing finishes and allows note edits throughout. An interrupted upgrade resumes on the next launch. Routine checks reuse verified PDF digests when the file identity and timestamps are unchanged. For libraries with more than one page of records (80), the home activity summary checks notes when expanded. If an index needs repair, quit the app and run `papermap reindex --force` from the source environment. Allow time for a full read of available PDFs and make sure the files are local.

## Development

```bash
uv venv && uv pip install -e ".[dev,build]"
uv run --no-sync python packaging/build_native.py --test
uv run --no-sync python -m papermap --check-native
uv run --no-sync python -m pytest -q
uv run --no-sync python packaging/build.py
```

Release builds install the exact versions in `packaging/locks/`. After changing dependencies in `pyproject.toml`, run `python packaging/update_locks.py` (needs uv). Add `--upgrade` to move everything to newer versions, then run all tests.

Default builds require a Rust compiler and linker on the target OS. Native ranking also uses a C compiler and `sqlite3ext.h` to build the FTS5 adapter, with Python 3.12 or newer supporting extension loading at runtime. Desktop users need no compiler. For a build without Rust, skip the first two checks and pass `--python-only` to the build command.

The default package compiles a Tauri host and bundles the local Python service. Source launches use the compatibility window.

`--check-native` lists each engine. Ranking shows `Rust + FTS5` or `SQLite`. The exit code checks matching, Han and alphanumeric indexing, previews and the database and queue core. The packaged executable also prints the Tauri version. Set `PAPERMAP_DISABLE_NATIVE=1` to test Python and SQLite fallback paths while keeping the same desktop host. [Local performance tests](../benchmarks/README.md)

In Workbench → Manage agents, choose the Python SDK or CLI for Claude Code. The optional SDK runs from a separate environment at `~/.local/share/papermap/claude-sdk`. Install `claude-agent-sdk==0.2.201` there and authenticate using your own original Claude Code installation. The app does not bundle the SDK or its CLI. When the SDK is missing, the CLI remains available.
In File project settings you can opt into checks after each successful turn. Enter one trusted command per line. They run with local permissions in the first folder, once each, and may execute newly edited project code. Clear the field to disable them.

Expand a discrepancy warning to compare explicitly reported edits with actual file changes before checks run. Matching is heuristic and may miss or misinterpret statements.

Approvals and project rules collects pending requests across windows. You may remember an exact local command for one member in a trusted coding project. Remove rules there at any time. Changing folders or disabling code tools clears them.

After a minute without a reply, wait or stop. Restore interrupted requests as drafts, review prior actions and reselect materials and permissions before sending. Opening a supported direct task warms its isolated model catalog.

The composer shows context usage. Estimates use CLI token totals or visible text and may differ from actual occupancy. At 80% of a known limit, review a new task draft with the brief, file names and excerpts. Select materials and recipients before sending.

Local Agents displays the selected executable, version, login and model status. A live health check requires confirmation for each minimal request and consumes quota. Ordinary diagnostics send no chat prompt. Editing a member or replacing its command revokes existing command grants.

Expand the execution log to see one action per row and its duration when available. Open a row for paths and output. Follow the file changes link to inspect the actual turn snapshot.

Codex still runs once per turn with recent conversation excerpts. Use the editable handoff to preserve specific conclusions.

On Windows, enclose paths containing spaces in double quotes. The interactive terminal is currently macOS-only. Windows discovery and command execution still need verification on a Windows machine.

DeepSeek Harness desktop routes that use apiKeyEnv references appear by provider in the model picker. Reconnect older tasks for the sidebar menu. After editing routes in Harness, finish the active turn, refresh the model list and reconnect. Existing ACP definitions take precedence. Harness manages credentials.
