# 科研 PDF 版本回归

每次修改断句、字体、排版、翻译校验或缓存规则后，先运行仓库中的合成样本，再用同一批本地原稿复测。论文、译文、路径清单和缓存留在本机。仓库测试用简短构造样本覆盖问题结构，安装包只包含程序和运行资源。

各阶段的数据和安全回退见[页面计划与安全回退](PDF_ARCHITECTURE_zh-CN.md)。开发期间可以只做离线验证，盲测保留到版本验收。

## 1. 运行自动测试

在项目根目录使用装有项目依赖的 Python。下面的命令不会调用翻译模型。

~~~powershell
python -m pytest -q test
python -m black --check pdf2zh test script
~~~

覆盖范围包括扫描件换页时的像素所有权、署名与机构、公式标记、表格、代码、参考文献边界、缓存复验、叠印检测和双语链接。测试中既有应当通过的译文，也有故意缺字、改数值或漏掉编号的反例。

## 2. 离线检查已经生成的 PDF

~~~powershell
python script/verify_pdf_corpus.py local/manifest.json --report local/results.json
~~~

清单是 UTF-8 JSON 数组。每个条目对应一个原稿和一种排版模式，路径可以是绝对路径，也可以相对清单目录。以下是格式示例。

~~~json
[
  {
    "id": "example",
    "source": "original.pdf",
    "source_sha256": "填写原稿的64位SHA256",
    "mono": "translated-mono.pdf",
    "dual": "translated-dual.pdf",
    "mode": "fast",
    "language": "en",
    "target": "zh",
    "prose_pages": [1],
    "checks": [
      {"name": "标题", "pages": [1], "require": "实验结果", "forbid": "ExperimentalResults"},
      {"name": "编号连续", "pages": [3, 4], "reference_range": [1, 12]}
    ]
  }
]
~~~

页码从 1 开始。正文和题名匹配使用去空白、Unicode 规范化后的正则表达式。可用以下字段增加针对某篇论文的验收条件。

| 字段 | 检查方法 |
| --- | --- |
| source_sha256 | 确认原稿版本。可用 PowerShell 的 Get-FileHash 计算。 |
| prose_pages | 每个指定页至少有 10 个汉字，用于已确认包含中文正文的页面。 |
| verbatim_pages | 逐字符比对原文与译文，适合整页代码。 |
| link_pages | 保留原有外部地址和指向各页的内部链接。 |
| strict_render | 为 true 时，将对照页左右两侧或交替页分别还原到自身坐标原点再逐像素比较。渲染差异会判为失败。 |
| check_overlaps | 为 true 时检查中文与其他中文、拉丁字母、数字、连字之间的严重叠印。公式和装饰符号还要结合页面复核。 |
| badge_pages | 在各页原始 ORCID 图标周围逐字核对作者姓名坐标，容差为 0.25 点。 |
| anchors | 每项提供 name、page、box 和 pattern。以原文单词左上角为准，逐项核对化学基团、目录页码等固定内容。可指定 minimum、x_tolerance 和 y_tolerance。 |
| tables | 每项提供 page、box 和 tolerance。box 为左上起算的 PDF 点坐标，逐值比较小数及其行列位置。指定 all_decimals 为 true 时还核对整页小数及重复次数。 |
| checks | 可指定 pages、source、require、forbid 或 reference_range。省略 pages 时检查整篇。文献序号默认匹配方括号格式，行首无括号上标可增加 "numbering": "leading"。 |

单页的文字检查还可以指定 box 和 min_cjk_size。前者只匹配字形原点落在指定区域内的目标文字，后者检查区域内最小的中文字号。这可以发现单位行被错放、上标字号误用于机构全名，以及标题被并入期刊页眉等问题。

检查程序会回读单语与双语文件，比较页数、页面尺寸、文字和渲染结果。Fast 使用交替页，Precise 使用左右对照页。报告的 failures 表示必须处理的问题，进程返回非零值。review 为需要复核的线索。代码注释、图中英文、原文页眉和未列题名的期刊字段可能合法，逐条核对后再确认。坐标相同的左右拼版也可能因亚像素取整产生少量颜色差异。

## 3. 用新代码重新翻译

只有执行下面的命令才会在缓存未命中时向所选 Codex 账号提交文档片段。使用同一份清单，输出到全新目录，保留上一次的输入与结果供比较。可以重复传入 --case 选择多篇文章。

~~~powershell
python script/replay_pdf_corpus.py local/manifest.json --output local/rerun-01 --case example --codex-bin "D:\Program Files\PDFMathTranslate\codex-cli\x86_64-pc-windows-msvc\bin\codex.exe" --workers 5 --allow-model-requests
~~~

