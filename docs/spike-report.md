# 阶段 0 技术验证记录

## 0.1 测试语料

2026-11-23 已验收合成样本的结构与重建一致性。次日的逐字可见性复核发现了中文字体基线缺陷，修正结果见下文。

### 字体

`python scripts/fetch_fonts.py` 从 notofonts/noto-cjk 的发布包取得静态区域子集 OTF：

| 文件 | 版本 | SHA256 |
|---|---|---|
| `NotoSansSC-Regular.otf` | Sans 2.004 | `faa6c9df652116dde789d351359f3d7e5d2285a2b2a1f04a2d7244df706d5ea9` |
| `NotoSansSC-Bold.otf` | Sans 2.004 | `c6cb5a93abaa9edc8ee7463b7ebb7f42d618d40e6ed2f7a5371c97b0b64767c0` |
| `NotoSerifSC-Regular.otf` | Serif 2.003 | `e8f396decc1f0963a016a989c3d8852e863d1350996f573860a80767c83a1cd3` |
| `NotoSerifSC-Bold.otf` | Serif 2.003 | `24693d48bdb9152f0a06b02af625638a1097abd6de4010ebba027f6e82710527` |

许可文本 `assets/fonts/OFL.txt` 的 SHA256 是 `6a73f9541c2de74158c0e7cf6b0a58ef774f5a780bf191f2d7ec9cc53efe2bf2`。

已放在 `assets/fonts/` 且校验和一致的文件会保留。校验和不符时脚本退出，不覆盖，除非使用 `--force`。

### 合成样本

`python scripts/make_corpus.py` 写入 `tests/corpus/synthetic/`。每份样本的预期特征在 `manifest.json`。页面尺寸都是 612×792 点。

| 样本 | 要证明的特征 |
|---|---|
| `zh_serif.pdf` | Noto Serif SC Regular 与 Bold 两段横排中文 |
| `zh_sans.pdf` | Noto Sans SC Regular 与 Bold 两段横排中文 |
| `zh_en_mixed.pdf` | 同一行里中文为 Noto Sans SC，英文为内置 Helvetica |
| `two_column.pdf` | 左右两栏，中线两侧各有文字 |
| `text_over_image.pdf` | 文字中心落在图片 bbox 内，且画在图片之后 |
| `clipped_image.pdf` | 图片 Do 前有 `re W n`，裁剪框小于图片框，框外像素仍是白底 |
| `inline_image.pdf` | `BI/ID/EI` 内联图，没有 Image XObject，xref 为 0 |
| `shared_image.pdf` | 两页引用同一个 Image 对象，bbox 不同 |
| `rotated_90.pdf` | 页面 `/Rotate 90`，文字仍在未旋转的用户空间 |
| `cropbox_offset.pdf` | CropBox 为 `[72 144 540 700]`，框外有 `OUTSIDE-CROP` |
| `shared_form_header.pdf` | 两页 Do 同一个 Form，页眉文字在 Form 流里 |
| `subset_font.pdf` | `subset_fonts(fallback=True)` 后带子集前缀，并去掉未用字形 |
| `table.pdf` | 矢量线表格，`find_tables()` 读回单元格；文字用内置 `china-ss` |

本次生成后读到的关键对象：

- 内联图 1 个，页面 XObject 为空。
- 共享图片对象号 `(6, 0)`，两页相同。
- 共享 Form 对象号 `(9, 0)`，BBox `[0 0 612 48]`，页面内容流不含 `SHARED-HEADER`。
- 裁剪操作符顺序：`q re W n cm Do Q`。
- MediaBox `[0 0 612 792]`，CropBox `[72 144 540 700]`。
- 旋转页 `/Rotate 90`，显示尺寸 792×612。
- 子集字体名 `BYSBBH+Noto Sans SC Regular`。“集”保留，“龘”去掉。

### 子集化

对只含一句中文的文档直接调用 `subset_fonts()`：MuPDF 报 `Reserved charstring byte`，嵌入字体仍是 8331336 字节，“龘”仍在。接着调用 `subset_fonts(fallback=True)`：字体缓冲变为 394072 字节，“集”仍在，“龘”消失。语料保存时使用 fallback。

### 结论

0.1 的合成语料可作为 0.2 的输入。0.2 比较同文回写时，保留原始提取文本，用 NFKC 辅助诊断已知的 Noto 兼容区汉字。生成含 CFF OTF 的合成样本使用 `subset_fonts(fallback=True)`。

### 2026-11-23 · Windows 独立验收

| 验收项 | 结果 |
|---|---|
| 测试环境 | Python 3.12.14，PyMuPDF Lite 2.1（MuPDF 1.28.6），pikepdf 10.18.2，fontTools 4.68.0 |
| 字体 | 在空目录实际下载两份固定版本的官方压缩包，压缩包、四份 OTF 和 OFL 许可文本的 SHA256 均一致。第二次直接复用五个文件。 |
| 重建 | 原交付和新生成的 13 份 PDF 全部通过 `make_corpus.py --check`，完整 manifest 一致。15 页的提取文字、页面框、旋转与 144 dpi 渲染像素一致。排除 PDF `/ID` 字段后，13 份 PDF 逐字节一致。 |
| 结构复核 | 原交付和重建样本均包含一个真正的 4×4 内联图。两页通过 `Do` 分别调用同一个 Image `(6, 0)` 和同一个页眉 Form `(9, 0)`。裁剪顺序为 `q re W n cm Do Q`。CropBox 显示区域为 468×556 pt，只提取到框内标记。 |
| 自动检查 | Python 3.12 下 pytest **23 passed**。`ruff check .` 与 `ruff format --check .` 均通过。 |
| 真实语料 | 当前本机目录有 0 份真实 PDF。JF 准备 15–30 份后，可用于阶段 0.2 的实测。 |

重建样本位于 `reports/phase-0.1-review/synthetic/`。原交付脚本和合成样本保留供后续试验。

### 2026-11-24 · 中文可见性更正

原先的校验能提取 Noto 中文并重建相同像素，但遗漏了“每个汉字实际有笔画”。在原版 `zh_sans.pdf` 中，两段中文均能提取，对应区域的像素却全部为白色。正文为空时，重建图与原图仍可完全相同。

自带静态 OTF 的 CFF 字体内部 CID 与 GID 排序不同。现对交给 TextWriter 的字体副本重新编号，保留字形顺序、轮廓和字符映射。已替换 12 份含 Noto 的合成 PDF，增加逐字笔画及字体轮廓回归测试。修正前的 13 份 PDF 和清单在 `reports/phase02-baseline-original/`，正式试验使用修正后的 `tests/corpus/synthetic/`。

## 0.2 同文回写

### 样本与试验方法

2026-11-24 在 Windows 上，从用户指定的三个目录递归取得 9、4、2 份 PDF。按 SHA256 核实 15 份各不相同，全部使用。真实语料共 574 页。依据生成器和文字层，2 份 Word 文档（305 页和 231 页）归入常见横排组；其余 13 份共 38 页单列。真实原件、匿名本地副本及其摘要对应关系见本机 `reports/phase02-inputs/manifest.json`。

按页提取可见文字块，依据相邻行的方向、字号、基线和缩进拆分段落。每段单独从原始字节打开完整文档副本，只涂销文字，验证邻字及其位置，再按原字符基线写回原字符。字体候选包括原页 CJK 资源、内嵌字面、Windows 实际安装字面和项目自带 Noto；检查实际覆盖及嵌入许可。保留原始 Unicode 逐字核对。共享内容流和 Form 另做跨页核验。

