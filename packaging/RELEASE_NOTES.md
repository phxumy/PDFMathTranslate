## v1.9.11-codex.8 — 科研 PDF 排版架构更新与原文保护

新版重构了 Fast 的页面分析、翻译和排版流程。翻译前先确定公式、图形和正文的边界，写入 PDF 前再核对译文内容和页面空间。遇到无法可靠重排的段落时，尽可能保留原文，并在结果和翻译日志中提示复核。

### 公式、数字与字体

- 把公式中的字形、分数线、根号、均值线、上下标和部分位图或矢量符号组合为一个对象。换行时使用同一组位置和尺寸，减少分层绘制导致的错位、缺线与重复绘制。
- 改进对积分限、矩阵元、量子态括号、叠印符号、长小数和带指数单位的处理。翻译和缓存读取后核对可识别的公式、引用、标识符、日期、数值与单位。
- 字体测量与写入共用字形解析结果。处理旧式字体编码、同名字体和缺少字形表的嵌入字体，减少空白字符、错误替代和子集化造成的缺字。

### 页面、图表与书目

- 根据相邻段落、图形和已有行的位置规划换行与缩放。改善双栏续句、图注、表格多层表头、稀疏数值列、代码示例及参考文献题名的处理。
- 改善扫描页文字遮盖和双语 PDF 的链接、透明度与页面配对。无法安全遮盖的扫描内容可能保留原样。

### 如何复核