重跑脚本固定使用 gpt-6-luna、max、Fast 服务速度。mode 另行决定排版引擎。脚本会隔离本次设置，内置 CLI 仍用软件账号，外部 CLI 仍用该 CLI 的个人登录。不会复制登录凭据。默认在新目录创建回归缓存。指定 --cache 可复用另外一份专用回归缓存，请勿使用软件正在使用的数据库。

脚本逐篇核对原文摘要值，重建 PDF 后立即复验。它会在输出目录写入本次 manifest.json 和 report.json。失败记录仍保留在 report.json，后续离线检查应同时核对原始清单和本次清单中的文章数。需要并行时，让各进程使用不相交的文章列表和独立输出目录。

## 4. 逐页检查与发布前复核

- 检查所有报错页以及相邻页。用原页核对表头、单位、公式、脚注、图形、链接和跨栏语义。
- 对历史故障的关键位置保留正向和反向断言。表格中的标识可以原样保留，说明文字仍要翻译。参考文献单独核对题名、作者、刊名和卷页。
- Precise 在默认 Codex 中文翻译中会用 Fast 复核发生明显叠印、作者上标与单位编号粘连、参考文献合并的页面。翻译日志会列出这些页面。检查既要覆盖原始问题，还要确认其他页未变化。
- 最后用待交付安装包中的程序再次核验，记录应用版本、源文件摘要值、排版引擎、页数及未解决的问题。离线检查不能替代全文语义审校。

## 5. 固定开发、回归与盲测样本

准备两份独立清单，格式沿用第 2 节。已见样本写入 `known.json`，尚未用于调试或验收的原稿写入 `unseen.json`。每条至少提供 `id`、`source`、`source_sha256`。建议用同一 DOI 或规范化作品标识作为 `work_id`，防止同一论文的不同版本跨组。相同哈希和重复作品标识都会阻止冻结。仅允许开发使用的记录加 `"development_only": true`。

盲测条目须标记 `"unseen": true`，不能夹带旧译文、检查规则或人工结论。工具只读哈希、文件结构和页数，无须提取盲测正文。哈希只能排除字节相同的文件，未参与开发的事实需由样本提供方确认。封存依靠清单和流程隔离，文件仍保存在本机。

~~~powershell
python script/pdf_benchmark.py freeze local/known.json local/unseen.json local/v1
python script/pdf_benchmark.py check local/v1 development
python script/pdf_benchmark.py check local/v1 regression
python script/pdf_benchmark.py check local/v1 blind
~~~

默认抽取 80 篇开发、30 篇回归和 30 篇盲测。可用 `--sizes 80 30 30` 与 `--seed pdf2zh-v1` 指定规模和排序种子。同一候选池的顺序不会改变分组。冻结只写新目录，生成 `lock.json` 和三份分组清单。保持原稿路径不变，迁移或更新需另建版本。开发集用于调试，回归集只核对被冻结的条件。固定样本之间不要按修复结果互换。

第 3 节重跑脚本接受其中任一组的 `manifest.json`。盲测运行另需 `--evaluate-blind`，要求核验完整清单并使用新缓存，不能只挑几篇或指定旧缓存。启用模型请求会发送文档片段，冻结和离线核验不会。盲测结果进入调试后，应把这些原稿移出下一批盲测候选。

## 6. 记录首次人工验收

回归组的自动检查报告按第 2 或 3 节生成。使用同一个冻结版本生成复核表，把原始空表留作记录，在副本中逐篇填写。命令中的 `candidate-01` 应替换为本次构建标识。

~~~powershell
python script/pdf_benchmark.py review-template local/v1 regression local/run/report.json --output local/run/blank.json
Copy-Item -LiteralPath local/run/blank.json -Destination local/run/reviews.json
python script/pdf_benchmark.py score local/v1 regression local/run/report.json --reviews local/run/reviews.json --version candidate-01 --output local/run/score.json
~~~

| 人工复核字段 | 记录方式 | 目标 |
| --- | --- | --- |
| first_pass | 首次人工检查是否无需修订即可接受，填布尔值 | 按文章统计，至少 90% |
| serious_layout_errors | 严重遮挡、越界、公式错位等影响阅读的错误处数 | 每 100 页至多 1 处 |
| formula_errors、number_errors | 分别填写公式错误数和数值错误数，包含遗漏 | 合计 0 处 |
| regressions | 已修复问题复发的处数 | 0 处 |
| manual_intervention | 是否需要人工改动原稿、译文或排版，填布尔值 | 按文章统计，至多 5% |

报告按组独立生成。缺少文章、缺少人工复核或留空时，质量指标保持空值，不能把未核验计为通过。工具核对原稿、单语和双语 PDF 的哈希，拒绝将旧译稿的人工结论移到新文件。自动检查失败或人工指标未达标时返回 1，证据不完整返回 2，全部通过返回 0。自动提示与保留原文分开计数，历史文件没有回退记录时标为未知。
