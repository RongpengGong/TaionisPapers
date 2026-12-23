# <img src="src/papermap/web/static/icon.png" width="56" align="center" alt=""> Taionis Papers

**在自己的电脑上读论文、整理证据、核对引用。** Taionis Papers 是一款适用于 macOS 和 Windows 的本地文献管理软件。两篇 PDF 可以并排读，摘录能带着页码存到同一个研究问题下。写稿时，点开一条引用就能回到原文，核对它究竟支持哪句话。

[下载 Taionis Papers 1.0.2](https://github.com/RongpengGong/TaionisPapers/releases/tag/v1.0.2) · [新版变化](docs/releases/v1.0.2.md) · [安装后先试一篇](#安装后先试一篇)

**下次准备组会，可以从一个分组开始。** 在会议室选中分组，连同子分组里的论文一起加入讨论。打开工作台，让 Agent 找出结论不一致的研究。逐条回到 PDF 核对原文，再决定把哪些论文归入「待复核」。默认设置下，改动文献库前会先列出操作单，等你确认。

原名 **PaperMap**，沿用 `~/PaperMap` 文献库。升级前请先备份并退出旧版。使用远程 AI 时，你主动发送或授权查询的资料会交给所选服务商。

[English](README.en.md) · [使用指南](docs/USAGE.md) · [版本更新](https://github.com/RongpengGong/TaionisPapers/releases) · [报告问题](https://github.com/RongpengGong/TaionisPapers/issues)

![科研记忆把同一研究问题下的支持证据、反例和待核对项连在一起。](docs/assets/screenshots/memory-zh.png)

*1.0.2 演示数据。样本 A 中的差异在样本 B 中没有复现。研究者把两条结果留在同一个问题下，并把取样密度列为待核对项。选中摘录即可回到原文页。*

**按任务看图**　[收集与筛选](#discover) · [精读与摘录](#read) · [项目与知识库](#organise) · [写作与核对](#write) · [AI 协作](#collaborate) · [移动配对](#pair)

<a id="discover"></a>

## 找到值得读的论文

- **把已有文献带进来。** 拖入 PDF，监听下载目录或 Zotero 的 `storage` 文件夹，也可以粘贴 DOI、PMID、PMCID、arXiv 编号或一段参考文献，或导入 BibTeX、RIS。Taionis Papers 识别重复文献，寻找开放获取全文。暂时拿不到 PDF 的论文也能先收录，之后再补文件。
- **看懂一篇新论文为什么出现在这里。** 新文献追踪覆盖 OpenAlex、PubMed、bioRxiv 和 medRxiv。每张卡说明它引用了哪篇库内论文、命中了哪个研究缺口或关注项。**推荐分**用于排序；启用 AI 视角后，还会显示独立的 **0–10 分 AI 评分**和理由。换个研究问题，同一篇论文值得读的原因也会不同。
- **先试读，再收进正式库。** 在「试读区」读 PDF、记笔记、做标注，决定收录时一起带进正式文献库。积累了许多候选时，可按当前视角预览低于门槛的论文，再确认移入「不感兴趣」。

### 从一张推荐卡决定下一步

例如，要给单细胞方法组会选论文，可以把「单细胞方法」设为筛选视角。先读推荐理由，再决定收进试读区、直接收录、稍后看或不感兴趣。图里的 **AI 8** 是针对该视角的示例评分，**3.0** 是推荐排序分。

![带 AI 评分、推荐理由和四种处理操作的新文献卡片](docs/assets/screenshots/tour/screen-zh.jpg)

<details>
<summary>看按编号导入和试读区的操作</summary>

**批量导入。** 点「导入 PDF」旁的井号，把多条编号分行贴入。手里只有一篇综述的参考文献表时，也可以整段粘贴，等匹配完成后逐条勾选。

![按编号添加论文的窗口中填入了两条 DOI](docs/assets/screenshots/tour/import-zh.jpg)

**试读结束时。** 试读论文可以翻译、标注和提问。正式收录会保留这些记录，并让论文进入分类和知识地图；不值得继续读的可以在这里丢掉。

![试读论文顶部的收录到文献库和丢掉按钮](docs/assets/screenshots/tour/trial-zh.jpg)

</details>

<a id="read"></a>

## 读原文、看图，留下能找回的证据

![Taionis Papers 桌面阅读器。左侧是 Scanpy 论文的 PDF，右侧是包含结论、研究问题和方法的中文卡片。](docs/assets/screenshots/reader-zh.jpg)

*读方法论文时，把 PDF 和卡片并排打开。想追问某个结论，可以选中原文问 AI；值得在稿件中引用的段落，可以连同页码保存为证据。*

| 阅读时遇到的问题 | 在 Taionis Papers 里怎么做 |
| --- | --- |
| 这篇到底研究了什么？ | 论文卡片把研究问题、设计、样本、方法、发现和局限放在同一页。可以编辑卡片、查看历史版本，或用阅读技能另做一次精读。 |
| 这段英文或这张图怎么理解？ | 原文和译文逐段对照，全文翻译中断后可续跑。可划词翻译、就选区或图片问 AI，并沿回答里的页码回查。在 macOS 上，扫描 PDF 可用本机 OCR 辅助阅读。 |
| 这句话能不能支撑我的判断？ | 把原句或图表区域摘到研究问题下，标记「支持」「相反」或「待核对」。并排比较多篇论文的样本、方法和局限；预印本更新为正式版后，还能核对旧摘录的位置。 |
| 我记得有张图，但想不起出自哪篇？ | 在图片库按图型、图注、学科或分组筛选。打开图片即可回到原文，必要时跨页重新框选。收藏时写下想借鉴的细节，再导出参考图板。 |
| 几篇论文是不是用了同一批数据？ | 按 GEO、SRA 等数据登录号查看相关论文，区分研究产生与复用的数据，再回原文核实队列是否重叠。资源表可导出 CSV。 |

![Scanpy 图 1 的图片详情。原图旁显示图注、图型标签、收藏、重新框选和返回原文的入口。](docs/assets/screenshots/figures-zh.jpg)

*论文截图和图 1 来自 Wolf、Angerer 与 Theis 的 [Scanpy 论文](https://doi.org/10.1186/s13059-017-1382-0)（2018，[CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)）。截图使用独立示例库，右侧论文卡片为演示整理。*

### 把一段原文变成证据笔记

在 PDF 中选中原句，选一个研究问题，标出它与问题的关系，再写自己的判断。图中的摘录保留了 Scanpy 论文的第 1 页。以后点「定位原文」可以重新读上下文；同一条摘录也能用于另一个问题。

![标记为支持的证据摘录，含论文、页码、个人判断和定位原文入口](docs/assets/screenshots/tour/evidence-zh.jpg)

<details>
<summary>看对照翻译、精读技能、全文搜索和数据资源</summary>

**对照翻译。** 左侧保留 PDF，右侧逐段显示原句与译文。读到术语、样本量或否定句时可以直接对照；全文任务中断后能够接着翻。

![Scanpy 摘要与右侧的中英逐段对照译文](docs/assets/screenshots/tour/translation-zh.jpg)

**阅读技能。** 在「技能」页选默认解读方式，也可以添加自己的技能文件夹。在论文详情选择技能，生成的解读随该篇论文保存；同一篇可以保留不同技能的结果。

![技能页的默认选择、内置技能说明和添加技能入口](docs/assets/screenshots/tour/skills-zh.jpg)

**全文搜索。** 记得原词但想不起文章名时，可以一次搜索 PDF 正文、卡片、笔记、批注、译文、技能解读和随笔，再按内容类型缩小范围。正文结果带页码和命中片段。

![搜索 Scanpy 后按论文分组的命中片段和页码](docs/assets/screenshots/tour/search-zh.jpg)

**数据与代码。** 从论文全文提取登录号和代码地址。按资料来源和用途筛选，点开外部记录或回到论文；切到按数据集查看，可以追查同一登录号出现在哪些研究里。

![从示例论文提取的代码仓库、原文页码和 CSV 导出入口](docs/assets/screenshots/tour/resources-zh.jpg)

</details>

<a id="organise"></a>

## 让多篇论文回答同一个问题

**从单篇到学科。** 每篇论文可以同时属于多个方法和主题。知识地图连接学科、论文、研究问题和库内引用；学科页汇集代表文献、常用工具、方法进展和相互矛盾的发现。你可以独立创建学习手册，标记 Markdown 段落，合并学科或手册，也能撤销合并。

**从证据到下一步。** 先记下一个缺口，例如「这一结果有没有在独立队列复现？」。新论文到来时，可以对照旧证据，查看它改变了哪项判断，再决定是否采纳更新。按项目查看日、周、月回顾，可把未决问题、阅读积压和本周摘录整理成组会大纲。

**按项目查找。** 一个课题可以关联研究问题、分组、学科、单篇论文和跨论文的随笔。同一篇论文可以服务于多个项目；全库问答和智能体小队也可以把范围限定在其中一个项目。

<details>
<summary>查看示例库的知识地图</summary>

![知识地图中，紫色研究问题「如何处理单细胞数据中的零计数？」连到单细胞转录组学科，灰色论文节点连到各自的方法学。](docs/assets/screenshots/map-zh.jpg)

</details>

### 对照两篇论文的证据

两篇论文都谈「规模」，指的却可能是不同的量。示例中，Wolf 等人报告的是**细胞数**，Li 等人报告的是用于评测的**数据集数**。把两条原句放进同一问题的「比较／分析单位」列，就能看出它们不能直接比较。留白的列提示你还需要去原文查什么。

![两篇论文的分析单位并列显示，摘录分别以细胞和数据集为单位](docs/assets/screenshots/tour/compare-zh.jpg)

*对照表第二篇来自 [Li 等，Nature Communications，2023](https://doi.org/10.1038/s41467-023-37168-7)。*

<details>
<summary>看研究项目、手册、随笔和回顾的区别</summary>

**项目汇总一个课题。** 把问题、论文、分组和学科关联到项目，首页就能同时看到目标、缺口和相关材料。点「在这个项目里提问」可把问答限定在这个课题的论文中。

![单细胞方法组会项目的研究目标、问题和资料](docs/assets/screenshots/tour/project-zh.jpg)

**手册保存可复用的读法。** 例如把「怎样读一篇单细胞方法论文」写成阅读顺序和检查清单。手册既可独立保存，也能关联学科；选中 Markdown 段落后可高亮或加粗。

![由阅读顺序、组会清单和关联学科组成的学习手册](docs/assets/screenshots/tour/handbook-zh.jpg)

**随笔记录跨论文的想法。** 把「下次要查什么」写下来，用双向链接连到项目或论文。属于某一篇文章的批注和页码仍可留在阅读器里。

![用项目链接保存的一条组会准备随笔](docs/assets/screenshots/tour/jots-zh.jpg)

**回顾用于接着做。** 选今天、本周或本月，再选项目。查看等你处理的事项、已完成的摘录与随笔；周报和月报还能用来准备下次组会。

![按项目筛选的回顾，分列待处理事项和已完成记录](docs/assets/screenshots/tour/recap-zh.jpg)

</details>

<a id="write"></a>

## 写稿时逐句核对引用

在「写作」里选定一组论文，按主题生成带出处的段落，缺失的证据单独列出。已有稿件也能从这里接上：将 Word 文档交给「引用核对」，Taionis Papers 会把稿件中的句子与库内被引论文匹配，列出支持、部分支持、未找到依据或相反的结果。点原句和页码回到 PDF，自己决定保留表述、缩小结论还是换一篇引用。

写作结果可导出为 Word 或 Markdown，参考文献可导出 BibTeX 或 RIS。

**在写作页指定材料和输出。** 例如只选组会要讲的论文，填写「介绍 Scanpy 处理的数据规模」，选择语言、篇幅和作者年份或编号格式。保存的草稿保留引用列表，可以直接送去核对。

![写作页显示段落主题、论文范围、引用格式、草稿和参考文献](docs/assets/screenshots/tour/draft-zh.jpg)

**逐句看依据。** 下面的示例把草稿中的「超过一百万个细胞」连到 Wolf 2018 的第 1 页。点引文能回到原文。处理「部分支持」时，可以据此缩小原句的范围，再导出核对报告。

![引用核对结果含草稿句子、被引论文、原文短句和页码](docs/assets/screenshots/tour/check-zh.jpg)

*筛选分数、写作段落、核对判断和工作台对话均为手工准备的演示记录；界面取自桌面版 v0.2.24。*

<a id="collaborate"></a>

## AI 小队、会议室与工作台

| 什么时候用 | 可以交给它什么 |
| --- | --- |
| **智能体小队** · 需要一份有出处的交付物 | 在会议室首页选「交给小队写报告」。指定课题综述、证据核对或新文献分诊。队长拆任务，成员检索和精读，质疑员检查结论。你可以给不同角色选模型、设置预算、查看进度，再决定采纳哪些提议。 |
| **会议室** · 需要来回讨论 | 为组会或文献 Seminar 选论文、学科、手册等材料，会前与队长商量名单和分工。会议像群聊一样进行：直接说想法，由 AI 主持判断该谁回应，也可以 @ 某位成员或开子会议，让结论逐级汇总。下次打开同一场记录，可以继续讨论和修改总结。 |
| **工作台** · 查库与整理 | 可以先问「最近收进来的五篇论文里，哪些还没读？」再让 Agent 把选中的论文加入分组。操作单会列出受影响的论文。只有处理项目文件时才需要关联目录。外部 Agent 使用各自的登录与额度。 |

![会议室提供周常复盘、课题组会、文献 Seminar、实验设计讨论、论文写作会和自由讨论。](docs/assets/screenshots/rooms-zh.jpg)

**选择一个内置小队。** 课题综述会用到检索员、精读员、质疑员和执笔员；证据核对更关注逐条主张是否站得住；新文献分诊则帮你安排阅读优先级。选定任务后可以调整资料范围、角色模型和本轮费用上限。

![内置的课题综述、证据核对和新文献分诊小队及各自角色](docs/assets/screenshots/tour/squad-zh.jpg)

<details>
<summary>看文献 Seminar 的筹备和工作台文件改动</summary>

**会前把分工谈清楚。** 为文献 Seminar 写下具体议题，从学科、工具、手册和论文里挑材料。可以手动点名，也可以让主持人推荐名单，再要求一位成员讲方法、另一位专门找局限。

![文献 Seminar 的议题、资料选择、参会方式和会前分工输入框](docs/assets/screenshots/tour/planner-zh.jpg)

**核查一次文件修改。** 工作台示例给组会提纲增加了两项议程。右侧「改动」按文件列出差异；点文件名可逐行看改了什么，再决定撤销这个文件，还是恢复到提问前。工作台需要单独配置可用引擎。

![outline.md 的逐行差异、单文件撤销和整轮恢复按钮](docs/assets/screenshots/tour/workbench-zh.jpg)

</details>

## 安装后先试一篇

1. **安装。** Mac 退出旧版，解压后将 `Taionis Papers.app` 移入「应用程序」，更新时选择替换。Windows 解压整个 ZIP，在文件夹中运行 `TaionisPapers.exe`，桌面窗口需要 Edge WebView2。[安装说明](docs/USAGE.md#安装)
2. **打开一篇论文。** 拖入自己的 PDF；想先看看效果，可点「导入示例论文」，把六篇开放获取论文加入单独分组。
3. **试用 AI 阅读。** 在「设置 → AI 服务 → 模型与账号」连接支持的订阅或 API，测试连接后打开论文卡片。读一段原文，再选中它提问，或保存第一条证据笔记。界面支持简中、繁中、英文、德文，卡片等生成内容的语言可单独设置。

<a id="pair"></a>

**手机和平板配对。** 已有 Android 或鸿蒙配套客户端的用户，可在同一 Wi-Fi 下扫描桌面端「手机配对」二维码。按授予的权限下载论文离线读、同步摘录和阅读进度、整理标记，或把模型任务交给电脑。桌面安装包见本页顶部的下载入口。

**按使用场景授予权限。** 只想在平板上看新文献时，可以单独开放列表。需要在手机上收录、重新框选图片或委托电脑生成译文时，再选择相应权限。阅读与生成任务可分别配置。

![桌面上分别控制手机浏览、整理与生成任务的共享选项](docs/assets/screenshots/tour/pairing-zh.jpg)

## 数据、模型与扩展

- **本机资料。** PDF、卡片、译文和笔记保存在知识库文件夹，Markdown 可以直接用 Obsidian 等编辑器打开；索引和应用状态存入 SQLite。支持数据库备份，也可把知识库同步到自己选择的磁盘或云盘文件夹。
- **模型与费用。** 可连接支持的 ChatGPT、Claude、Antigravity 订阅，或使用 DeepSeek、OpenAI、Anthropic 等 API 和兼容端点。使用远程模型或翻译服务时，相关文本或图片会发给所选服务商；工作台处理的文件会交给所选引擎。费用取决于服务商和模型，可在应用内查看用量、设置预算。
- **接入自己的工具。** 命令行 `papermap query` 和本机只读 MCP 接口能查询论文、原文段落和证据；插件接口可扩展应用。命令、授权和配置见[使用指南](docs/USAGE.md)。

<details>
<summary><b>从源码运行与开发</b></summary>

需要 Python 3.10 或更高版本。在激活的虚拟环境中运行：

```bash
git clone https://github.com/RongpengGong/TaionisPapers.git
cd TaionisPapers
python -m pip install -e ".[dev,desktop]"
papermap
```

[0.9.0 来源与补查](docs/releases/v0.9.0.md) 可以在「新文献」检测各来源的连接。PubMed 临时中断时，可选择让 Europe PMC 自动补查失败订阅的检索词。默认关闭，两个来源分别记录进度。支持从 0.8.0 原库升级。

[0.8.0 多篇阅读](docs/releases/v0.8.0.md) 可以把两篇 PDF 并排打开，在所选的 2 至 32 篇论文中查找原文、比较方法与样本量。问 AI 时可逐条回到引用页核对。正常退出后恢复阅读布局。沿用 0.7.0 文献库、主题和单篇阅读界面。

[0.7.0 检索升级](docs/releases/v0.7.0.md) 支持按页返回 PDF 全部匹配，按 Enter 和 Shift+Enter 前后定位。全库输入 `CD8+细胞` 可同时查找两个词，双引号保留完整短语。论文可按相关性或命中次数排序，支持翻页和展开同一篇中的其他命中。可从 0.6.0 原库升级。

[0.6.0 阅读器](docs/releases/v0.6.0.md) 加快同一篇 PDF 内换词查找和长文缩放，按页更新批注。Rust 负责字符坐标、命中摘要和页面图片缓存管理。可直接从 0.5.0 升级，保留主题、快捷键和原有文献库。

[0.5.0 桌面版](docs/releases/v0.5.0.md) 由 Rust 和 Tauri 管理窗口与菜单。论文列表按可视范围加载，支持直接跳到指定序号。每个窗口可切换八篇论文，最近使用的两份 PDF 可保持加载。桌面包自带本地 Python 服务，继续支持原有的 PDF、AI、翻译和扩展。

运行测试用 `python -m pytest -q`，单独启动网页界面用 `papermap serve --port 8799`。[0.4.0](docs/releases/v0.4.0.md) 的 Rust 核心负责数据库连接和事务、后台任务调度、全文查询规划和相关性排序。它和旧版共用 SQLite 文献库。首次打开会给正文目录添加一个按类型查询的索引。

桌面安装包已包含编译好的模块。从源码构建时，安装包含 Cargo 的 Rust 工具链并运行 `python packaging/build_native.py --test`。原生排序还需要 C 编译器、SQLite 扩展头文件和支持加载扩展的 Python 3.12 或以上版本。用 `python -m papermap --check-native` 检查实际启用的引擎。原生排序不可用时自动使用 SQLite。

打包时安装 `.[build]`，在目标平台运行 `python packaging/build.py`。没有 Rust 工具链时可加 `--python-only`。[开发与使用说明](docs/USAGE.md) · [性能复测](benchmarks/README.md)

</details>

## 赞助

Taionis Papers 是利用业余时间开发的个人项目，免费开源。如果它帮你省下了时间，欢迎请作者喝杯咖啡，支持后续开发 ☕

<table align="center">
  <tr>
    <td align="center"><img src="docs/assets/sponsor/wechat.png" alt="微信支付" width="200"><br><sub>微信支付</sub></td>
    <td align="center"><img src="docs/assets/sponsor/alipay.jpg" alt="支付宝" width="200"><br><sub>支付宝</sub></td>
    <td align="center"><img src="docs/assets/sponsor/paypal.jpg" alt="PayPal" width="200"><br><sub>PayPal</sub></td>
  </tr>
</table>

---

## 致谢

* 元数据来自 [Crossref](https://www.crossref.org/) 与 [OpenAlex](https://openalex.org/)；新文献来自 OpenAlex、[PubMed](https://pubmed.ncbi.nlm.nih.gov/) 与 [bioRxiv / medRxiv](https://www.biorxiv.org/)；开放获取全文来自 [PMC Open Access](https://pmc.ncbi.nlm.nih.gov/tools/openftlist/)。
* PDF 解析使用 [PyMuPDF](https://pymupdf.readthedocs.io/)，笔记编辑器基于 [Tiptap](https://tiptap.dev/)，桌面窗口使用 [Tauri](https://tauri.app/)，兼容版使用 [pywebview](https://pywebview.flowrl.com/)。
* 感谢 [Claude](https://claude.ai)（Anthropic）在开发中的协助。

## 开源许可证

见 [LICENSE](LICENSE)。第三方组件及其许可证见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。