- 队列显示“已完成（需复核）”时，请打开“翻译日志与本地文件管理”，按页码、段落和原因对照双语版。部分 Precise 回调只能定位到请求序号。遇到服务、登录或额度错误，任务仍会报错。
- 复杂扫描、图内文字和特殊字体仍需要人工检查。建议放大查看上下标、数值、符号和表格对应关系。新增的离线工具支持固定开发、回归与盲测样本，分别记录自动检查与人工验收结果。
- [排版架构与回退说明](https://github.com/phxumy/PDFMathTranslate/blob/v1.9.11-codex.8/docs/PDF_ARCHITECTURE_zh-CN.md) · [离线验收指南](https://github.com/phxumy/PDFMathTranslate/blob/v1.9.11-codex.8/docs/PDF_REGRESSION_zh-CN.md)

### 安装与升级

Windows 10/11 x64 用户可下载 `PDFMathTranslate-Codex-Setup-win64.exe`，使用同页的 `SHA256SUMS.txt` 核对文件。也可在“关于与更新”中检查更新。沿用内置 Codex CLI 0.180.0 和现有设置。升级不会改写已有 PDF，需要使用新排版时请重新生成。安装包不包含用户论文、登录凭据或翻译缓存。

## v1.9.11-codex.7.9 — 期刊论文翻译修复与 Codex CLI 0.180.0

### 内置 CLI 和模型选择

- Windows x64 安装包将内置 Codex CLI 从 0.177.4 升级到 [官方稳定版 0.180.0](https://github.com/openai/codex/releases/tag/rust-v0.180.0)。打包流程按官方 SHA-256 校验完整发行包，包括命令行程序、执行服务和运行资源。
- 中英文 README 更新了 GPT-6.3 Astra、GPT-6.2 Sol、GPT-6.1 Terra、GPT-6 Luna 等模型的精确 ID，区分模型、推理强度和 Fast 模式。模型目录可以刷新，实际权限由登录账户和工作区决定。

### 公式与科学符号

- 修复分数线、根号横线、上划线、重音、积分上下限和量子态竖线在换行后错位或消失的问题。公式中的人名上标保留原样，斜体正文可以正常翻译。
- 修复部分期刊将变量、运算符和下标分批绘制时出现的乱序与缺字。保留 `Tr`、`ln`、`exp`、数字系数和逗号下标，避免出现只剩变量的公式。
- 核对旧式字体的字形、编码和映射后再修复希腊字母、运算符及括号的文本提取。修复部分行内公式图片和单色图形被移位、遮挡或重复绘制的问题。

### 正文、图表与文献

- 处理跨栏断词、跨页续句、脚注、双栏参考文献和致谢开头。修复作者姓名、单位序号、机构名与国家缩写被拆开或相互覆盖的问题。
- 改进代码块、表格数值、图注、分图标签和引用范围的识别。区分“比较两组图”和“从图几到图几”，减少重复括号和错误断句。
- 改进论文题名与期刊、卷页、会议编号、学位论文和网址的边界判断，保留必要的专名、数学记号和化学式，减少漏译或误改书目信息。
- 修复部分超链接在重新排版或生成双语 PDF 后的位置与目标偏差。加强扫描页与特殊字形的处理。

### 校验与升级

- 增加对公式次序、术语、数值与单位关系的校验。离线验收脚本扩展了对重叠、缺失算符、异常字符、双语页配对和链接的检查。图形内不可提取的标签仍可能保留原文。
- 升级后保留原有设置。`CODEX_BIN` 留空或设为 `codex` 可使用内置 CLI，显式指定的外部路径仍然优先。要应用新版排版修复，请重新生成需要更新的 PDF。
- 提供 Windows x64 安装包和 `SHA256SUMS.txt`。安装包不含测试论文、用户账户、密钥或翻译缓存。

## v1.9.11-codex.7.8 — 更新内置 Codex CLI

- Windows x64 安装包将内置 Codex CLI 从 0.171.0 升级至 [OpenAI 官方稳定版 0.177.4](https://github.com/openai/codex/releases/tag/rust-v0.177.4)。打包时按官方 SHA-256 校验完整的 Windows 发行包。
- 保持 `CODEX_BIN` 为默认值 `codex` 即可使用新版。已指定外部 CLI 路径的用户仍会使用该路径。升级保留软件独立登录、设置、翻译历史和缓存。
- 从上个公开版 `.7.6` 升级还会获得 `.7.7` 的修复，包括扫描页延迟排版崩溃、公式和参考文献识别、Precise 链接恢复等。使用 Codex 默认提示词译为中文时，Precise 会用 Fast 复核检测到明显叠印等问题的页面，可能产生额外翻译请求。

下载并运行 `PDFMathTranslate-Codex-Setup-win64.exe`，或在桌面版“关于与更新”中检查更新。可用同页的 `SHA256SUMS.txt` 核对安装包。

## v1.9.11-codex.7.7 — 科研文献翻译和整篇回归检查

- 修复按页延迟排版读取已释放的扫描图像导致进程异常退出的问题。只为识别到的扫描页保存必要的像素，页面完成后释放。
- 根据原始文字块识别署名和机构、跨栏代码、表格作者列、科学数据及图注中的版权信息。保留普通正文、图注、单位和参考文献题名的翻译与完整性校验。
- 修复出版社正文字体被误判成数学字体、标题首字母被截断、分数字形缺失、解释性括号被公式吞入和旧式化学符号映射错误。复验命中的缓存，检查溶质和溶剂关系等明显错误。
- 改进文献编号、跨页题名、斜体书名、卷页年份、专名和软件版本的边界判断。增加本地文献检查脚本与自动测试。
- 识别无点线双栏目录、多行斜体摘要与图注、紧邻公式的跨页短句、带 ORCID 的署名和较浅的下标。按重复列位置分开化合物名称、基团标签和小数。增加漏译、错位和无效字符检查。
- 识别多行邮政地址及收稿日期，避免用上标字号排版单位。为零宽连字留出画面空间，保护绘制顺序错乱的行内等式。跨栏翻译重复交换公式时，锁定每栏的公式次序并重译中间的文字，再校验整句。
- 多队列并行时，若 Codex CLI 版本或帮助命令的本地启动检查超时，会自动延长等待时间重试一次。此检查不会发送论文或重复提交翻译请求。
- Precise 按原页证据处理跨栏语句和断开的词，合并同时到达的相同纯文本请求，恢复能定位到译文位置的网址和页内跳转。小表格和标题只在能完整匹配字形且右侧有空位时调整。
- Precise 使用 Codex 默认提示词生成中文时，会标明出现明显叠印、图表编号压住说明文字、署名编号粘连或参考文献挤在同一行的页码，并用同一翻译服务的 Fast 排版复核这些页。该步骤可能新增翻译请求。其余页和左右对照格式保持不变。

内置 Codex CLI 仍为 0.171.0。桌面版沿用原有账号、设置、翻译历史与缓存。

## v1.9.11-codex.7.6 — 扫描件 OCR、混排空格及 Fast / Precise 引擎

- 桌面和命令行默认使用 Fast 标准引擎。选中的纯图片页会先执行本地 OCR，再按版面区域翻译正文。已有文本层的页面沿用原流程，双语原文页保留原始扫描图。Windows 安装包内置英语、简体和繁体中文识别数据，其他语言首次使用时下载，也可设置 `TESSDATA_PREFIX`。
- Fast 在译文排版前为相邻的中日韩字母与拉丁字母补空格，例如“采用 HFSS 分析”。已有空格、组合重音和公式占位符继续保留。
- 命令行新增 `--ultrafast`。该模式按原生 PDF 文字坐标处理文档，跨页并行翻译段落，默认 16 个工作线程。适合有文本层的简单文档，跳过 ONNX、OCR 和字体子集化。
- 桌面新增 Fast / Precise 排版选择，命令行可使用 `--mode precise`。Windows 安装包随附独立的 PDFMathTranslate-next 2.10.2 和 BabelDOC 0.7.1。Precise 复用所选翻译服务，凭据和 Codex 登录由主程序管理。旧版 `Use BabelDOC` 入口继续使用 0.2.33。
- 服务列表将“ChatGPT 聊天”标记为已废弃、暂停开发，保留原服务 ID 和已有任务的使用方式。Codex 和 OpenAI 服务独立可用，内置 Codex CLI 为 0.171.0。

[原版 1.x 功能来源](https://github.com/PDFMathTranslate/PDFMathTranslate/tree/8f826d66598e1da21ca4b6cd40a8b4d368f4f055) · [Precise 引擎源码](https://github.com/PDFMathTranslate-next/PDFMathTranslate-next/tree/v2.10.2) · [BabelDOC 0.7.1](https://github.com/funstory-ai/BabelDOC/tree/v0.7.1)

## v1.9.11-codex.7.5 — OpenAI 模型兼容、本地密钥管理与 Codex CLI 更新

- OpenAI 会从当前 Base URL 的 `/models` 读取模型，也可手动输入 ID。“测试连接”使用当前密钥和选中的模型发送简短的 Chat Completions 请求，最多请求 16 个输出 token。
- GPT‑6.2 等新模型使用服务端默认采样参数。经典 GPT 聊天模型保留零温度。无效参数、认证和额度错误会结束任务并显示原因，暂时性网络或服务错误最多尝试三次。
- Windows 桌面版的 OpenAI 密钥以密码框显示，可自动保存在本机、命名和切换。旧版活动配置中的明文密钥首次读取时迁移到当前 Windows 用户的 DPAPI 加密存储，保存的密钥绑定各自的 API 地址。
- 内置官方稳定版 Codex CLI 0.171.0，Windows 完整附件按官方 SHA-256 校验。[官方发行](https://github.com/openai/codex/releases/tag/rust-v0.171.0)
- 标准引擎移植 Form 嵌套最多 64 层和内容流过滤器最多 16 层的解析保护，并移除版面分析的一次整页像素复制。Codex 后端与参考文献逐条分行仍使用现有流水线。
- 本版继续使用锁定的 BabelDOC 0.2.33。实验性 BabelDOC 后端仍使用旧解析器。两个局部保护仅作用于本分支标准引擎；完整 Rust 流水线及上游两份安全公告的正式修复位于 BabelDOC 0.7 系列。需要该引擎时可独立使用上游 Windows 版本。[PDFMathTranslate-next 2.10.2](https://github.com/PDFMathTranslate-next/PDFMathTranslate-next/releases/tag/v2.10.2) · [BabelDOC 0.7.0](https://github.com/funstory-ai/BabelDOC/releases/tag/v0.7.0) · [BabelDOC 0.7.1](https://github.com/funstory-ai/BabelDOC/releases/tag/v0.7.1)

## v1.9.11-codex.7.4 — 科学公式、参考文献与译文完整性修复

- 修复部分数学字体将根号、横线和被开方数分别绘制时，行内公式被拆开并出现重叠的问题。根据原始字形位置恢复完整公式，保留数字及数学符号。
- 无题名的参考文献保留完整期刊名称，避免将 `New J. Phys.` 等期刊缩写的前半段误作论文题名翻译；旧缓存中的相应替换也会重新校验。
- 补充材料说明里的 `Ref. [n]` 与 `Refs. [n]` 保留在完整说明句内，不再抢占后续参考文献的条目编号，避免说明断句与编号挤在一起。
- 增加对“净效应为零”等关键科学结论的漏译检查，拒绝遗漏结论的译文，并继续使用现有重试与缓存复验流程。
- 保留由化学式、温度和时长组成的完整反应条件标签，避免将元素符号误判为未翻译的英文而中断翻译；一般实验说明仍需翻译。
- 区分整个多步反应序列与其中单一步骤的作用，检查将最终引入的官能团错误归因于首步中间体的译文。
- 将斜体 `tert-`、`sec-` 与紧随的烷基名称一起翻译，避免化学名称被拆成公式与正文后产生残留；数学函数和独立标号继续保留。
- 识别包含 `m/z`、离子式和实测值的纯质谱数据，以及纯 NMR 峰表中的宽峰/多重峰标记、积分与耦合常数，避免将这些数据误判为未译英文而反复重试；带解释性文字的分析段落仍按正文翻译。
- 根据原始公式上下文检查拆分后的简单化学式，拦截重复补写元素片段、删除或改写相邻元素的译文，避免形成错误试剂名；已有缓存也逐项重新校验。
- 将 `aq.`、`sat.`、`conc.` 等实验缩写与后面的试剂保持在同一语句中，避免缩写句点造成错误断句，并检查“用水或其他实验溶液洗涤”等步骤中的动作漏译。
- 恢复被误判为页眉的页首正文、拆散的补充方案标题和混合字体化学名称；实验方法标题及带目录号的厂家缩写不再被跳过或错误断句。
- 保留传统数学字体中的原始符号，以及由大量内联单行图像组成的公式；不向翻译模型提供不可信的数学字体字符映射。
- 增加对成组试剂用量、溶剂名称、细胞计数、IUPAC 位次及半衰期例外关系的保真检查，区分化合物编号与文献编号，并保留表格中的单字脚注和标准测定缩写。
- 识别括号包裹的参考文献编号及连续编号中的软件目录引用，兼容专利和期刊元数据，避免把作者与期刊缩写当作普通正文反复翻译。
- 按原始位置保留多行公式、分数线和运算符，变量释义按行排版；行内公式图像与两侧正文使用各自的位置，避免中文覆盖公式。
- 使用可信的卷期页码信息判定完整参考文献题名，兼容受保护的页码减号、期刊限定语、多句题名和跨栏题名；软件目录及药物专名仍保留原名。

内置 Codex CLI 保持 `0.166.0`。升级沿用软件独立账号、设置、翻译历史和已有译文。

This release repairs split inline radicals, preserves abbreviated journal metadata and citations within supplemental notes, and rejects translations that omit explicit zero-effect conclusions. It also preserves complete reaction-condition labels, checks the scope of multistep synthesis descriptions, and keeps italic alkyl prefixes with their chemical names.

Pure mass-spectrometry readouts and numerical NMR peak lists, including broad-peak multiplicities, integration counts and coupling constants, no longer trigger untranslated-English retries. Formula context detects duplicated or altered pieces of simple chemical formulas, including in cached translations. Laboratory abbreviations such as `aq.`, `sat.`, and `conc.` stay with their reagents, and omitted washing actions are rejected.

Display equations keep their original operators and fraction rules, variable definitions retain separate rows, and inline formula images reserve space beside translated prose. Trusted volume/page metadata identifies complete bibliography titles without translating author names, journal names, software catalogues, or drug proper names.

## v1.9.11-codex.7.3 — Codex CLI 0.166.0 与取消更新下载

- 内置官方稳定版 Codex CLI 从 `0.163.0` 升级到 `0.166.0`，保留官方 Windows 完整包中的执行服务和运行资源，并锁定官方附件 SHA-256。
- 更新下载期间新增“取消下载”按钮。取消会停止下载、清理本次未完成的安装文件并恢复重试入口，不启动安装程序。校验完成并进入安装阶段后不再提供下载取消。
- 继续使用 `.7.2` 的软件独立账号目录。内置 CLI 登录、账号额度查询、模型列表和翻译保持隔离；指定用户自己的 CLI 时继续沿用其登录配置。
- 从 `.7.2` 升级会保留软件独立账号、设置和译文；从更早版本首次使用内置 CLI 时需在本软件中登录。

This release bundles the verified official Codex CLI 0.166.0 Windows package and adds cancellation during update downloads. Cancellation prevents installer launch and allows a fresh retry. The existing independent account directory and user settings are retained.

## v1.9.11-codex.7.2 — 独立 Codex 登录与账号额度显示

内置 Codex CLI 改用软件专属的凭据目录，登录、切换、退出、账号查询、模型查询及翻译均与桌面端、个人 CLI 隔离。显式选择安装目录中的内置 `codex.exe` 仍使用独立登录；指定用户自己的外部 CLI 时，沿用该 CLI 的登录和配置，界面会标明其作用范围。

- 内置 CLI 的凭据保存在 `%USERPROFILE%\.config\PDFMathTranslate\codex`，不复制原有凭据，也不修改全局 `CODEX_HOME`；兼容入口 `Login-Codex.cmd` 使用相同隔离规则。
- 升级后使用内置 CLI 需在软件中首次登录。已有设置、翻译历史和译文保留，后续升级继续使用软件专属账号。
- “Codex 账号与剩余额度”显示官方接口返回的邮箱、套餐、各额度窗口剩余百分比、重置时间及查询时间。登录成功自动刷新，也可手动刷新。
- 加入“登录 / 切换账号”和“退出当前账号”。更改 CLI 或 profile 会取消尚未完成的登录，避免将旧登录状态显示为新选择的账号。
- 额度查询失败或不支持时明确显示暂不可用，不把缺失数据当作零或满额。API Key 方式的余额不由此接口提供；同一账号在不同客户端仍共享其服务额度。

本版包含 `.7` 的队列追加、模型选择和科研 PDF 修复。可从“关于与更新”升级，或下载安装 EXE 覆盖安装。

The bundled CLI now keeps its authentication separate from personal Codex clients across every operation. External CLIs retain their own authentication. The account panel shows identity, plan and available quota snapshots through official RPCs without reading or exposing credential files. Existing bundled-CLI users need to sign in once after upgrading.

## v1.9.11-codex.7 — 队列拖拽追加、模型选择与科研 PDF 修复

PDF 队列已有文件时，继续拖入上传区域会追加到列表末尾，并保留已有文件与顺序。拖入文件不再触发浏览器打开该文件；翻译进行中仍禁止修改输入队列。

- Codex 模型与推理强度改为可手动输入的下拉框，启动及切换到 Codex 时读取所选 CLI 的模型目录，也可点击刷新。选择模型会联动其支持的 effort；读取失败保留当前值。目录可能来自 CLI 缓存，实际调用权限仍以翻译请求结果为准。
- 更新 GPT-6.1 Terra 的精确 ID `gpt-6.1-terra`。下拉档位取模型目录与当前翻译后端支持范围的交集，当前最高为 `max`；未知的新型号仍可手动填写。
- 修复带空格的分图号（如 `Fig. 4 a`）被误判而导致全文翻译中断。恢复被检测框截断的正文、参考文献上标编号、短姓氏及斜体书籍/学位论文题名。
- 修复正文和图注的跨栏/跨页衔接、被公式吞入的量名及解释性括号、表格数值与说明混排、补充材料标题和机构行。补充测量次数、电场、图中情形标签等明显误译的校验，继续保留完整性检查。
- 双语 PDF 合并保留原页面透明度及混合色空间，消除同一译文页在单语和双语版之间的显示差异。

内置 Codex CLI 保持 `0.163.0`。原文、实验数值、公式绘制、个人账号及缓存继续保留；私人文献、译文和审查记录不进入安装包。

This release restores drag-and-drop appending to populated PDF queues, adds editable model/effort pickers backed by the selected official CLI, and repairs scientific PDF segmentation, bibliography recovery and bilingual-page compositing.

## v1.9.11-codex.6.2 — 修复全文翻译中断与科学文献排版

修复部分药物化学论文翻译到表格页时出现“译文完整性校验失败”的问题：版面识别框截断了表题首尾单词，留下极短的独立残片，导致重试仍无法得到有效译文。

- 根据 PDF 原始文字行恢复有编号的图题、表题与合成路线标题边界，完整翻译标题并保留脚注；不再把 `Table` 或末尾单词切开单独翻译。
- 对有原文脚注证据的标题，将末尾上标保持在完整译文之后；保留化学结构、公式和原始数据的绘制方式。
- 恢复特定 STIX 字体被错误映射为替换字符的横线，避免正文及缩写释义中出现乱码。
- 修复 `k_inact`、`ADP-Glo IC50` 等带单位、公式占位符的动力学和检测标签被误判为英文漏译；标签中的数值、单位保持不变，普通正文继续执行完整性检查。
- 数字公式按完整数字匹配，避免把下标 `2` 与化合物编号 `26`、`29` 混在一起计数而拒绝正确译文；真正重复展开公式仍会被拦截。
- 区分括号内直接给出的拟合方程与方程编号引用。段落缩小时保留独立行首公式占用的宽度，避免核磁数据与后续单位重叠。
- 保持 `n.d.—not determined` 等缩写与释义一起翻译，校正无配体蛋白、直接生物测试等语境明确的术语。旧缓存中的相应误译会重新校验。
- 正文括号中的完整文献引用保持同一翻译上下文，避免作者姓名或出版社被切成单独的“未译英文”片段而反复重试。
- 修复参考文献编号后作者重音字形导致的编号序列中断，以及带小写前缀姓氏的题名边界识别；继续只翻译文献题名。
- 区分期刊卷号与参考文献编号，恢复跨页增刊条目及被公式标记吞入的副标题冠词。`dMMR/MSI-H` 等原文缩写可正确保留；已明确的题名重试后仍未译出时直接停止，不再静默保留英文。
- 支持通栏表格脚注下方的双栏正文衔接，避免跨栏名词短语被割裂。修复正文中的小写 `nature` 被误识别为期刊名的问题。
- 恢复出版社完整联系信息提示行，使其与前面的作者名单分开翻译，避免首字母残留或正文提示被并入姓名。
- 作者信息按每位作者独立排版并翻译单位地址，保留姓名、邮箱与 ORCID；补充信息链接保留原始字号与链接文字。修复跨页“Supporting Information”短语的断裂。
- 作者信息重排后，原位置的 ORCID 装饰图标不再覆盖其他文字。
- 保留色谱柱商品名，校正完整蛋白质谱术语，并检查实验步骤中底物加样方向。

可通过“关于与更新”或下载 EXE 覆盖安装。账号、设置、历史和已有译文沿用；私人论文、译文与缓存不进入发行包。

This release repairs caption and bibliography segmentation, scientific formula/label validation, font decoding, author-address layout, preserved-prefix collisions, terminology and reading-order issues. Translation completeness checks remain enabled.

## v1.9.11-codex.6.1 — 修复打开翻译日志时的兼容性报错

修复 `.6` 点击“翻译日志与本地文件管理”后出现 ``Parameter `interrupted` is not a valid keyword argument`` 的问题。

- 新版 Edge / WebView2 的自动滚动操作会返回包含 `interrupted` 的滚动结果。旧回调将它误传给后台接口，导致历史面板加载后弹出错误。
- 自动滚动改为纯前端事件，明确返回空参数列表，兼容旧版和新版浏览器返回值。这里的 `interrupted` 是滚动状态，不代表翻译任务中断。
- 可从 `.6` 通过“关于与更新”升级，也可下载 EXE 覆盖安装；保留账号、设置、历史记录、翻译缓存和已有译文。翻译引擎及内置 Codex CLI 版本保持不变。

This hotfix prevents the history panel's scroll result from being submitted as backend parameters in newer Edge / WebView2 versions. Opening translation history and local file management now scrolls to the panel without the spurious `interrupted` error.

## v1.9.11-codex.6 — 翻译历史、本地文件管理与持续预览

翻译完成后保留每篇耗时及本次队列用时。翻译过程中继续使用原有翻页按钮浏览全部原文，已译好的页实时替换对应页面，未完成的页继续显示原文。

- 新增“翻译日志与本地文件管理”：保存输入、开始、进度、完成、停止和报错事件，记录出错时页码及缓存命中、写入与异常情况。记录跨重启保留，并可导出 JSON。
- 成功记录展示从 PDF 元数据、文件名及正文识别的题名、作者、期刊和年份；无法识别的字段明确标注，不猜测出版信息。可下载原文、译文和双语 PDF；文件不存在时显示“已删除”。
- 可删除所选任务的本地文件、清空标准翻译缓存。清理前提醒保存译文并要求勾选确认，翻译或更新进行时禁止清理。历史记录保留，旧版本记录不强制迁移。BabelDOC 自有缓存不纳入标准缓存管理。
- 修复真实完整论文中发现的图表黑块、嵌入字体连字、公式下标及分数线、图注/小节/封面漏译、化合物名半译、跨栏题名及网址断裂等问题。翻译完整性校验失败会中止任务，PDF Form 内的失败也不会再被当作成功。
- 修复浏览器连接组件在 Windows 关闭时可能提前重置连接的问题。内置 Codex CLI 保持 0.163.0；模型和推理强度继续由用户选择。

发行前检查覆盖六个完整翻译任务、66 页原文及对应双语页，另包含自动回归和界面操作验证。原文、用户已有译文和账号配置保持不变，私人论文与缓存不进入发行包。

This release adds persistent local translation history, elapsed times, downloads and guarded storage cleanup. The original PDF navigation stays available during progressive page replacement. It also repairs PDF graphics, text/chemical-name recovery, mathematical layout and bibliography continuations, and stops incomplete translations instead of silently preserving failed source paragraphs.

## v1.9.11-codex.5.4 — 更新 Codex CLI 与多 PDF 顺序队列

内置 Codex CLI 从 `0.145.0` 更新至官方稳定版 `0.163.0`，解决旧 CLI 调用 `gpt-6-luna` 时返回 HTTP 400 的兼容问题。保持 `CODEX_BIN=codex` 即使用新版本，模型 ID 和推理强度仍由用户明确选择。

- 支持一次选择多个 PDF，按文件列表顺序逐个翻译。语言、页码范围、服务、模型和推理强度应用于整条队列；每份 PDF 内部仍遵守所选服务的并行设置。
- 显示当前文件、页码进度和队列状态，保留所有已完成文件的译文及双语下载。失败时暂停后续文件；“停止队列”停止当前任务并阻止下一份开始。
- 同一窗口中重试相同队列和设置会跳过已完成且文件仍存在的结果；修改文件或设置、删除输出、或选择 Ignore cache 会重新处理。跨重启可重新选择文件并复用翻译缓存。
- 对结构化的模型、参数或权限拒绝直接显示 HTTP 状态和原始原因，停止无效重试，避免只显示 `RetryError`。临时网络故障仍保留重试。
- 更新中英文模型 ID 说明，补充 GPT-6 Luna / Sol / GPT-6.1 Sol、有效推理强度、已退役型号及 CLI 版本区别。

CLI 官方压缩包固定 SHA-256：`901028b285614a9974f431f9d9f6534b3e5ed8d62eba4ba64f4762c00f040522`。验证覆盖 `gpt-6-luna + max`、真实 PDF 第一页队列、完成后重复运行不新增请求、停止/失败/恢复，以及安装与覆盖升级。

本次真实 PDF 验证范围为所选文件的第一页；不声称所有页已经验证。升级保留账户、配置、缓存和已有译文。原来显式填写其他 CLI 路径的用户仍使用该路径；改为 `codex` 才会选择包内版本。

This release bundles official stable Codex CLI 0.163.0 and adds an ordered multi-PDF queue with per-file progress, retained downloads and resume in the current session. Permanent structured model/access rejections now stop with their original reason.

## v1.9.11-codex.5.3 — 修复第六批中断、续传与正文漏译

修复 ChatGPT 连续翻译几批后反复提示“同一 PDF 的上一批尚未确认完成”的问题，以及 Nature 论文正文被误保留为英文的问题。

- ChatGPT 网页会卸载较早的消息节点。本版按完整的已验证消息 ID 历史核验当前连续后缀，不再要求网页节点数量一直增长；仍校验原聊天地址、完整请求、最后消息及回答归属，拒绝未知、插入、重复或乱序消息。
- 重试时若缓存改变了批次顺序，先取回原任务中未完成批次的回答，再处理新批次。失败恢复仍会停止发送，不重发未确认请求。
- PDF Form 对象中的翻译中断会直接停止当前页，保留最初错误，不再误启动后续批次。
- 修正 `HardingText` 等普通字体中的 `Text` 被误匹配为 `TeX` 数学字体，避免摘要和正文整体漏译。真正的公式字体仍保留。
- 编号机构地址不再误判为作者名单；紧凑脚注机构在原区域内自然换行，避免额外强制分行导致字体过小。

已使用用户报告问题的 Nature Physics 论文第一页实测：取回原第六批、在同一聊天中继续超过五轮、完成摘要与正文翻译并生成预览及 PDF；再次运行不新增翻译请求。另验证发布安装包的安装、覆盖升级及页面生成。本次实测范围为第一页，不声称全九页已经验证。

从 `.5.2` 可通过应用内更新或下载 EXE 覆盖安装。保留用户设置、缓存和原聊天记录。

This release handles virtualized ChatGPT conversation history, recovers pending batches before replanned work, propagates PDF Form translation failures, and fixes ordinary Text fonts being mistaken for TeX math fonts. Validation uses the reported paper's first page and a repeat run with no new submissions.

## v1.9.11-codex.5.2 — 修复首批回答读取与旧任务恢复

修复 `.5.1` 中连接和模型读取正常，但翻译时报“等待回答时原聊天发生变化”或“原聊天暂不可用且没有可恢复地址”的问题。

- 首次发送时，ChatGPT 会经过 `local-chatgpt:` 临时聊天地址，再分配正式地址。本版在原消息 ID、完整原文和消息顺序仍一致时接受这段正常转换，保存实际观察到的临时标识，并将其传递给同一 PDF 的后续批次。
- 正式地址下的实时回答节点可能仍使用临时标识。本版用已绑定的临时标识核验这些回答，继续保留正式会话地址、用户消息和回答归属校验。
- 对因旧版模型选择失败而留下的任务，仅在没有模型绑定、提交记录或历史消息时允许重新打开空白任务页。已经发送过的批次仍恢复原聊天，不会自动重发。
- 兼容实际网页中 `High/高`、`Medium/中`、`Instant/即时` 的标签变化。以完整 PDF 和设置身份查找唯一旧任务，保留原请求及缓存；存在多个已使用的别名任务时停止自动接管。
- 已结束但正文为空的回答会明确提示先在原聊天重新生成，不再一直等待。程序不会自行重新生成或重复发送。

验证包括真实 ChatGPT 连续两批翻译、同一聊天复用，以及两次恢复均不增加发送次数；另包含离线回归、安装与覆盖升级检查。

从 `.5.1` 可使用应用内更新，也可手动下载本页 EXE 覆盖安装。`.5` 用户仍需手动下载。升级保留账号、设置、原请求、翻译缓存和译文工作区。

This hotfix binds ChatGPT's provisional client conversation ID to its permanent URL, restores first-response capture and later batches, and preserves pending requests across observed effort-label translations. Completed empty replies are reported explicitly; recovery never resends or regenerates automatically.

## v1.9.11-codex.5.1 — 修复 ChatGPT 后台翻译标签页的推理强度选择

修复 ChatGPT 已连接、模型可正常读取，但点击翻译后提示“网页推理强度的位置与文字标签尚未同步”的问题。

- 新建 PDF 翻译标签页位于后台时，Chrome 可能忽略发给滑块的 CDP 方向键，导致档位一直停在 High，翻译在发送前被同步校验中止。本版在后台标签页内对已确认的推理强度菜单分发方向键和 Escape，完成档位读取、选择与菜单关闭。
- 保留实际滑块位置、文字标签、模型和聊天归属的校验；后台菜单操作不会切换前台标签页或操作其他输入框。
- 增加回归测试，覆盖后台 CDP 按键无效、档位恢复、菜单关闭、禁用及引用控件拒绝，以及前台草稿保持。
- 发布构建、Windows 安装器版本字段与更新检查支持 `.5.1` 形式的补丁版本号，并按数字比较后续版本。

**codex.5 用户请从本页手动下载 `PDFMathTranslate-Codex-Setup-win64.exe` 并覆盖安装。旧版更新器不识别 `.5.1` 版本号，不能依靠 codex.5 的“检查更新”完成这次升级。**

关闭正在运行的翻译软件，运行 EXE 安装到原位置，即可保留设置、账号、翻译缓存和译文工作区。启动新版后，在 ChatGPT 服务中连接已登录的 Chrome，刷新模型和推理强度，再对原 PDF 点击翻译。同页 `SHA256SUMS.txt` 提供安装包完整性校验。

This hotfix fixes reasoning-effort selection in background ChatGPT PDF tabs, where Chrome could drop CDP keyboard input despite a working browser connection. It also adds hotfix version support to release builds and the updater. Users of codex.5 must manually download and install this EXE; the older updater cannot parse the `.5.1` tag. Existing settings and documents are preserved.

## v1.9.11-codex.5 — 账号登录、并行翻译、实时预览与 EXE 更新

本版开始提供 Windows x64 EXE 安装程序：下载 `PDFMathTranslate-Codex-Setup-win64.exe` 并安装，无需手动解压运行。

- 在软件内查看 Codex 登录状态、发起官方账号登录，沿用现有登录凭据。
- 默认与空白推理强度改为 `low`，自动模型配置兼容旧版保存的 `none`，避免当前模型拒绝旧默认值。
- 增加可选 Codex Fast 档位和并行加速选择，并依据真实完成的翻译工作滚动估算剩余时间。Fast 取决于账号与模型支持，可能消耗更多额度；2 倍并行不承诺任何文档都能严格快 2 倍，实际仍受模型、网络及账号限速影响。
- 标准翻译时逐步预览已完成页面；完整任务完成后提供最终译文文件。BabelDOC 实验流程仍在结束后显示完整 PDF。
- 在软件内检查本仓库的新版本，点击后下载安装包，核验 SHA-256 与大小，再关闭窗口完成升级并重启。翻译过程中禁止安装更新。
- 安装器提供开始菜单、可选桌面快捷方式与卸载入口，覆盖升级保留用户设置、账号和译文工作区。
- 包含前期 PDF 排版、文字保留与 ChatGPT 浏览器桥接修复，以及桥接所需的 Node.js 和锁定依赖。

### 安装与升级

1. 下载并运行 `PDFMathTranslate-Codex-Setup-win64.exe`。
2. 打开软件，在 Codex 账号区域登录或查看已有登录状态。
3. 上传 PDF 并开始翻译。

旧 ZIP 用户可直接安装此版本。安装器不会删除旧解压目录中的文件；已有配置和账号继续沿用。新桌面版的译文工作区位于 `%USERPROFILE%\.config\PDFMathTranslate\workspace`，升级和卸载均不会清除该目录。

安装包包含 Python、Codex CLI 0.145.0、Node.js 24.19.0、锁定依赖及离线版面/OCR/字体资源；不包含账号、API Key、个人 PDF 或登录凭据。使用云服务仍需联网并消耗对应账号额度。此安装包未做代码签名，Windows 可能显示未知发布者；同页 `SHA256SUMS.txt` 提供完整性校验。

The Windows x64 EXE installer bundles the desktop runtime, official Codex CLI, Node.js browser bridge, and offline layout/font assets. This release adds in-app Codex account controls, adjustable concurrency, rolling ETA, incremental page preview, and explicit SHA-256-verified application updates. Upgrades preserve user settings and documents. This is an unofficial community edition.

Source and repository: https://github.com/phxumy/PDFMathTranslate