像素比较使用 144 dpi，新旧文字框并集外扩 2 pt。RGB 任一通道相差超过 8 计入变化，框外变化像素比例须小于 0.1%。本次给同文回写设定的框内门槛是变化像素不超过前后前景并集的 5%；复杂背景按边缘像素估算前景。框外有少量变化的案例在 HTML 中标注。提取到的邻字、位置、样式或描边线宽发生变化直接计为失败。分母包括本次尝试的失败和只读段落，无文字页独立列出。

### 可复现的空白区域对照

在三个真实页面的空白处 `(1, 1)–(6, 6) pt` 加入删除标记，确认区域纯白且命中 0 个字形。关闭注释渲染后，仅添加标记产生 0 个变化像素；执行只删文字的 `apply_redactions()` 后，框外分别变化如下。

| 样本 | 页码 | 框外变化像素 | 非目标描边变化字形 |
|---|---:|---:|---:|
| real-014 | 2 | 5,702 | 22 |
| real-015 | 2 | 3,802 | 14 |
| real-001 | 1 | 4,505 | 21 |

三页中，原本小于 1 pt 的描边线宽被改写为 1 pt。隐藏文字后像素差异归零。仅用内置 Helvetica、0.3 pt 描边即可复现，微型页产生 1,187 个框外变化像素。数据在 `reports/visual/blank-control.json`，复现入口为 `python -m spikes.blank_redaction_control --help`。这项结果适用于实测的 PyMuPDF Lite 2.1 / MuPDF 1.28.6。

### 重跑

在项目根目录和已安装项目依赖的 Python 3.12 环境中运行：

```powershell
python -m spikes.run_text_trials --manifest reports/phase02-inputs/manifest.json --jobs 4 --out reports/visual
```

省略 `--manifest` 仅跑合成语料。报告入口为 `reports/visual/index.html`，逐段数据为 `reports/visual/results.json`。真实页的截图、来源文件和本地输出均按项目规则保存在排除提交的目录。

### 同文回写结果

| 样本组 | 通过 / 尝试段落 | 达标率 | 方案目标 |
|---|---:|---:|---|
| 合成，13 份 / 15 页 | 35 / 35 | 100.00% | 100%，通过 |
| 常见横排，2 份 Word 导出 | 1,881 / 10,248 | 18.35% | ≥90%，未通过 |
| 其他真实样本，13 份 | 102 / 1,150 | 8.87% | 归类统计 |

real-014 通过 1,872/6,946 段（26.95%），其中 4,263 段回写墨迹差异超限，809 段邻段文字描边变化，2 段邻字校验失败。real-015 通过 9/3,302 段（0.27%），3,001 段邻段描边变化，160 段墨迹差异超限，130 段写入字符或基线不符，2 段邻字校验失败。两份文件均逐段尝试，没有跨文档推算。4 个无文字页全部来自 real-010。

常见组中 4,423 段归因为回写墨迹超限，3,810 段归因为邻段描边变化。分类按首先报告的原因统计，一个案例可同时存在多项差异。在部分页面中，按内部字体名称找到本机等线后可完全恢复个别段落；同名字体、合法的字形覆盖与准确的起笔坐标仍不足以保证全部段落外观相同。

## 0.3 改字试验

合成组的 35 段全部执行短句、长句及中英混排。真实组预先固定选择每份文件首、中、末页的首段，重复页只取一次，无文字页单列。实际取到 21 个真实段落，每种改写各执行 21 次。短句包括单字目标清空；长句长度超过原段，按原框宽度换行。每个新写入的非空白字，都要与删除原字后的背景做独立墨迹检查。

| 试验 | 合成，35 段 | 常见真实，6 段 | 其他真实，15 段 | 全部真实，21 段 |
|---|---:|---:|---:|---:|
| 短句 | 35/35 | 3/6 | 6/15 | 9/21 |
| 长句 | 23/35 | 1/6 | 5/15 | 6/21 |
| 中英混排 | 28/35 | 3/6 | 5/15 | 8/21 |

通过的 23 个合成长句与 6 个真实长句均发生换行。合成组失败的 19 次改写都会覆盖邻段。真实组失败的 40 次改写中，25 次有邻段描边变化，13 次会覆盖邻段，2 次超出可见页。工作副本每次使用完毕即丢弃。

### 保存核验、限制与阶段决策

前八页中按每个文件、每种模式选最先通过内存校验的案例，共对 72 个案例执行字体子集化、非增量保存、重开和全文件逐页像素、文字及位置比对。65 个案例使用 fontTools 路径。另有 5 个因该路径产生保存前后差异，2 个因其处理字体字典时抛错，改从同一内存状态另起副本调用原生子集化，逐页复验通过。原生路径遇到 CFF 字体可能报告无法子集化，输出可保留较大的字体；本次验证了重开保真，未建立文件体积保证。逐段内存试验与这 72 个保存抽查的覆盖范围不同。

合成门槛通过，常见横排真实组明显低于 90%。按第 9 节停在阶段 0.2/0.3。优先备选是在上述微型样例上比较能否保留描边线宽的 MuPDF 修复，再以原字体、字形及原绘制参数验证回写外观，最后用相同语料和阈值重跑。若投入过大，另一选择是将无法安全回写的页面或段落置为只读，并重新商定 v1 支持范围。仅放宽像素阈值无法解决邻段样式已被改变的问题。

## 2026-11-24 · Helvetica 描边修复与同批复测

### 删除空白区域

在内置 Helvetica 上用 0.3 pt 描边绘制三个 X，将删除框放在远离文字的白底上。MuPDF 1.28.6 执行文字涂销时，丢弃了线宽和斜接限制，导致描边回到默认值。只恢复线宽仍会改变笔画转角。

试验引擎给页面内容流中直接绘制的描边文字指令临时加标记。MuPDF 执行原生文字删除后，引擎对带标记且保留下来的文字恢复原画笔参数，再恢复该处原有的图形状态。标记用后移除，所有写入都使用新建的流对象。已删除的字符串不会参与重建。合成回归另覆盖了共享页面内容流、不同作用域的画笔及矢量线条。

在同一台机器上以 144 dpi 渲染，按原规则统计任一通道差值大于 8 的框外像素。各删除框内均为纯白，命中 0 个字形。

| 样例 | 原生删除，MuPDF | 修复后，MuPDF | 原生删除，Poppler | 修复后，Poppler |
|---|---:|---:|---:|---:|
| Helvetica 最小样例 | 1,187 | 0 | 1,106 | 0 |
| real-014 第 2 页 | 5,702 | 0 | 4,785 | 5 |
| real-015 第 2 页 | 3,802 | 0 | 3,225 | 0 |
| real-001 第 1 页 | 4,505 | 0 | 3,937 | 0 |

另用 Helvetica 在一个文字指令内删除词尾，保留词首、另一处描边词和三条表格线。MuPDF 渲染中，目标框内有 2,363 个像素发生预期变化，框外差异从 3,542 降至 0。保存重开后检查剩余文字指令，删除内容、临时标记均已清除，保留字形的位置和描边宽度一致。

### 0.2 同文回写

复用了上轮的 15 个真实文件、13 个合成文件及段落划分。按文件、页码、段落、改写方式及样本组逐项配对，共 11,601 对。15 个原件与匿名副本的 SHA256 一致。判定继续使用 144 dpi、通道容差 8，框内同文墨迹差异上限 5%，框外变化比例上限 0.1%，并单独比对邻字位置和描边。4 个无文字层的扫描页单列。

真实文件完整复跑两遍。第二遍还发现合成内联图片页的填充文字被误判为含描边，已补回归并修正。逐页解析全部 589 页后，只有这一个合成页会进入最后调整的分支。最终报告采用第二遍的真实结果和修正后重新执行的全部 13 份合成结果。[逐页核对记录](../reports/stroke-fix/scratch/inline-scope.json)

