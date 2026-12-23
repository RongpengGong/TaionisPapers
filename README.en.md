# <img src="src/papermap/web/static/icon.png" width="56" align="center" alt=""> Taionis Papers

**A local research library for macOS and Windows.** Compare PDFs, save passages with their page numbers and check the citations in a draft. Your papers, notes and reading history stay in a library on your computer.

[Download Taionis Papers 1.0.2](https://github.com/RongpengGong/TaionisPapers/releases/tag/v1.0.2) · [What's new](docs/releases/v1.0.2.md#english) · [First steps](#try-it-with-one-paper)

**Try it for your next journal club.** Choose a collection in Meetings to bring in its papers and subcollections. In Workbench, ask an agent to find conflicting results. Follow the excerpts back to the PDFs before deciding what belongs in your notes. By default, you review proposed library edits before they run.

Formerly **PaperMap**. Existing libraries still open from `~/PaperMap`. Back up your library and quit the previous app before upgrading. Remote AI services receive the material you send or authorize an agent to retrieve.

[中文](README.md) · [User guide](docs/USAGE.en.md) · [Release notes](https://github.com/RongpengGong/TaionisPapers/releases) · [Report an issue](https://github.com/RongpengGong/TaionisPapers/issues)

![Research memory links a question to supporting, conflicting and unverified evidence.](docs/assets/screenshots/memory-en.png)

*In this 1.0.2 demo, a finding in sample A did not replicate in sample B. The researcher kept both results and flagged sampling density for review. Select an excerpt to revisit its source page.*

**Explore by task**　[Collect and screen](#discover) · [Read and annotate](#read) · [Organise a project](#organise) · [Write and check](#write) · [Work with AI](#collaborate) · [Pair a device](#pair)

<a id="discover"></a>

## Find papers worth reading

- **Bring in your existing library.** Drop in PDFs, watch a downloads folder or Zotero’s storage folder, paste DOIs, PMIDs, PMCIDs, arXiv IDs or a reference list, or import BibTeX and RIS files. Taionis Papers detects duplicates and looks for open-access full text. You can keep a paper’s record and attach the PDF later.
- **See why a paper turned up.** Track papers from OpenAlex, PubMed, bioRxiv and medRxiv. A recommendation tells you which paper in your library it cites, which evidence gap it may fill, or what you follow that it matched. The **recommendation score** helps sort the list. An optional **AI score out of 10** comes with a reason tied to the research question you chose.
- **Read before you decide.** In the trial reading area, you can read, annotate and take notes, then keep those materials when you add the paper to your library. To clear a backlog, preview papers below a threshold for the selected AI lens before marking them as uninteresting.

### Decide what to do with a recommendation

For a single-cell methods journal club, choose a screening lens for that topic. Read the reason, then put the paper on trial, add it to the library, save it for later or dismiss it. In this example **AI 8** rates the paper for the chosen lens and **3.0** is its recommendation score.

![New-paper card with a lens score, a reason and four decisions](docs/assets/screenshots/tour/screen-en.jpg)

<details>
<summary>See identifier import and the trial reading controls</summary>

**Import a batch.** Use the hash button beside Import PDF and paste one identifier per line. If you have the bibliography from a review, paste it as text and select the matched records.

![Add papers by ID dialog with two DOIs ready to import](docs/assets/screenshots/tour/import-en.jpg)

**After a trial read.** Translate, annotate or ask questions while the paper is on trial. Keeping it retains those records and adds it to classification and the knowledge map. You can also discard it here.

![Trial paper controls to keep the paper or discard it](docs/assets/screenshots/tour/trial-en.jpg)

</details>

<a id="read"></a>

## Read the paper and keep the evidence

![Taionis Papers reader showing the Scanpy PDF alongside an English paper card with the takeaway, research question and methods.](docs/assets/screenshots/reader-en.jpg)

*Keep a methods paper open beside its card. Select a passage to ask a question about it, or save the passage and its page number as evidence for your draft.*

| Question while reading | What you can do |
| --- | --- |
| What did the study actually do? | Review its question, design, samples, methods, findings and limitations on an editable card. Revisit an earlier version or run a reading skill for a second interpretation. |
| What does this passage or figure mean? | Read the original alongside a paragraph-aligned translation, translate a selection or ask about a figure. Follow page references in answers back to the PDF. Interrupted translations can resume. On macOS, local OCR helps with scanned pages. |
| Does this result support my claim? | Attach a quotation or figure region to a research question and mark it as supporting, conflicting or awaiting review. Compare samples, methods and limitations across studies. Recheck old excerpts when a preprint gains a published version. |
| Where did I see that figure? | Filter the gallery by plot type, caption, field or collection. Open the source PDF, move to another page and redraw a crop. Save figures with a note about what made them useful, then export a reference board. |
| Are these papers using the same data? | Look up GEO, SRA and other accessions across papers. See which study produced a dataset and which reused it, then check the original cohorts. Export the resource table as CSV. |

![Detail of Figure 1 from Scanpy with its caption, plot types, reference collection and controls to redraw the crop or open the source.](docs/assets/screenshots/figures-en.jpg)

*The PDF and Figure 1 are from the [Scanpy paper by Wolf, Angerer and Theis](https://doi.org/10.1186/s13059-017-1382-0) (2018, [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)). The screenshots use a separate example library with a card prepared for this walkthrough.*

### Turn a passage into an evidence note

Select a sentence in the PDF, attach it to a research question, and record how it bears on the question. This excerpt retains page 1 of the Scanpy paper. Open the source to reread it in context, or reuse the same excerpt under another question.

![A supporting excerpt with the paper, page, reader note and link back to its source](docs/assets/screenshots/tour/evidence-en.jpg)

<details>
<summary>Explore translation, reading skills, full-text search and data resources</summary>

**Translation.** Keep the PDF on the left and read alternating source and translated paragraphs on the right. Check a term, quantity or negation against the original without switching documents. Interrupted full-text jobs can resume.

![Scanpy abstract alongside English source paragraphs and their Chinese translation](docs/assets/screenshots/tour/translation-en.jpg)

**Reading skills.** Pick a default interpretation or add a skill folder of your own. Select the skill in a paper’s detail view. Its output stays with the paper, so you can keep several readings of the same study.

![Default skill, built-in reading instructions and controls for adding a skill](docs/assets/screenshots/tour/skills-en.jpg)

**Full-text search.** If you remember a phrase but not the title, search the PDF text, cards, notes, annotations, translations, skill readings and jots. Filter by content type and open the page behind a hit.

![Search results grouped under the Scanpy paper with matching passages and page numbers](docs/assets/screenshots/tour/search-en.jpg)

**Data and code.** Browse accessions and repositories extracted from the full text. Filter by source and role, open the repository or return to the paper. Switch to the dataset view to find other papers mentioning the same accession.

![Code repositories extracted from the sample paper, with source pages and CSV export](docs/assets/screenshots/tour/resources-en.jpg)

</details>

<a id="organise"></a>

## Bring several papers to bear on one question

**Build a field guide.** A paper can belong to several methods and topics. The knowledge map connects fields, papers, research questions and citations within your library. A field page brings together representative studies, tools, methodological advances and conflicting findings. Create a standalone handbook, annotate Markdown passages, or merge fields and handbooks with the option to undo.

**Keep track of what would change your mind.** Record a gap such as “Has anyone reproduced this result in an independent cohort?” When a new paper arrives, compare it with the earlier evidence and decide whether to update your judgement. Daily, weekly and monthly recaps can be filtered by project. Bring open questions, recent excerpts and the reading backlog into your next lab meeting.

**Work within a project.** Link research questions, collections, fields, individual papers and cross-paper notes to the same project. A paper can serve several projects. Library Q&A and agent squads can limit their search to just one of them.

<details>
<summary>See the example library’s knowledge map</summary>

![A research question about zero counts connects to the single-cell RNA-seq field. Grey paper nodes connect individual studies to their methods.](docs/assets/screenshots/map-en.jpg)

</details>

### Compare the evidence across two papers

Two papers can both discuss scale while counting different things. Wolf and colleagues report a **cell count**. Li and colleagues report a **dataset count** for their benchmark. Put the two excerpts under the same question and compare their units of analysis. Empty cells identify details still to look up in the papers.

![Evidence comparison showing cell count and dataset count under the same research question](docs/assets/screenshots/tour/compare-en.jpg)

*Second paper in the comparison: [Li et al., Nature Communications, 2023](https://doi.org/10.1038/s41467-023-37168-7).*

<details>
<summary>See how projects, handbooks, jots and recaps fit together</summary>

**A project gathers one line of research.** Link questions, papers, collections and fields to see its goal, evidence gaps and materials together. Start a question from the project to restrict the answer to its papers.

![A journal club project with its goal, research question and linked materials](docs/assets/screenshots/tour/project-en.jpg)

**A handbook keeps a reusable reading method.** Turn “How do I read a single-cell methods paper?” into a reading order and checklist. Keep it independent or link it to a field. Mark passages in the Markdown text as you go.

![A reading handbook with an order of work, journal club checklist and linked field](docs/assets/screenshots/tour/handbook-en.jpg)

**Jots hold ideas that span papers.** Write down what to check next and link it to a project or paper. Page-specific annotations can stay with their source in the reader.

![A journal club jot linked to its research project](docs/assets/screenshots/tour/jots-en.jpg)

**Recaps help you pick up where you left off.** Choose a day, week or month and filter by project. Review pending decisions, saved excerpts and jots. Weekly and monthly reports can also feed a meeting outline.

![A project recap separates pending decisions from completed work](docs/assets/screenshots/tour/recap-en.jpg)

</details>

<a id="write"></a>

## Check the citations in a draft

Choose a set of papers in the writing view and draft a cited passage from their cards. Gaps in the evidence are listed separately. If you already have a Word manuscript, open Citation Check. It matches cited sentences to papers in your library and shows where the source supports, partly supports or contradicts a statement, or where support could not be found. Open the quotation at its page in the PDF before deciding whether to narrow a claim or change its citation.

Export writing as Word or Markdown and references as BibTeX or RIS.

**Choose sources and output in the writing view.** For a journal club, select the papers on the agenda and ask for a paragraph about the scale of the Scanpy analysis. Set the language, length and citation style. The saved draft retains its references and can go straight to Citation Check.

![Writing view with topic, paper selection, citation style, saved paragraph and references](docs/assets/screenshots/tour/draft-en.jpg)

**Inspect a claim sentence by sentence.** In this example, the draft’s “more than one million cells” links to page 1 of Wolf 2018. Open the quotation to read its context. For a partially supported sentence, use that evidence to narrow the wording before exporting the report.

![Citation-check result with the manuscript sentence, cited paper, source wording and page](docs/assets/screenshots/tour/check-en.jpg)

*The screening scores, draft, citation verdict and workbench conversation are prepared examples shown in the v0.2.24 desktop interface.*

<a id="collaborate"></a>

## Agent squads, meetings and the workbench

| What you need | How it works |
| --- | --- |
| **A sourced deliverable → Agent squad** | In the meeting room, choose "Have a squad write a report". Assign a topic review, evidence check, new-paper triage or close reading. A lead divides the work, members search and read, and a critic examines the conclusions. Choose models by role, set a budget, follow progress and decide which proposals to accept. |
| **A discussion → Meeting room** | Bring papers, fields or handbooks to a journal club or research group meeting. Agree on the participants and their roles with the chair. Call on a member, delegate a question one-to-one or open a submeeting whose findings come back to the parent discussion. Resume the meeting later and revise its minutes. |
| **Workbench** · Search and organize | Ask an agent to list unread papers, retrieve evidence or propose a collection. Review the affected papers before approving edits. Link a folder only when a task needs project files. Each agent uses its own account and quota. |

![The six meeting rooms cover weekly review, research group meetings, literature seminars, experimental design, manuscript workshops and open discussion.](docs/assets/screenshots/rooms-en.jpg)

**Choose a built-in squad.** A topic review needs searchers, readers, a critic and a writer. An evidence check focuses on individual claims. New-paper triage helps prioritise a reading queue. Choose the sources, role models and spending cap for the run.

![Built-in squads for a topic review, evidence check and new-paper triage, with their roles](docs/assets/screenshots/tour/squad-en.jpg)

<details>
<summary>See a journal club meeting plan and a workbench file diff</summary>

**Plan the discussion.** Give the literature seminar a specific question and select materials from fields, tools, handbooks and papers. Pick participants yourself or ask the chair for a roster, then assign one member the methods and another the limitations.

![Seminar form with a question, material picker, participation mode and briefing for the chair](docs/assets/screenshots/tour/planner-en.jpg)

**Inspect a file change.** This example adds two agenda items to a journal club outline. Open the changed file to see the line diff, then keep it, undo that file or restore the pre-prompt snapshot. The workbench requires a separately configured engine.

![Line diff for outline.md with controls for undoing one file or restoring the round](docs/assets/screenshots/tour/workbench-en.jpg)

</details>

## Try it with one paper

1. **Install the app.** On macOS, quit the previous version, unzip the download and move Taionis Papers.app into Applications, replacing the existing copy when upgrading. On Windows, extract the whole ZIP and run TaionisPapers.exe from the extracted folder. The desktop window requires Edge WebView2. [Installation guide](docs/USAGE.en.md)
2. **Open a paper.** Drag in a PDF or choose **Import sample papers** to add six open-access papers in their own collection.
3. **Try the reading tools.** In Settings → AI services → Models and accounts, connect a supported subscription or API and test the connection. Open a paper card, read a passage, then ask a question about it or save your first evidence note. The interface supports English, German, Simplified Chinese and Traditional Chinese. You can choose a separate language for generated content.

<a id="pair"></a>

**Phone and tablet pairing.** If you already have the Android or HarmonyOS companion, scan the desktop pairing code on the same Wi-Fi network. Depending on the permissions you grant, you can download papers for offline reading, sync excerpts and reading progress, edit markings or delegate model requests to the computer. Find available desktop builds on the release page linked above.

**Choose permissions for the task.** Share the new-paper list for browsing on a tablet. Enable editing when the phone should accept papers or redraw figures. Grant processing separately when the phone should ask the desktop to translate or generate a paper card.

![Desktop sharing permissions for browsing lists, editing the library and delegating processing](docs/assets/screenshots/tour/pairing-en.jpg)

## Storage, models and integrations

- **Local files.** PDFs, cards, translations and notes live in your knowledge folder. Markdown files open directly in Obsidian or another editor. SQLite holds the index and application state. Back up the database or sync the library to a drive or cloud folder of your choice.
- **Model access and cost.** Connect supported ChatGPT, Claude or Antigravity subscriptions, or use APIs such as DeepSeek, OpenAI and Anthropic or compatible endpoints. Remote model and translation services receive the text or images needed for the task. Workbench files are processed by your chosen engine. Costs depend on the provider and model. The app includes usage tracking and budget settings.
- **Connect other tools.** The `papermap query` command and a local read-only MCP interface expose papers, source passages and evidence. A plugin interface supports extensions. See the [user guide](docs/USAGE.en.md) for commands, permissions and configuration.

<details>
<summary><b>Run from source and develop</b></summary>

Use Python 3.10 or later. In an activated virtual environment, run

```bash
git clone https://github.com/RongpengGong/TaionisPapers.git
cd TaionisPapers
python -m pip install -e ".[dev,desktop]"
papermap
```

[Taionis Papers 0.9.0](docs/releases/v0.9.0.md) adds connection tests under **New papers → Sources and recovery**. If PubMed is temporarily unavailable, optionally send the affected search terms to Europe PMC. Automatic recovery is off by default. Each source keeps its own progress. Existing 0.8.0 libraries work directly.

[Taionis Papers 0.8.0](docs/releases/v0.8.0.md) opens two PDFs side by side. Select 2 to 32 papers for local full-text search, evidence comparison and optional questions with linked quotations. The desktop restores the reading layout after a normal quit and keeps the existing 0.7.0 library and themes.

[Taionis Papers 0.7.0](docs/releases/v0.7.0.md) streams all matches in a PDF. Use Enter and Shift+Enter to jump between them. Library search understands mixed terms such as `CD8+细胞`, preserves quoted phrases, and lets you page through results sorted by relevance or match count. Upgrade from 0.6.0 with the existing library.

[Taionis Papers 0.6.0](docs/releases/v0.6.0.md) speeds up repeated PDF searches and long-document zoom. Rust stores glyph geometry, extracts search context and plans page image eviction. Highlights update by page. Upgrade directly from 0.5.0 with the existing library, themes and shortcuts.

[Taionis Papers 0.5.0](docs/releases/v0.5.0.md) uses Rust and Tauri for desktop windows and menus. The library loads rows on demand and supports jumps by result number. Each window keeps up to eight paper tabs and two live PDF readers. A bundled Python service runs PDF, AI, translation and extension features.

Run tests with `python -m pytest -q` or start the web interface with `papermap serve --port 8799`. The Rust core in [0.4.0](docs/releases/v0.4.0.md) manages database connections, transactions, job scheduling, search planning and ranking. The first open adds a type index to the existing SQLite library.

Desktop builds include the compiled module. For a source build, install Rust with Cargo and run `python packaging/build_native.py --test`. Native ranking also needs a C compiler, SQLite extension headers and Python 3.12 or newer with extension loading support. Run `python -m papermap --check-native` to check each engine. Ranking falls back to SQLite when necessary.

To package the desktop app, install `.[build]` and run `python packaging/build.py` on the target platform. Use `--python-only` if you have no Rust toolchain. [Developer and user guide](docs/USAGE.en.md) · [Performance tests](benchmarks/README.md)

</details>

## Sponsor

Taionis Papers is a personal side project, free and open source. If it saves you time, you can buy the author a coffee ☕

<table align="center">
  <tr>
    <td align="center"><img src="docs/assets/sponsor/paypal.jpg" alt="PayPal" width="200"><br><sub>PayPal</sub></td>
    <td align="center"><img src="docs/assets/sponsor/wechat.png" alt="WeChat Pay" width="200"><br><sub>WeChat Pay</sub></td>
    <td align="center"><img src="docs/assets/sponsor/alipay.jpg" alt="Alipay" width="200"><br><sub>Alipay</sub></td>
  </tr>
</table>

---

## Acknowledgements

* Metadata from [Crossref](https://www.crossref.org/) and [OpenAlex](https://openalex.org/); new literature from OpenAlex, [PubMed](https://pubmed.ncbi.nlm.nih.gov/) and [bioRxiv / medRxiv](https://www.biorxiv.org/); open-access full text from [PMC Open Access](https://pmc.ncbi.nlm.nih.gov/tools/openftlist/).
* PDF parsing with [PyMuPDF](https://pymupdf.readthedocs.io/), the note editor is built on [Tiptap](https://tiptap.dev/), the desktop window on [Tauri](https://tauri.app/) with [pywebview](https://pywebview.flowrl.com/) available for compatibility builds.
* Thanks to [Claude](https://claude.ai) (Anthropic) for help during development.

## License

See [LICENSE](LICENSE). Third-party components and their licenses are listed in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
