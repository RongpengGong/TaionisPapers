# Taionis Papers usage guide (details)

Previously **PaperMap**. Existing libraries stay in `~/PaperMap`. Older downloads still contain `PaperMap.app` or `PaperMap.exe`.

[← Back to README](../README.en.md) · [中文](USAGE.md)


Taionis Papers runs on your own computer. Drop paper PDFs into a folder and it will:

1. **Detect new papers** – read the DOI, verify it with Crossref / OpenAlex, and skip duplicates (renamed or moved copies, preprint vs. published version);
2. **Write a paper card** – one-sentence takeaway, study design, methods and software, key findings, limitations;
3. **Classify by research paradigm** – single-cell, spatial transcriptomics, wet-lab mechanism, clinical cohort, prediction model… (multi-label; the taxonomy is editable);
4. **Build a knowledge map** – one page per field with key papers, common tools, method progress and conflicting results between papers;
5. **Spot new directions** – when something does not fit the taxonomy, it collects a few papers, asks whether to create a new field, and writes a **study handbook**.

Everything is plain Markdown that opens in [Obsidian](https://obsidian.md), but you can also just use Taionis Papers's built-in web pages.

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
- **⌘K** (Ctrl+K) jumps to any page, paper, field or question; the sidebar folds into sections; one card on top of the paper list has three tabs (click again to fold it): three new papers a day (five or none in Settings), what to read today, and what you did today; candidates older than two weeks with low scores are folded away, never dismissed for you; **Missing PDFs** (in the sidebar, below On trial) looks for free copies again and then walks you through the publisher pages; near the end of a paper the reader offers to mark it read and keep one sentence as a note; **Status** (under More) checks model, index, backups, sync and background jobs.
- **Safety**: deleted papers go to a trash for 30 days; the whole knowledge folder can be mirrored daily to an external drive or cloud folder.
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

## Development

```bash
uv venv && uv pip install -e ".[dev,build]"
pytest
python packaging/build.py   # build on each target OS
```