| 样本组 | 原通过数 / 尝试数 | 修复后通过数 / 尝试数 | 原通过率 | 修复后通过率 | 提升（百分点） |
|---|---:|---:|---:|---:|---:|
| 全部真实 PDF | 1,983 / 11,398 | 5,786 / 11,398 | 17.40% | 50.76% | +33.37 |
| 其中，常见横排 Word 导出 | 1,881 / 10,248 | 4,949 / 10,248 | 18.35% | 48.29% | +29.94 |
| 其中，其他真实文件 | 102 / 1,150 | 837 / 1,150 | 8.87% | 72.78% | +63.91 |
| 合成 | 35 / 35 | 35 / 35 | 100.00% | 100.00% | 0.00 |

百分点按未舍入的比率计算。两份 Word 文档分别从 1,872 升至 2,389 / 6,946（real-014），从 9 升至 2,560 / 3,302（real-015）。常见组的首要失败原因中，邻字描边变化从 3,810 段减至 156 段。其中 3,068 段转为通过，586 段解决邻字描边后仍因目标墨迹差异超限而失败。

常见组剩余的 5,299 个失败中，5,009 个为目标文字墨迹差异超限，156 个为邻段描边变化，130 个为字符或基线不符，4 个为邻字丢失或位置、样式改变。156 个描边失败集中于 real-014 的 11 页。第 23 页第 2.1 段附近的 20 个邻字位于页面直接引用的 Form XObject 中，原宽 0.42 pt。第 114 页第 2.1 段附近的 8 个邻字位于嵌套的 Form 中，原宽约 0.88517 pt。两例邻字坐标相同，涂销后其线宽变为 1 pt，均被原验收规则拒绝。

### 0.3 改字

每种改法沿用原有的 21 个真实段落。短句包含清空单字目标。三种改法的合计是 63 次试验。

| 改写方式 | 原通过数 / 尝试数 | 修复后通过数 / 尝试数 | 原通过率 | 修复后通过率 | 提升（百分点） |
|---|---:|---:|---:|---:|---:|
| 短句 | 9 / 21 | 21 / 21 | 42.86% | 100.00% | +57.14 |
| 长句 | 6 / 21 | 9 / 21 | 28.57% | 42.86% | +14.29 |
| 中英混排 | 8 / 21 | 18 / 21 | 38.10% | 85.71% | +47.62 |
| 合计 | 23 / 63 | 48 / 63 | 36.51% | 76.19% | +39.68 |

真实改字新增 25 次通过。12 个长句仍失败，其中 10 个会覆盖邻段，2 个超出页面。另有 3 个混排案例会覆盖邻段。合成组短句、长句、混排仍分别通过 35、23、28 项，各 35 项。相比上轮，全部试验中原先通过的项目均再次通过。

### 保存抽查与阶段判断

本轮有 95 个代表案例通过完整保存、重开和逐页复验。其中 88 个采用 fontTools 子集化，5 个因保存差异、2 个因子集化异常而从同一编辑状态改用原生路径，通过相同复验。另一个独立现象是，当前绑定在开启 journal 的文档上直接调用 `tobytes()` 后，可能出现撤销位置已回退、内容却未恢复。本轮的保存抽查使用一次性工作副本，撤销和重做在序列化前验证。后续引入长期打开的编辑文档时，需单独覆盖导出后继续撤销的流程。

常见组距离计划的 90% 门槛还有 41.71 个百分点。下一轮应优先以真实失败段落复现目标字形的墨迹差异，核对原字体字形、渲染模式和绘制参数。图片编辑等后续里程碑待该门槛重新评估后安排。

本地 [逐项前后对照](../reports/stroke-fix/comparison.html)、[改前／改后／差异图](../reports/stroke-fix/visual/index.html)、[独立渲染对照](../reports/stroke-fix/scratch/independent-controls.json) 及 [Form 描边失败样例](../reports/stroke-fix/scratch/remaining-stroke-diagnosis.json) 可用于复核。

### 复现

```powershell
python -m spikes.blank_redaction_control --native --sample tests/corpus/real/phase02/real-014.pdf 2 --sample tests/corpus/real/phase02/real-015.pdf 2 --sample tests/corpus/real/phase02/real-001.pdf 1
python -m spikes.blank_redaction_control --sample tests/corpus/real/phase02/real-014.pdf 2 --sample tests/corpus/real/phase02/real-015.pdf 2 --sample tests/corpus/real/phase02/real-001.pdf 1
python -m spikes.run_text_trials --manifest reports/phase02-inputs/manifest.json --jobs 10 --out reports/stroke-fix/visual
python reports/stroke-fix/compare.py
```

## 2026-11-24 · Word 导出文件的同文回写笔画差异

本轮基线为上一次修复后的 `reports/stroke-fix/visual/results.json`。常见横排组 4,949 / 10,248 段通过，另有 5,009 段因目标墨迹差异超限而失败。从两份文件各选了含普通填充、填充加描边的失败案例，覆盖页面直接绘制的宋体、黑体，以及嵌套 Form 中的等线。以下段号沿用本地视觉报告。

| 文件 | 页、段 | 目标字形数 | 旧回写墨迹差异 | 新回写墨迹差异 | 单变量对照结果 |
|---|---|---:|---:|---:|---|
| real-014 | 第 2 页，12.3 | 19 | 20.49% | 0% | 还原原字起笔位置后恢复 |
| real-014 | 第 130 页，15.1 | 31 | 13.44% | 0% | Form 中的等线，最大起笔偏移 0.06903 pt |
| real-014 | 第 202 页，17.1 | 39 | 13.26% | 0% | Form 中的等线，最大起笔偏移 0.08762 pt |
| real-014 | 第 305 页，9.1 | 10 | 76.45% | 0% | 使用原字体仅填充时仍有 1,863 个变化像素，恢复描边后为 0 |
| real-015 | 第 2 页，12.1 | 62 | 6.68% | 0% | 最大起笔偏移 0.00836 pt |
| real-015 | 第 70 页，6.2 | 4 | 95.46% | 0% | 起笔位置完全重合，恢复描边后 484 个变化像素降至 0 |
| real-015 | 第 104 页，1.1 | 20 | 9.59% | 0% | 最大起笔偏移 0.00479 pt |

这七段旧写入的字形编号均与原文对应。对其中五个普通填充段落，固定原字体资源、字码和字号，仅把起笔位置换成旧写入器实际输出的位置，就复现了每段原有的变化像素数。旧代码逐字把原坐标传给 TextWriter，输出时多个字被合并到同一个 `TJ` 数组，字距调整量取整。第 130 页的 31 个字最终只写了一个起点和一组字距调整，26 个字的位置偏移超过 0.01 pt。另外两处原 PDF 用字形填充和描边共同画出笔画，旧写入只保留填充。这两类原因由上述样例证实，未据此推算其在其余段落中的占比。

修复从 MuPDF 的实际绘制记录获取每个目标字的原编码、字体资源、文字与页面变换、颜色和画笔状态。删除仍走原生文字涂销，写入前核对目标已清空、邻字仍在。随后逐字写入独立文字矩阵。若原字体资源属于 Form，则给当前页建立私有资源绑定。无法明确匹配字形和编码的段落沿用既有写入与验收路径。7 个抽查段落在正式入口复测后，按项目的 144 dpi 和通道容差 8 计算，目标与框外的变化像素均为 0。[单变量对照数据](../reports/word-ink/diagnosis.json)

七段均完成撤销、重做、字体子集化和非增量保存，分别重开并逐页核验所在的 305 页或 231 页文件。以 Poppler 独立渲染相同七个目标区域，六段变化像素降为 0，real-014 第 305 页第 9.1 段从 2,018 个降至 1 个。[正式入口和保存复验](../reports/word-ink/representative-checks.json) · [独立渲染复验](../reports/word-ink/independent-after.json)

### 同批全量结果

| 同文回写样本 | 修复前 | 修复后 | 提高（百分点） |
|---|---:|---:|---:|
| real-014 | 2,389 / 6,946（34.39%） | 6,771 / 6,946（97.48%） | 63.09 |
| real-015 | 2,560 / 3,302（77.53%） | 3,300 / 3,302（99.94%） | 22.41 |
| **常见横排组合计** | **4,949 / 10,248（48.29%）** | **10,071 / 10,248（98.27%）** | **49.98** |

常见组原来因墨迹差异超限失败的 5,009 段中，4,992 段转为通过。另有 130 段原先写入字符或基线不符，本轮全部通过。10,071 个通过案例的框外变化像素数均为 0，其中 10,067 段的框内变化像素数也为 0（144 dpi，任一通道差值大于 8 才计数）。两份文件分别达到本组 90% 的验收门槛。

剩余 177 段中，156 段有邻段描边变化，17 段有目标墨迹差异，4 段有邻字丢失或位置、样式差异。17 个目标墨迹案例中，有 10 段原本被后绘制的图片覆盖，文字删除时画面没有变化，回写到图片上方后反而变得可见。例如 real-014 第 157 页的 5.1 段含 11 个这样的黑字。另 7 段在 real-014 第 22 页，页面含图形蒙版，触发安全回退，通用写入的墨迹仍超限。[10 段叠放顺序核验](../reports/word-ink/stacking-control.json) · [蒙版回退核验](../reports/word-ink/fallback-page-22.json)

同批 15 份真实 PDF 中，其他真实文件同文通过 1,007 / 1,150，真实改字试验仍为 48 / 63。13 份合成 PDF 的同文 35 / 35 通过。全部 11,601 个案例按文件、组、页、段与模式配对，以相同阈值验收，原先通过的案例均再次通过。另按原抽样规则对 95 个代表案例完整保存重开，逐页核验通过。[逐项配对结果](../reports/word-ink/comparison.html) · [视觉报告](../reports/word-ink/visual/index.html)

本地可用以下命令复跑。旧报告保存在 `reports/stroke-fix/visual/`，新的视觉报告和机器可读结果分别输出至 `reports/word-ink/visual/index.html` 和 `reports/word-ink/visual/results.json`。

```powershell
python -m spikes.run_text_trials --manifest reports/phase02-inputs/manifest.json --jobs 10 --out reports/word-ink/visual
python reports/word-ink/compare.py
```

## 2026-11-24 · Form 内邻字描边复测

本轮对照上次常见横排组 10,071 / 10,248（98.27%）的结果。156 个邻字描边失败均来自 real-014 的 11 页。第 23 页有 76 个案例，其余 80 个分布在第 114、115、163、164、196、197、231、232、262、263 页。段落和页码使用相同的本地视觉报告编号。

### 失效发生在 Form 内部的文字绘制指令

在这 11 页各选同一块纯白角落，仅执行文字涂销，均命中 0 个字形。MuPDF 1.28.6 仍沿着页面的 Form 调用向下重写内容流。叶 Form 中幸存文字的描边模式 `Tr` 得到保留，但原来的线宽 `w` 丢失，渲染改用了默认值 1。上轮代码只检查并标记页面直接绘制的描边文字，这些页面的顶层内容流没有 `Tr`。因此即使目标在 Form 外面，Form 里面的邻字也可能变粗。

| 匿名文件与位置 | 实际构造 | 旧引擎独立观测 |
|---|---|---|
| real-014 第 23 页，2.1 段 | 页面直接引用含描边文字的 Form，编辑页面正文 | 20 个邻字的线宽由 0.42 pt 变为 1 pt，框外变化 4,299 像素 |
| real-014 第 23 页，7.1 段 | 目标和幸存邻字处于同一 Form | 真正删去 2 个描边目标，另外 18 个邻字变粗，框外变化 3,891 像素 |
| real-014 第 114 页 | 页面先引用外层 Form，描边位于内层 Form | 空白删除造成 8 个字由约 0.88517 pt 变为 1 pt，框外变化 2,938 像素 |
| real-014 第 115 页 | 另一处嵌套 Form | 空白删除造成 8 个字由约 0.74503 pt 变为 1 pt，框外变化 3,175 像素 |

对第 23、114、115、163 页又做了单变量试验。保留原生空白涂销后的页面与 Form，只在过滤后的叶 Form 文字处加回原线宽，四页分别从 4,299、2,938、3,175、4,513 个框外变化像素降到 0。统计沿用 144 dpi、RGB 任一通道差值大于 8 的规则。[四页线宽对照](../reports/form-stroke/width-only-controls.json) · [全部 11 页的原生对照](../reports/form-stroke/all-blank-native.json)

### 修复与复测结果

修复按实际执行的 `Do` 指令追踪 Form 调用，包括调用处继承的画笔、图形状态和坐标变换。需要修正的调用使用私有的资源绑定和新内容流。先标记原有描边文字，经 MuPDF 真正删除目标后，仅对幸存且能匹配标记的文字恢复原画笔，并移除临时标记。同一个 Form 被不同页面、或被同一页以不同线宽多次调用时，按调用分别处理。

文字参与裁剪、幸存描边文字的标记丢失或所需资源的归属无法确认时，本次试验会中止。合成回归同时覆盖由调用方设置的描边与裁剪，以及同页中无需资源字典的纯矢量 Form。对只出现一次的删除目标，另在非增量导出后逐个检查文字绘制指令，核实已删除的字串确实消失。[共享调用与保存回归](../reports/form-stroke/shared-after.json)

| 同文回写样本 | 修复前 | 修复后 | 新增通过 |
|---|---:|---:|---:|
| real-014 | 6,771 / 6,946（97.48%） | 6,922 / 6,946（99.65%） | 151 |
| real-015 | 3,300 / 3,302（99.94%） | 3,300 / 3,302（99.94%） | 0 |
| **常见横排组合计** | **10,071 / 10,248（98.27%）** | **10,222 / 10,248（99.75%）** | **151** |

提升按计数计算为 151 ÷ 10,248 × 100 = **1.47 个百分点**。原有 156 段的邻字描边变化数和框外超阈值像素数全部降至 0。151 段通过全部检查，另有 5 段仍因目标墨迹超限失败，分别是第 114、163、196、231、262 页的 5.1 段。逐页检查表明，每段均有 11 个字被后绘制的图片完整盖住。真正删除后，目标原点全部消失，目标框内画面无变化。回写后字位于图片上方，每段增加 945 个变化像素。这 5 段与此前的 17 个目标墨迹失败合计为 22 段，另有 4 段邻字丢失或位置、样式差异，常见组共剩 26 段未通过。[5 段修复后核对](../reports/form-stroke/covered-targets-fixed.json)

原 11 个故障页的空白涂销框外均为 0 个变化像素。5 个真实代表案例分别验证了原生删除、回写、撤销、重做及保存重开，每例都对所在的 305 页文件逐页进行了复验。MuPDF 和 Poppler 在全部 5 例目标框外均测得 0 个变化像素。在合成共享案例中，跨页原 Form 内容、同一页上另一次调用继承的画笔也得到保留。[代表样例图](../reports/form-stroke/examples.html) · [逐例保存与渲染结果](../reports/form-stroke/representative-checks.json) · [11 页空白涂销复验](../reports/form-stroke/all-blank-fixed.json)

同批 15 份真实 PDF、13 份合成 PDF 共 11,601 个案例完成配对。原先通过的案例均再次通过。合成同文 35 / 35，真实改字 48 / 63，共 95 个代表案例通过原抽样规则的完整保存重开核验。[配对统计](../reports/form-stroke/comparison.html) · [全量视觉报告](../reports/form-stroke/visual/index.html)

```powershell
python -m spikes.run_text_trials --manifest reports/phase02-inputs/manifest.json --jobs 10 --out reports/form-stroke/visual
python reports/form-stroke/compare.py
```

## 0.4 图片移动、缩放、删除和替换

2026-11-24 在 Windows 上用合成语料完成。本机 `py -3.12` 不存在，实际运行项目 `.venv`：Python 3.13.2，pymupdf-lite 2.1（MuPDF 1.28.6），pikepdf 10.18.2，Pillow 13.0.0。

每个案例从原 PDF 字节打开独立副本，并先 `journal_enable()`。内容流用 pikepdf 在空文档里解析，跟踪 `q/Q`、`cm` 和裁剪。页面坐标换算集中在 `spikes/trial_geometry.py`：PDF 行向量，用户变换 `T` 先变到 PDF 空间，再按 `X = C · T · C⁻¹` 插到选中绘制之前。专属矩形裁剪和图片在同一个 `q…Q` 里时，变换包住整段。写回使用 `spikes/trial_stream.py` 的 `new_stream()`，再 `page.set_contents()`。需要改资源名时，给当前页复制一份私有 XObject 字典，不改其他页仍在引用的字典。

撤销和重做在调用 `tobytes()` 之前完成。保存另开内存副本，`subset_fonts(fallback=True)` 后非增量 `save(garbage=3, deflate=True, use_objstms=1)`，重开并逐页核对。

像素口径为 144 dpi，任一 RGB 通道差值大于 8 计为变化。旧、新可见区域并集外扩 2 pt。16 个基本案例的区外变化像素都是 0。裁剪案例另统计图片框内、裁剪框外的非白像素，移动、缩放、替换均为 0。

替换图是 16×8 的黄紫棋盘，像素宽高比 2:1。宽高比按**拉伸**处理：不改该次出现的 `cm`，预期边界就是替换前的 bbox。内联图在替换时不保留 BI/ID/EI，改为新建 Image XObject；移动和缩放仍保留内联格式。

| 样本 | 操作 | 实际 bbox | 区外像素 | 保存重开 |
|---|---|---|---:|---|
| text_over_image.pdf | 移动 | 140.00, 220.00, 480.00, 460.00 | 0 | fonttools |
| text_over_image.pdf | 缩放 | 165.00, 240.00, 335.00, 360.00 | 0 | fonttools |
| text_over_image.pdf | 删除 | 已删除 | 0 | fonttools |
| text_over_image.pdf | 替换 | 80.00, 180.00, 420.00, 420.00 | 0 | fonttools |
| clipped_image.pdf | 移动 | 140.00, 120.00, 380.00, 360.00 | 0 | fonttools |
| clipped_image.pdf | 缩放 | 140.00, 140.00, 260.00, 260.00 | 0 | fonttools |
| clipped_image.pdf | 删除 | 已删除 | 0 | fonttools |
| clipped_image.pdf | 替换 | 80.00, 80.00, 320.00, 320.00 | 0 | fonttools |
| inline_image.pdf | 移动 | 132.00, 220.00, 204.00, 292.00 | 0 | fonttools |
| inline_image.pdf | 缩放 | 90.00, 198.00, 126.00, 234.00 | 0 | fonttools |
| inline_image.pdf | 删除 | 已删除 | 0 | fonttools |
| inline_image.pdf | 替换 | 72.00, 180.00, 144.00, 252.00 | 0 | fonttools |
| shared_image.pdf 第 1 页 | 移动 | 132.00, 140.00, 232.00, 240.00 | 0 | fonttools |
| shared_image.pdf 第 1 页 | 缩放 | 97.00, 125.00, 147.00, 175.00 | 0 | fonttools |
| shared_image.pdf 第 1 页 | 删除 | 已删除 | 0 | fonttools |
| shared_image.pdf 第 1 页 | 替换 | 72.00, 100.00, 172.00, 200.00 | 0 | fonttools |

`text_over_image.pdf` 替换后，原文「叠在图片上」的字符和坐标不变，文字仍绘制在图片之后。`clipped_image.pdf` 的专属裁剪随图片移动或缩放。`shared_image.pdf` 只改第 1 页，第 2 页逐像素一致，资源字典也没有被换掉。

同页同名回归 `repeated_image.pdf` 用资源名把同一张图片画了两次。删除第一次后，第二次的位置和像素摘要不变。替换第二次后，bbox 仍是 216.00, 48.00, 336.00, 132.00，第一次保持原图。两条都通过，区外像素为 0。

曲线裁剪 `curved_clip.pdf` 的移动被安全拒绝，原因是「无法确认裁剪路径的范围」。内容流未改，journal 没有留下可撤销的操作，保存记为未保存。合计操作通过 18，安全拒绝 1，失败 0。

```powershell
.\.venv\Scripts\python.exe -m spikes.run_image_trials --out reports/phase04/visual
.\.venv\Scripts\ruff.exe check .
.\.venv\Scripts\ruff.exe format --check .
.\.venv\Scripts\pytest.exe -q
.\.venv\Scripts\pytest.exe -m visual -q
```

报告在 `reports/phase04/visual/index.html`，逐项数据在 `reports/phase04/visual/results.json`。本次 `ruff check .` 与 `ruff format --check .` 通过。pytest **101 passed**，其中 `pytest -m visual` **36 passed**。

### 2026-11-25 独立验收

使用 Codex 自带 Python 3.12.14 及本地依赖运行同一个入口，输出到独立目录 `reports/phase04-review/visual/`。又用项目虚拟环境的 Python 3.13.2 复跑。两环境各有 16/16 个基本案例通过，另两项同页共享回归通过、一项曲线裁剪按预期拒绝。两次报告的 19 条案例记录与交付版逐项一致。原 16 个案例在 144 dpi 下编辑区外变化像素均为 0，保存重开核验全部通过。Python 3.12 的全套 pytest 为 101 项通过，视觉套件为 36 项通过，两项 Ruff 检查通过。[独立复跑视觉报告](../reports/phase04-review/visual/index.html)

原矩形裁剪样本的可见区域从 `[140, 140, 260, 260]` pt 移至 `[200, 180, 320, 300]` pt，或缩至 `[170, 170, 230, 230]` pt。两种实际红色掩膜分别有 57,600 和 14,400 个像素，均与独立计算结果逐像素一致。共享图片另做了 10 项独立删除或替换，覆盖原跨页样本、同页同名重复绘制、不同别名引用同一个 xref、跨页共享内容流与资源字典，以及跨页不同别名。10 项非目标图像的位置、像素和摘要保持一致，并通过撤销、重做和保存重开。[裁剪像素核验](../reports/phase04-review/clipping/results.json) · [10 项共享图片核验](../reports/phase04-review/shared/results.json)

原矩阵以外发现三项需要复验的正确性问题。

| 反例 | 独立验收结果 |
|---|---|
| 图片绘制再包一层等价的 `q/Q` | 编辑前渲染与原样本逐像素相等。当前实现只检查最内层 `q/Q`，把外层的专属裁剪当成固定裁剪。图片放置框已经更新，但移动和缩放的可见区域仍为原来的 `[140, 140, 260, 260]` pt。两项均失败，保存重开保留了错误画面。[测量与复现](../reports/phase04-review/nested-clip/results.json) |
| 文字以 `7 Tr` 形成裁剪 | 解析没有识别文字裁剪。移动后应出现的 10,380 个红色像素中只有 928 个落在预期位置，试验仍判为通过，保存后错误画面保留。应在无法安全改写时明确拒绝。[像素证据](../reports/phase04-review/code/text-clip-evidence.json) |
| 删除共享图片时同一 `q/Q` 内有路径构造 | 移除整块时丢失了随后由外部指令填充的非目标矩形。与只删目标图片的正确结果相差 11,200 个像素。视觉检查已经判为失败，应把删除范围限制在经确认的目标操作。[删除范围对照](../reports/phase04-review/shared/path-boundary.json) |

另记录两个覆盖缺口。图片完全移出非专属裁剪区时，从 1,680 个可见红像素降到 0，脚本仍给出无提示的通过结果。同页重复使用字节完全相同的内联图片时，整页字节搜索会把正确保留的另一张图误报为选中图片未删除。[固定裁剪提示复现](../reports/phase04-review/clipping/results.json) · [重复内联图片样本](../reports/phase04-review/code/duplicate-inline.pdf)

**结论。阶段 0.4 通过了原合成矩阵，独立验收暂不通过。** 先修复上述裁剪与删除范围问题，复跑反例和原 16 项后再决定是否进入 0.5。

### 2026-11-25 三项阻断问题修复及复验

专属矩形裁剪的识别沿当前图片的 `q/Q` 祖先查找。选取包含裁剪且只绘制该图片的作用域，在祖先的坐标系中对裁剪及图片应用同一变换。若路径跨过拟变换块的边界，拒绝变换，以保留后续依赖该路径的绘制。共用裁剪仍属于外层。文字裁剪随图形状态跟踪 `Tr`，在文字显示时记录参与裁剪的轮廓，在 `ET` 时生效，随后随 `Q` 恢复。受范围无法安全确认的文字裁剪影响时，在规划阶段拒绝对目标图片的操作。删除仅移除选中的 `Do` 或内联图片绘制指令。

| 上次验收反例 | 修复后结果 |
|---|---|
| 专属裁剪和图片之间多一层 `q/Q` | 移动后可见边界为 `[200, 180, 320, 300]` pt，缩放后为 `[170, 170, 230, 230]` pt。两项的实际像素与独立预期在 MuPDF、Poppler 中均一致。 |
| 图片受 `7 Tr` 文字形状裁剪 | 移动、缩放、删除、替换四项均在修改前拒绝，明确提示「图片受文字裁剪，无法安全编辑」。像素、内容流、资源、对象数和 journal 位置保持一致。 |
| 图片绘制旁的矩形在 `Q` 之后填充 | 只删除选中的图片，矢量矩形、同页另一处图片及其他共享页均保留。与只删目标的独立预期相比，MuPDF 和 Poppler 的两页差异均为 0。 |

三份原反例的七项检查全部符合预期。能编辑的三项均验证了撤销、重做、保存重开及 PDF 语法。[反例数据和对照图](../reports/phase04-fix/counterexamples/index.html)

Python 3.12.14 下原矩阵 **16/16**，区外变化像素均为 0，保存重开逐页核验全部通过。原矩阵、同页共享回归和曲线裁剪安全拒绝共 19 条记录，与上轮独立复跑结果逐项一致。本轮增加 13 项永久回归，包含共享裁剪、模式 4–7、文字模式切换、空串、`Q` 恢复，以及跨作用域矢量路径。pytest **114 项通过**，其中视觉测试 **40 项**，两项 Ruff 检查通过。[原矩阵复跑视觉报告](../reports/phase04-fix/visual/index.html)

三项阻断均已关闭，0.4 技术复验通过。按计划完成实际效果的人工确认后，可安排阶段 0.5。上一轮记录的两处独立限制仍适用，即图片完全移出共享裁剪区时缺少提示，以及重复的相同内联图可能触发检查误报。

## 0.5 撤销试验

2026-11-25 使用项目 `.venv`：Python 3.13.2，PyMuPDF 2.1，MuPDF 1.28.6。工作样本由合成语料的构造方式生成，不覆盖 `tests/corpus/`。五页标识为 `P0-TEXT`、`P1-IMAGE`、`P2-TURN`、`P3-DROP`、`P4-SHIFT`，另有稳定页码 `ID0`–`ID4`。`P4-SHIFT` 带独立 CropBox。插入来源只有 `INS-PAGE`。

文字涂销直接调用 `apply_trial`，图片移动直接调用 0.4 的 `apply_recorded_edit`。这两处都会自己开启 journal 操作。旋转、删页和移页由试验显式包成一个操作。状态用 DisplayList 提取文字，并用 144 dpi 像素逐字节比较，不使用 0.4 的通道容差，也不在验收文档上调用 `tobytes()`。

| 动作 | 原生 journal | 结果 |
|---|---|---|
| 涂销 `P0-TEXT` 并写入「改」 | 兼容，一个撤销步骤 | 原文字消失，邻段 `NEIGHBOR` 坐标不变 |
| 将 `P1-IMAGE` 的图片向右 60 pt、向下 40 pt | 兼容，一个撤销步骤 | `get_image_info()` 的 bbox 与预期一致 |
| 将 `P2-TURN` 旋转 90° | 兼容，一个撤销步骤 | 旋转值为 90，画面宽高对调，MediaBox 仍是竖页 |
| 删除 `P3-DROP` | 兼容，一个撤销步骤 | 页序变为 ID0、ID1、ID2、ID4 |
| 把末页移到最前 | 兼容，一个撤销步骤 | 页数不变，页序变为 ID4、ID0、ID1、ID2 |
| `insert_pdf()` 插入 `INS-PAGE` | 不兼容 | 见下方 |

`insert_pdf()` 的最小复现只含两个空白页和一个开启了 journal 的目标文档。不包在操作里时，PyMuPDF 要求先有 journal 操作。包进 `journal_start_op("插入页面")` 后，MuPDF 1.28.6 抛出 `RuntimeError: code=4: Can't undo/redo during an operation`。失败发生在操作内部，不是保存或重新加载造成的。失败处理后页数不变，前面的五个撤销步骤仍在。

插入因此改用快照。先把 S5 复制到临时 PDF 并重开核对，再在没有 journal 的副本上调用 `insert_pdf()`，得到页序 ID4、ID0、INS-PAGE、ID1、ID2。撤销插入时回到仍停在 S5 的原 journal 文档；重做插入时打开 S6 快照。随后五个原生步骤可以继续撤销到 S0、重做到 S5，再跨回 S6。全部撤销后的文档与原始字节逐页、逐像素一致，并已到撤销边界。全部重做后的 S6 与第一次执行结束时的 S6 一致，并已到重做边界。

另有一条不依赖 journal 的六步快照序列。每步写入临时 PDF、重开核对后再做下一步。从 S6 退回 S0、再进到 S6，每一步都与当时保存的状态一致。

故障注入单独记录，不是六个正式动作之一。它先保存旋转前、后的快照，再在一份副本上旋转后主动抛出「注入故障」。该副本被丢弃。重新打开前快照可回到旋转前，打开后快照可回到旋转后的成功结果。

`tobytes()` 仍不能和后续撤销一起使用。独立副本在旋转完成、位置为 `(1, 1)` 时调用 `tobytes()`，像素和旋转保持 90°。接着 `journal_undo()` 把位置退到 `(0, 1)`，但该页旋转仍是 90°。验收用的工作文档没有执行这一调用。

阶段 0.5 的验收条件满足：五个原生动作可撤销、可重做；不兼容的插入由快照接上，并且能跨过快照边界；整条序列最终与原始字节和 S6 都逐像素一致。

```powershell
.\.venv\Scripts\python.exe -m spikes.run_undo_trials --out reports/phase05/visual
.\.venv\Scripts\ruff.exe check .
.\.venv\Scripts\ruff.exe format --check .
.\.venv\Scripts\pytest.exe -q
.\.venv\Scripts\pytest.exe -m visual -q
```

报告在 `reports/phase05/visual/index.html`，逐项数据在 `reports/phase05/visual/results.json`。本次两项 Ruff 检查通过。pytest **117 passed**，其中 `pytest -m visual` **41 passed**。

### 2026-11-25 独立验收

使用本机 Python 3.12.14 与项目虚拟环境的 Python 3.13.2 分别复跑。两份结果的六个动作、逐步撤销、逐步重做、快照序列和序列化探针均与原交付一致。六次撤销依次匹配 S5 到 S0，六次重做依次匹配 S1 到 S6，每一步的整份文档页序、文字及坐标、页面框和旋转均匹配，144 dpi 每页像素差均为 0。全部撤销时回到 `ID0、ID1、ID2、ID3、ID4`，与原始字节直接打开的文档一致。全部重做时回到 `ID4、ID0、INS-PAGE、ID1、ID2`，与首次 S6 一致。另用独立构造的预期页面，比对首次执行、撤销、重做和磁盘重开的共 93 页次，结果一致。Python 3.12 的 pytest 117 项通过，其中视觉测试 41 项，两项 Ruff 检查通过。[六步复跑视觉报告](../reports/phase05-review/visual/index.html) · [独立逐页对照数据](../reports/phase05-review/oracle/results.json)

`insert_pdf()` 在开启 journal 后确实不兼容。处在已开启的操作中时，MuPDF 1.28.6 抛出 `Can't undo/redo during an operation`。最小复现未序列化文档。单独测到在 journal 文档上未开启具体操作就调用插入，会报 `Can't add a journal fragment absent an operation`，该探针的可见页面保持一致，但 xref 数量增加 1。原交付采用在操作内部尝试并保留原生 S5 的路径。[原生插页复现](../reports/phase05-review/journal/results.json)

交付脚本在混合链路重做最后一步时，读的是首次插页后仍打开的 S6 内存对象。独立复验关闭该对象后，实际从磁盘重开 S5 和 S6，确认两份快照的合成样本页面均能恢复。回到 S5 的原生 journal 后还能逐步撤销到 S0、重做到 S5，再从磁盘加载 S6。另在旋转生效后实际抛出异常，以及让快照写入命中不可写为文件的目录路径，均核对最后的有效快照及页面状态。交付脚本的故障模拟原先只记录了故障标签并丢弃编辑副本。[磁盘重开及故障复验](../reports/phase05-review/snapshot/results.json)

**阻断项是快照的文档级数据丢失。** 将标题、作者、两条书签、页标签和一个附件加到同一合成工作样本，再执行前五步和实际不兼容的插页路径。活的 S5 仍含全部资料。用新空 PDF 的 `insert_pdf()` 生成的前、后磁盘快照均未保留这些资料。两份快照在现有的页序、文字及像素检查中仍通过。项目另要求备份整份文档，因此当前快照还不能用于通过 0.5 验收。[文档信息对照](../reports/phase05-review/document-state/results.json) · [复现脚本](../reports/phase05-review/document-state-probe.py.txt)

阶段 0.5 的页面级撤销、重做通过，完整快照验收未通过。修复后，要用真实的文件重开完成插入的重做，并把原有书签、页标签、元数据和附件纳入前、后状态验收，再进入 0.6。

### 2026-11-25 整文档快照修复及复验

插页回退在原始 PDF 字节打开的一次性副本上重放前五步。该副本与原生 S5 的页面和文档级数据一致后，使用 MuPDF 全量写出整个 PDF。写入完成后重开临时文件比对，再发布快照。原工作文档保留原生 journal 历史。完成插页后写出 S6 并关闭编辑副本。重做插页时重新读取磁盘上的 S6，验证成功后采用它的状态。两份快照均为非增量文件。对带附件的副本使用底层全量写入，避开高层保存调用在启用 journal 时尝试整理附件显示模式的问题。[整文档写入方式独立验证](../reports/phase05-fix/backend/results.json)

原工作样本和带文档级数据的工作样本分别完成六个动作、全部撤销、全部重做。每步的页序、文字及坐标、页面框、旋转和逐页 144 dpi 像素均与预期一致。完整撤销匹配原始字节，完整重做匹配首次插页后的 S6。独立的一整条快照序列也完成六次回退和六次前进，实际抛出异常后可从前快照恢复，成功动作的后快照同样可重新打开。[六步复验报告](../reports/phase05-fix/visual/index.html)

此前发生数据丢失的文档，S5、S6 均从磁盘重开。保存的书签仍指向原来的逻辑页，例如第二个书签在插页后由第 4 页改指第 5 页，仍指向 ID2。同样核验了页标签的规则与显示值、常规和 XMP 元数据，以及附件的名称、描述和解码内容摘要。书签的对象编号和附件的压缩流长度会因完全保存而变化，比较时核对的是目标和内容。独立探针捕获了混合流程在重做步骤中实际读取并重开的 S6 字节。用另外一份文件替换 S6 的回归也确认重做会检测到错误的状态。[独立逐项复验](../reports/phase05-fix/independent/results.json) · [数据保全与磁盘重开的回归测试](../tests/test_undo_trial.py)

Python 3.12.14 与 3.13.2 的试验结果均通过。Python 3.12 下 pytest 119 项通过，其中视觉测试 42 项，两项 Ruff 检查通过。0.5 技术验收通过。当前 `insert_pdf()` 的 journal 兼容性限制及 `tobytes()` 对长期工作文档撤销的影响仍有独立记录。按计划人工确认视觉报告后可安排 0.6。

## 0.6 编辑器一致性试验

下面是 Grok 的原交付记录。后续独立验收发现物理坐标错位，以本节末尾的修复复验结果为准。

2026-11-25 在 Windows 上用 `QT_QPA_PLATFORM=offscreen` 实际创建 `QGraphicsTextItem`。环境是项目 `.venv`：Python 3.13.2，Qt 6.12.0，PySide6 6.12.0，PyMuPDF 2.1，MuPDF 1.28.6。屏幕逻辑 DPI 为 96。

样例没有手动换行，包含中文、英文单词、数字、标点和空格。字号 16 pt，固定行高 24 pt，左对齐，换行规则是 `WrapAtWordBoundaryOrAnywhere`。页面字号按 `72 / 逻辑 DPI` 交给 Qt，因此 16 pt 在 96 DPI 下的 Qt 字号是 12，像素尺寸仍是 16。文档边距为 0，启用设计度量，关闭字距和 `liga`。

字体先做 Noto CFF 规范化，再把族名改成 `FRPDF Trial Noto Sans SC`。同一份字节同时交给 Qt 和 `pymupdf.Font`。SHA-256 是 `fe89d66f78707fd86b1a6fa6638254fbe7aee96fa89b39d69bea18b3fbb4c45e`。样例中的字符都在 cmap 里。`QFontInfo` 报告的族名就是试验字面，并且 `exactMatch` 为真。

Qt 坐标在段落左上角、y 向下，单位是页面 pt。写入前用 `unrotated_display_matrix` 的逆矩阵变到 PDF 用户空间。每行按 Qt 的折行单独写入。保存时在副本上 `subset_fonts(fallback=True)`，再非增量 `save(garbage=3, deflate=True, use_objstms=1)`，然后重开。

行尾不看墨迹边缘。Qt 用 `cursorToX()` 取末个非空白字符之后的位置。PDF 用重开后该字的原点加上同一字体的推进量。相对误差是 `abs(PDF 行尾 x - Qt 行尾 x) / Qt 该行有效排版宽度 × 100%`，比较前不舍入，每一行都必须严格小于 1%。Noto 提取出的部分汉字是兼容区码位，NFKC 之后与写入字符相同，换行文本按这个规则核对。

| 宽度 | 行数 | 最大相对误差 | 所在行 | 结果 |
|---:|---:|---:|---:|---|
| 220 pt | 6 | 0.06445297700234902% | 2 | 通过 |
| 380 pt | 3 | 0.03915040389351223% | 1 | 通过 |

两个宽度的折行不同。全部行都通过。自动化检查里，正常结果通过；把一行行尾人为挪到 2% 或把两行并成一行时，检查会失败。

```powershell
$env:QT_QPA_PLATFORM = "offscreen"
.\.venv\Scripts\python.exe -m spikes.run_editor_trial --out reports/phase06/visual
.\.venv\Scripts\ruff.exe check .
.\.venv\Scripts\ruff.exe format --check .
.\.venv\Scripts\pytest.exe -q
.\.venv\Scripts\pytest.exe -m visual -q
```

报告在 `reports/phase06/visual/index.html`，逐行数值在 `reports/phase06/visual/results.json`。同目录有 Qt 预览图、PDF 渲染图和试验 PDF。本次两项 Ruff 检查通过。pytest **122 passed**，其中 `pytest -m visual` **43 passed**。

### 2026-11-25 独立验收与修复

原交付用较小的横向误差通过了自动检查，但独立读取实际 PDF 后确认文字按上下相反的顺序写在页面下半部。两种宽度的首行在页面左上角坐标中都应位于 y=99.1875 pt，原交付实际为 692.8125 pt。TextWriter 已采用左上角页面坐标，传入坐标前又做了一次反转，实际读取时又按 y 倒序排序，导致原检查没发现错位。[旧报告的实际行序和物理偏移](../reports/phase06-review/acceptance/baseline-check.json)

修复直接用左上角坐标调用 TextWriter。保存重开后按 y 从上到下核验，行尾取实际绘制的最后一个非空白字形的推进框，另外比较行首和基线，坐标容差为 0.05 pt。校验 PDF 实际绘制字体和非空白字形的墨迹，Qt 则核对实际字形使用的字体。文字比较只兼容已知的 CJK 兼容字和 PDF 空格编码，保持全角标点的区别。报告的红线对应 Qt 布局，蓝色刻度对应 PDF 实测位置。位移、不可见文字、全角标点变化和缩放末字的负向案例均得到拒绝。[回归测试](../tests/test_editor_layout.py)

| 宽度 | Qt／PDF 行数 | 行首最大误差 | 基线最大误差 | 行尾最大相对误差 |
|---|---:|---:|---:|---:|
| 220 pt | 6／6 | 0 pt | 0 pt | 0.06445297700234902%（第 2 行） |
| 380 pt | 3／3 | 0 pt | 0 pt | 0.03915040389351223%（第 1 行） |

九行的物理行序和折行逐一匹配，行尾均小于 1%。主报告使用 Python 3.12.14，Qt 和 PySide6 6.12.0，PyMuPDF 2.1，MuPDF 1.28.6。用 Python 3.13.2 复跑，逐条结果一致。另实际创建 144 逻辑 DPI 的 offscreen 屏幕复验。相较于 96 DPI，Qt 的请求字体从 12 pt 变为 8 pt，实际字形仍为 16 像素。两档 DPI 的折行、实际基线及行尾一致，Poppler 渲染输出也逐像素一致。[修复后主报告](../reports/phase06-fix/visual/index.html) · [144 DPI 复验](../reports/phase06-review/qt/full-dpi-144-py312/index.html)

Python 3.12 下 pytest **129 项通过**，其中视觉测试 **44 项**。Ruff 检查与格式检查通过。复验结论为阶段 0.6 技术验收通过。按方案人工确认报告后可安排 0.7。

## 0.7 依赖与打包冒烟

2026-11-25 在 Windows 使用 Python 3.12.14、`pymupdf-lite` 2.1（MuPDF 1.28.6）、PySide6 Essentials 6.12.0 和 PyInstaller 6.22.3。运行时来自本机的 Python 3.12，依赖放在项目内的隔离目录。

### PyMuPDF-lite API

从合成 `table.pdf` 调用 `Page.find_tables()`，提取 3 行 3 列。表头为「品名、数量、单价」，两行数据为「钢笔、2、12.50」和「纸张、10、3.00」。用 openpyxl 3.1.5 写到 XLSX 并重开，9 个单元格一致。

渲染和文字提取、嵌入字体提取及子集化、图片和共享 Form 识别、图片降采样（256 → 64 像素）、插页和页管理、仅删文字的涂销及撤销重做均通过。AES-256 样本拒绝错误密码并以正确密码解锁。活跃 journal 内的 `insert_pdf()` 仍报 `Can't undo/redo during an operation`，沿用 0.5 验证的整文档快照。[API 检查数据](../reports/phase07/pdf-api.json)

### 内置 pdf2docx

内置 Artifex 发布的 pdf2docx 0.5.13 转换源码与 MIT 许可证。使用 `pymupdf` 导入名，由 `Converter(stream=...)` 读取内存 PDF 字节。局部图像渲染在单页副本处理。额外用两页共享 Form 样本验证复杂矢量图转换，转换前后的输入页面像素和内容流一致。常规文字和位图在模拟无 OpenCV 时依然通过。复杂矢量轮廓和需要旋转采样的位图使用 `word-graphics` 可选依赖。[版本、校验和及改动](../src/frpdf/vendor/pdf2docx/VENDOR.md)

### Windows onedir 实测

同一份双页 `shared_image.pdf` 从源码和独立 exe 运行。首页渲染为 816 × 1056 像素，Qt 成功加载到图形场景。用 python-docx 重开输出后验得「第一页的共享图片」和一张内联图片。第二页的独有文字未进入输出。exe 在与源码不同的工作目录里运行，清除 `PYTHONPATH`、`PYTHONHOME` 和外部 Qt 插件路径，并将 `PATH` 限定为 Windows 系统目录。原生 `windows` 和 `offscreen` 的输出与源码渲染逐像素一致，DOCX 内嵌图摘要也一致。另用带圆形矢量图的双页样本验证打包后的 OpenCV 路径，输出含首页文字和一张转换图片。[原生 Windows 实测](../reports/phase07/frozen/results.json) · [离屏实测](../reports/phase07/frozen-offscreen/results.json) · [圆形矢量实测](../reports/phase07/frozen-vector/results.json) · [独立对照数据](../reports/phase07/verification.json)

```powershell
python -m pip install -e ".[dev,phase07,word-graphics]"
$env:PYTHONPATH = (Resolve-Path src).Path
python -m pytest tests/test_phase07_pdf_api.py
python -m spikes.run_package_smoke tests/corpus/synthetic/shared_image.pdf --out reports/phase07/source
python -m PyInstaller --distpath dist/phase07-verified --workpath build/phase07-verified spikes/phase07_smoke.spec
$env:QT_QPA_PLATFORM = "windows"
.\dist\phase07-verified\FRPDF-Phase07-Smoke\FRPDF-Phase07-Smoke.exe tests/corpus/synthetic/shared_image.pdf --out reports/phase07/frozen
```

构建配置排除了本机环境中经可选接口带入的 pandas。最终 onedir 共 385 个文件、350,932,305 字节，包含 MuPDF 的许可和内置 pdf2docx 的 MIT 许可证。包内的 MuPDF DLL 在两个装载路径各保留一份。当前 Qt wheel 随附商业许可引用，公开发行前需补齐实际采用的开源许可文本并核对分发义务。安装器和干净 Windows 环境的验证属于后续发布阶段。[构建日志](../reports/phase07/build-verified.log)

Python 3.12 下 pytest **132 项通过**，其中视觉测试 **45 项**，Ruff 检查和格式检查通过。0.7 技术验收通过，保留 `pymupdf-lite`。按方案完成阶段 0 的人工验收后，进入 M1.1。[首页渲染](../reports/phase07/frozen/first-page.png) · [单页 Word](../reports/phase07/frozen/first-page.docx)
