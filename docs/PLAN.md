# FRPDF 开发方案

> 本文档与根目录的 `AGENTS.md` 一起交给 Codex。按第 9 节的里程碑顺序开发，每次只做一个任务。
> 最后核对：2026-11（PyMuPDF 2.1 / MuPDF 1.28.6）。

---

## 1. 产品定义

### 1.1 定位
产品名 **FRPDF**。Windows 桌面端 PDF 编辑器 + 工具箱：**完全免费、开源、无水印、无页数限制、无广告、免登录、全程离线**。界面、安装包、开始菜单和 `%LOCALAPPDATA%\FRPDF` 使用这个名字；Python 包名、命令行和仓库目录用小写 `frpdf`。

正式图标采用 G「蓝色双页」。应用界面使用 `assets/icons/frpdf.png`，Windows 可执行文件、安装器、快捷方式和 `.pdf` 文件关联使用多尺寸 `assets/icons/frpdf.ico`。

### 1.2 v1.0 功能范围

| 模块 | 功能 |
|---|---|
| 阅读 | 打开（含密码保护文件）、连续滚动、缩放、缩略图、查找高亮 |
| 文字编辑 | 双击任意段落原地编辑；修改字体 / 字号 / 颜色 / 粗体 / 斜体 / 下划线 / 对齐 / 行距；新增文本框；移动、删除文字块 |
| 图片与图形 | 选中、移动、缩放、删除、替换图片；插入新图片；移动 / 删除矢量图形 |
| 页面管理 | 旋转、删除、拖拽排序、插入空白页、插入其他 PDF 的页面、提取页面 |
| 工具箱 | 合并、拆分、压缩、提取页面、批量旋转 |
| 格式转换 | PDF → Word（.docx）、PDF → Excel（.xlsx）、PDF → 图片（PNG / JPG / TIFF / 长图） |
| 保存 | 保存、另存为 / 导出为 PDF；撤销 / 重做 |

### 1.3 v1.0 明确不做
OCR（扫描件识别）、注释批注、表单填写、数字签名、Office → PDF、竖排 / 旋转文字的编辑、编辑后自动推移后续段落（与 Acrobat 一致：段落变长时文本框向下扩展，可能与下方内容重叠，界面给出提示）。这些放入第 13 节 Backlog。

### 1.4 设计原则
1. **真修改**：编辑文字时从内容流中真正删除原字形（redaction），**禁止用白色矩形遮盖**；保存一律非增量、带垃圾回收，被删内容在文件里不可恢复。
2. **最小破坏**：改一处，不影响同页其他文字、图片、矢量图——用自动化视觉回归测试保证。
3. **所见即所得**：编辑器里的预览与最终写入 PDF 使用同一个字体文件、同一份排版坐标。
4. **隐私**：不联网、无遥测（唯一例外是可选的"检查更新"，默认关闭）。
5. **安全优先于效果**：做不好就只读或提示，绝不悄悄把文件改坏（详见 1.5）。

### 1.5 质量取舍：尽力而为，不做公司级工程
文字编辑和格式转换不可能做到 100%。本项目只投入个人 / 小团队能完成的工作量，取舍如下：

| 级别 | 范围 | 要求 |
|---|---|---|
| 必须做好 | Word / WPS / Office / 浏览器打印导出的横排中英文 PDF（日常最常见的文件）；页面管理、合并、拆分、提取、旋转、压缩、转图片 | 效果接近原文，出问题当缺陷修复 |
| 尽力而为 | LaTeX 论文、多栏与复杂排版、表格密集的文档；PDF → Word、PDF → Excel | 能用即可，做不好的情况写进已知限制 |
| 放弃（v1 只读或不支持） | 扫描件（v1 无 OCR）、竖排 / 旋转文字、Type3 字体、编码缺失的文字、XFA 表单；PDF/A 合规、无障碍标签结构、印刷用 CMYK / 专色在编辑后的精确保持 | 判定为只读并提示原因，或在帮助里说明 |

规则：
1. **安全是底线，效果是尽力**：任何允许执行的编辑都不得误删、漏删或破坏其他内容。做不到安全的情况一律降级为只读，并告诉用户原因。
2. **限时投入**：某个难题连续两个任务仍无明显进展，或明显需要大规模工程（例如自研版面分析模型、重写 PDF → Word 算法），就停止深挖：按上表降级，记入 `docs/PROGRESS.md` 和帮助文档的已知限制，并在汇报中说明。
3. **以真实效果为准**：真实样本的测试以 JF 的 Windows 电脑上的结果为准。Linux 环境（如 Codex 云端）没有宋体、微软雅黑等字体，结果会偏低，不作为判断依据。

---

## 2. 技术选型

| 层 | 选型 | 说明 |
|---|---|---|
| 语言 | Python 3.12（64 位） | PyMuPDF 2.x 要求 ≥ 3.11 |
| UI | PySide6-Essentials（Qt 6.8+，LGPL） | `QGraphicsView` 做页面画布；`QGraphicsTextItem` 自带富文本编辑，适合原地编辑 |
| PDF 引擎 | PyMuPDF 2.1+（代码里 `import pymupdf`，不要用旧名 `fitz`） | 渲染、字符级文本提取、redaction、字体嵌入与子集化、页面操作、压缩、表格识别、journal 撤销 |
| 内容流解析 | pikepdf（qpdf，MPL-2.0） | 可靠地解析 / 重写内容流，用于图片与图形的移动、删除 |
| 字体 | fontTools | 读字体名称、字形覆盖、嵌入许可；拆分 TTC；重命名字体族 |
| PDF → Word | pdf2docx（MIT，以源码形式内置） | 上游已停止维护 → 复制源码到 `src/frpdf/vendor/pdf2docx/`，只修兼容性和崩溃问题，不改进转换算法 |
| PDF → Excel | PyMuPDF `Page.find_tables()` + openpyxl | |
| 图像 | Pillow | |
| 测试 | pytest、pytest-qt、numpy（像素对比） | |
| 代码质量 | ruff（lint + format）、mypy（仅 core） | |
| 打包 | PyInstaller（onedir）+ Inno Setup 6 | GitHub Actions `windows-latest` 自动构建 |

**PyMuPDF 用哪个包**：按 PyPI 元数据，2.x 的 `pymupdf` 包会连带安装 onnxruntime、pymupdf-layout、pymupdf4llm（版面分析 / LLM 功能，本项目用不到，体积很大）。优先使用核心功能相同、没有这些依赖的 **`pymupdf-lite`**。pdf2docx 在 PyPI 上依赖 `PyMuPDF` 这个包名，会和 `pymupdf-lite` 冲突——这也是内置 pdf2docx 源码、而不是 `pip install pdf2docx` 的原因之一。阶段 0 要确认所需 API（尤其 `find_tables()`）在 lite 版可用；不可用时改用完整包。

**许可证（已确定）**：本项目以 **AGPL-3.0 开源发布**，软件本身免费、功能不设限制。PyMuPDF / MuPDF 采用 AGPL-3.0，用它开发的程序须同样开源：发布安装包的同时公开完整源码，"关于"对话框给出源码地址和第三方许可列表。所有新依赖必须与 AGPL-3.0 兼容（pdf2docx 已改为 MIT，可以直接内置）。

**没有选的方案**
- Electron / Tauri + pdf.js：pdf.js 只能渲染不能编辑，仍需后端 PDF 引擎，多一层进程通信。
- C# / .NET：免费的 PDF 库（PDFsharp、PDFium 封装）缺 redaction、文字排版写入和 PDF → Word。
- 只用 PDFium：没有 redaction；整页重新生成内容流（`FPDFPage_GenerateContent`）有丢失内容的风险。

---

## 3. 总体架构

```
UI 层（PySide6）
  MainWindow ─ PageView（QGraphicsView）─ 缩略图面板 ─ 属性面板
  TextBlockEditor ─ 对象选择框 ─ 工具对话框 ─ 子进程任务执行器
        │  只调用 core 的公开 API
core 层（纯 Python，禁止 import Qt）
  document（打开 / 保存 / journal 撤销）   geometry（坐标换算）
  text_model（段落重建）  fonts（字体匹配）  text_edit（文字替换）
  content_stream（内容流解析）  objects（图片 / 图形）  pages（页面操作）
  tools/（merge split extract rotate compress to_images to_word to_excel）
        │
第三方库：PyMuPDF · pikepdf · fontTools · Pillow · openpyxl · pdf2docx（内置）
```

### 3.1 分层规则
- `frpdf.core`：纯 Python，**禁止 import PySide6**；可单独测试，可被 CLI 和子进程调用。
- `frpdf.ui`：只通过 core 的公开 API 修改文档。
- `frpdf.platform`：Windows 专属逻辑（注册表字体、文件关联、单实例），同时提供非 Windows 的降级实现，保证测试能在 Linux（Codex 云端环境）上运行。

### 3.2 运行模型
- PyMuPDF 不支持多线程。交互操作（渲染可见页、应用一次编辑）在主线程执行，单次控制在 200 ms 以内；缩略图用 `QTimer` 分批渲染。
- 合并、拆分、压缩、转换等耗时任务在**子进程**（`multiprocessing`，spawn）中执行 `core.tools` 里的纯函数，进度经 `Queue` 回传，取消用 `Event`（超时再 `terminate()`）。程序入口调用 `multiprocessing.freeze_support()`（PyInstaller 必需）。
- 同一套工具函数也暴露为命令行：`python -m frpdf cli merge a.pdf b.pdf -o out.pdf`，便于测试与批处理。

### 3.3 文档生命周期
- **打开**：把文件整体读入内存，`pymupdf.open(stream=data, filetype="pdf")`，避免 Windows 文件锁导致无法覆盖保存；随后立即 `doc.journal_enable()`。
- **编辑**：每个用户动作包在 `with doc.operation("编辑文字"):` 中（内部调用 `journal_start_op` / `journal_stop_op`）。撤销 / 重做 = `journal_undo()` / `journal_redo()`，之后刷新受影响的页面。
- **保存 / 导出**：在副本上进行，不碰工作文档（对工作文档做 garbage 回收会破坏 journal）：
  ```python
  out = pymupdf.open(stream=doc.tobytes(), filetype="pdf")
  out.subset_fonts()                                  # 中文字体从 10 MB 级裁到几十 KB
  out.save(tmp_path, garbage=3, deflate=True, use_objstms=1)
  os.replace(tmp_path, target_path)                   # 原子替换
  ```
  **禁止增量保存**：增量保存会把被删除的原文字留在文件里。

### 3.4 坐标系（全部集中在 `core/geometry.py`）
- 场景坐标 = 页面显示坐标：单位 pt（1/72 英寸）、左上角为原点、已应用页面旋转。视图缩放 = zoom × 逻辑 DPI / 72；渲染像素图时再乘 `devicePixelRatio`。
- 与 PDF 内容流坐标（左下原点、未旋转）之间的转换统一使用 `page.transformation_matrix`、`page.rotation_matrix`、`page.derotation_matrix`。必须有 rotation = 0/90/180/270 和 CropBox 偏移的测试。
- Qt 字号换算：Qt 按逻辑 DPI（通常 96）把 pt 换成像素，而场景单位是 pt，因此编辑器字体要用 `setPointSizeF(size * 72 / logicalDpiY)`（或等效缩放），否则字会大 1.33 倍。写测试校验。

---

## 4. 核心难点：文字编辑（Codex 必读）

### 4.1 难在哪里
PDF 里没有"段落"，只有一串带坐标的字形绘制指令。字体经常是**子集**（只嵌入了文档用到的字），新输入的字可能根本不在字体里；还有字符编码缺失（复制出来是乱码）、Type3 字体、文字转曲线等情况。

### 4.2 处理流程

**① 提取**：`page.get_text("rawdict", flags=…)` 得到 block → line → span → char（bbox、origin、字体名、字号、颜色、flags）。展开连字（不加 `TEXT_PRESERVE_LIGATURES`），保留空白。同一页复用 `TextPage` 对象提速。渲染模式用 `page.get_texttrace()` 获取（span `type == 3` 为不可见文字）。

**② 段落重建**：以 MuPDF 的 block 为基础做启发式合并 / 拆分：相邻行左边界接近、字号相同、行距 ≤ 1.5 倍行高 → 同一段；行距突变、缩进变化、字号变化 → 分段。推断对齐方式（左 / 中 / 右 / 两端）和基线间距。每个段落有页内稳定 ID。

**③ 判定能否编辑**（不能时给出原因提示）

| 情况 | 处理 |
|---|---|
| 横排文字（`line.dir ≈ (1, 0)`） | 可编辑 |
| 旋转 / 竖排文字 | v1 只读 |
| 大量 U+FFFD 或私用区字符（缺 ToUnicode） | "文字编码缺失，无法编辑" |
| Type3 字体、不可见文字（OCR 隐藏层，Tr = 3） | 只读 |
| 整页图片、无文字层 | "扫描件，暂不支持编辑" |

**④ 进入编辑（UI）**
- 背景：把这一页复制到临时文档（`tmp.insert_pdf(doc, from_page=n, to_page=n)`），对该段落执行 redaction 后渲染，作为编辑时的背景——原文字从画面消失，底色和背景图案保留。
- 前景：在段落位置叠加 `QGraphicsTextItem`，使用与最终写入**同一个字体文件**、同样的字号和颜色、固定行高（= 原基线间距）、宽度（= 段落宽度），填入原文本，光标放在双击位置。
- 让 Qt 排版与 MuPDF 写入一致：`QTextDocument.setUseDesignMetrics(True)`、`setDocumentMargin(0)`；字体 `setHintingPreference(QFont.PreferNoHinting)`、`setKerning(False)`、关闭连字（Qt ≥ 6.7：`setFeature(QFont.Tag("liga"), 0)`）。

**⑤ 提交**
1. 由 Qt 的排版结果生成 `PositionedRun` 列表：遍历 `QTextBlock` → `QTextLine`，基线 y = 行顶 + ascent；每个样式片段的起点 x 用 `QTextLine.cursorToX()` 求；两端对齐的行按单词逐个定位。坐标换算到页面坐标。
2. core 执行 `replace_block(doc, page_no, block, runs)`：
   - **删除原文字**：对原段落每一行生成 redaction 矩形 = 该行字符 bbox 的并集，**纵向收缩到中间约 60%**（MuPDF 会删除 bbox 与矩形有任何重叠的字符，不收缩会误删上下相邻行）。`page.add_redact_annot(rect, fill=False)`，然后
     `page.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_NONE, graphics=pymupdf.PDF_REDACT_LINE_ART_NONE, text=pymupdf.PDF_REDACT_TEXT_REMOVE)`——只删文字，保留图片和矢量图。
   - **共享 Form XObject**：被编辑的文字位于多页共享的 Form XObject（常见于页眉页脚）里时，其他页不得受影响。阶段 0 先验证 MuPDF 的实际行为：已自动处理则无需额外工作；否则为本页复制一份再编辑（copy-on-write）；复制的实现代价过高时，把这类文字判定为只读（原因："多页共享内容"）。
   - **写入新文字**：按（颜色, 斜体）分组，用 `pymupdf.TextWriter.append(pos, text, font=…, fontsize=…)` 在给定基线写入，再 `write_text(page, color=…)`。同一字体文件在整个文档只嵌入一次（缓存字体对象）。下划线、删除线用 `Shape` 画线。
   - **未改动的文字**（移动文字块、同文回写测试）按原字符 origin 逐字 / 逐段定位，保证与原文重合。
   - **校验**：重新提取该区域文字，确认原文字已不存在、新文字存在、相邻段落的文字与位置未变；失败则立即撤销该操作、提示用户，并把该段落判定为只读（原因："自动校验未通过"）。
3. 刷新该页的渲染与文本模型。

**⑥ 字体选择（`core/fonts.py`）**：对每个段落依次尝试，第一个"覆盖全部所需字符且允许嵌入"的候选胜出：
1. 系统中与原字体同名的字体：去掉 `ABCDEF+` 子集前缀，查别名表（`SimSun↔宋体`、`SimHei↔黑体`、`MicrosoftYaHei↔微软雅黑`、`KaiTi_GB2312→楷体`、`FangSong_GB2312→仿宋`、`ArialMT→Arial`、`TimesNewRomanPSMT / Times-Roman→Times New Roman`、`Helvetica→Arial`、`Courier→Courier New` 等），按粗体 / 斜体选字面。
2. PDF 内嵌的原字体（`doc.extract_font(xref)`）：仅当它是 TrueType / OpenType、Qt 和 MuPDF 都能加载、且包含全部字符时使用。
3. 同类替代：按衬线 / 无衬线 / 等宽、中文 / 西文、字重挑系统字体（宋体类→宋体，黑体类→微软雅黑，Times 类→Times New Roman，Arial 类→Arial）。
4. 程序自带的 Noto Sans SC / Noto Serif SC（OFL 许可，保证可嵌入）。
5. 仍缺的字（生僻字、emoji）→ 对这些字符单独回退（把 run 按字切开）。

实现细节：
- 系统字体索引：读注册表 `HKLM\SOFTWARE\Microsoft\Windows NT\CurrentVersion\Fonts` 和 `HKCU\Software\Microsoft\Windows NT\CurrentVersion\Fonts`（用户安装的字体）得到"名称 → 文件"，再用 fontTools 读族名、字重、斜体、`OS/2.fsType`、cmap 覆盖；结果缓存到 `%LOCALAPPDATA%\FRPDF\font-index.json`，按文件修改时间失效。
- 嵌入许可：`fsType` 含 `0x0002`（受限）或 `0x0200`（仅位图）的字体不得嵌入，跳到下一个候选；含 `0x0100`（禁止子集化）的字体尽量不选。
- TTC 字体集（如 `msyh.ttc`、`simsun.ttc`）：用 fontTools 拆出单个字面。
- 保证"同一个文件"：把选定字面的字节用 `QFontDatabase.addApplicationFontFromData()` 加载进 Qt，加载前用 fontTools 把族名改成唯一名称（如 `FRPDF-msyh-0`），避免 Qt 选中同名的其他字体文件；同一份字节交给 `pymupdf.Font(fontbuffer=…)`。
- 属性面板显示实际使用的字体；发生替换时标注"原字体缺字，已替换为 XXX"。
- 没有真粗体 / 斜体字面时：粗体用 `render_mode=2`（填充 + 描边）模拟，斜体用倾斜矩阵模拟。

**⑦ 导出**：`subset_fonts()` 把嵌入的整套字体裁成子集（见 3.3）。

### 4.3 已知限制（写进帮助文档）
- 原字体是子集、且系统里没有同名字体时，编辑后的段落会换成相近字体，外观略有差异（Acrobat 也是如此）。
- 段落变长不会推移下方内容；提供"缩小字号以适应原区域"选项。
- 原文的字间距（Tc）、水平缩放（Tz）等微调在重写后丢失。
- 复杂排版中的段落识别可能不准，可改用 Alt + 双击按单行编辑。
- 文字移动后，原来覆盖在上面的链接、批注不会跟着移动。
- 编辑过的文字按 RGB 颜色写回（印刷用的 CMYK / 专色会变成 RGB），也不会带无障碍标签。

---

## 5. 图片与图形编辑

### 5.1 对象识别（`core/content_stream.py`、`core/objects.py`）
- 用 `page.read_contents()` 取得页面全部内容流的拼接源码（不做清理），用 pikepdf 解析：在一个空的 `pikepdf.new()` 里构造 `pikepdf.Stream(pdf, data)`，调用 `pikepdf.parse_content_stream()`；改完用 `pikepdf.unparse_content_stream()` 序列化。
- **写回**：新建流对象（`doc.get_new_xref()` → `doc.update_object(xref, "<<>>")` → `doc.update_stream(xref, data)`），再 `page.set_contents(xref)`。不就地修改旧流——多页可能共享同一个内容流。不要用 `clean_contents()` 做预处理（历史上出现过改变字形位置的回归）。
- 图片 / Form XObject 的资源名与 xref 的对应关系用 `page.get_images(full=True)` 和 `page.get_xobjects()` 获取。
- 遍历操作符并维护图形状态栈（`q` / `Q` / `cm`），得到每个对象的 CTM 和 bbox：
  - 图片：`Do` 且 XObject 的 Subtype = /Image；内联图片 `BI … ID … EI`。
  - Form XObject：`Do` 且 Subtype = /Form → 作为一个整体对象。
  - 路径：从第一个构造操作符（`m`、`re` 等）到绘制操作符（`S`、`f`、`B`、`n` 等）为一个路径对象。**裁剪路径（`W` / `W*` + `n`）不是可选对象，且绝不能被单独包进 `q…Q`**，否则会改变后续内容的裁剪。
  - 文字（`BT…ET`）不在这里处理。
- 矢量图形分组：一张图表可能有上千条路径，用 `page.cluster_drawings()` 得到的矩形把路径对象聚成"图形组"，作为一个可选对象。
- 默认过滤掉整页大小的背景矩形 / 背景图（设置里可开启）。
- 与 PyMuPDF 的结果交叉核对：图片位置应与 `page.get_image_info(xrefs=True)` 一致，对象顺序可对照 `page.get_bboxlog()`。

### 5.2 操作
- **移动 / 缩放**：设对象所在位置的 CTM 为 C，用户在页面上做的变换为 T，在对象前插入 `q X cm`、对象后插入 `Q`，其中 X = C · T · C⁻¹（PDF 行向量约定；页面显示坐标与 PDF 坐标之间的 y 轴翻转、旋转统一交给 geometry.py）。若图片和一条专门为它设置的裁剪路径位于同一个 `q…Q` 块中，变换作用于整个块（连同裁剪一起移动），否则图片会被裁掉；裁剪不是专属的，则只变换图片，新位置超出裁剪区时提示。
- **删除**：删除对象的操作符（或它专属的整个 `q…Q` 块）；如果某个 XObject 在本页已无引用，从 /Resources 中移除，导出时的 garbage 回收才能真正减小文件。
- **替换图片**：
  - 该图片 xref 全文档只被引用一次 → `page.replace_image(xref, filename=…)`，再按"适应 / 填充 / 拉伸"调整该处 cm 以处理宽高比。
  - 被多处共享（如每页的 logo）→ 询问"仅本页 / 所有页面"。所有页面：`replace_image`；仅本页：插入新图片对象，把本处 `Do` 的资源名指向新图片。
- **插入图片**：`page.insert_image(rect, filename=…)`。
- **导出图片**：`doc.extract_image(xref)` 原样保存（无损）。
- 全部操作在 journal 操作内完成，可撤销。
- v1 不支持：编辑 Form XObject 内部的单个对象（只能整体移动 / 删除）、调整叠放顺序。
- 无法安全处理的对象（例如裁剪结构复杂、解析结果与 `get_image_info()` 对不上）不提供选择，悬停时提示原因。

---

## 6. 工具箱与格式转换

每个工具是 `core/tools/<name>.py` 中的纯函数：`run(spec, progress) -> ToolResult`。`progress` 提供 `update(done, total, message)` 和 `cancelled` 属性。输出先写临时文件再改名；取消或失败时删除半成品。每个工具同时提供 CLI 子命令和 UI 对话框，并支持一次处理多个文件。

| 工具 | 实现要点 |
|---|---|
| 合并 | 多文件拖拽排序，每个文件可指定页码范围；`insert_pdf()`；合并书签（各自 TOC 加页码偏移后 `set_toc()`），可选"用文件名生成一级书签"；加密文件先要密码 |
| 拆分 | 每 N 页 / 自定义范围（`1-3,5,8-`）/ 按一级书签 / 每页一个文件；输出文件名模板 `{name}_{start}-{end}.pdf` |
| 提取页面 | 按范围或缩略图多选 → 合成一个新 PDF，或每页一个文件；可选"提取后从原文档删除" |
| 旋转 | 全部 / 奇数页 / 偶数页 / 指定范围，90° / 180° / 270°；`page.set_rotation()` |
| 压缩 | 预设：无损（`subset_fonts` + `garbage=4` + `deflate` + `use_objstms`）/ 推荐（>150 dpi 的图片降到 150 dpi，JPEG 质量 75）/ 强力（>100 dpi → 96 dpi，质量 60）/ 自定义。图片用 `doc.rewrite_images(dpi_threshold=…, dpi_target=…, quality=…)`；可选 `doc.scrub()` 清除元数据、缩略图、嵌入文件、JavaScript；可选转灰度。显示压缩前后大小，结果比原文件大时保留原文件并提示 |
| PDF → 图片 | PNG / JPG / TIFF（可多页）/ 长图拼接（注意 JPEG 最大 65535 像素高）；DPI 72–600；页码范围；`page.get_pixmap(dpi=…)` + Pillow；另提供"提取 PDF 内的原始图片" |
| PDF → Word | 内置 pdf2docx 的 `Converter`；页码范围；从其日志解析逐页进度；无文字层的扫描件提前警告 |
| PDF → Excel | 每页 `page.find_tables()`（先用线框策略，可选"无框线表格（实验）"）；每个表格一个工作表，或全部放进一个表并用空行分隔；按单元格 bbox 还原合并单元格（`merge_cells`）；`1,234.50`、`12%` 之类转成数值；自动列宽；无表格的页可选"按文本行导出" |

**转换的已知限制**（属于 1.5 的"尽力而为"，写进帮助文档，不投入大规模改进）：版面复杂的文档转 Word 后会错位；页眉页脚、列表、文本框不一定能还原；无框线表格的识别不稳定；扫描件没有文字层，v1 无法转换（需要 OCR）。

---

## 7. 目录结构

```
FRPDF/
├─ AGENTS.md                  # Codex 工作规则
├─ pyproject.toml
├─ LICENSE                    # AGPL-3.0
├─ THIRD_PARTY_NOTICES.md
├─ docs/
│  ├─ PLAN.md                 # 本文档
│  ├─ PROGRESS.md             # Codex 每完成一个任务就更新
│  ├─ spike-report.md         # 阶段 0 产出
│  └─ manual-test.md          # 手工测试清单
├─ src/frpdf/
│  ├─ __main__.py             # 入口：无参数 / 文件参数 → GUI；cli 子命令 → 命令行
│  ├─ app.py                  # QApplication、主题、翻译、单实例
│  ├─ cli.py
│  ├─ core/                   # 纯逻辑，禁止 import Qt
│  │  ├─ document.py          # PdfDocument：打开 / 保存 / journal / 修订号
│  │  ├─ geometry.py          # 所有坐标换算
│  │  ├─ models.py            # 数据类（TextBlock、PositionedRun、PageObject…）
│  │  ├─ text_model.py        # 文本提取、段落重建、可编辑性判定、命中测试
│  │  ├─ fonts.py             # 字体索引 / 匹配 / 回退 / TTC 拆分 / 嵌入许可
│  │  ├─ text_edit.py         # replace_block / add_text / delete_block / move_block
│  │  ├─ content_stream.py    # 基于 pikepdf 的内容流解析与改写
│  │  ├─ objects.py           # 图片 / 图形对象：枚举、变换、删除、替换、插入
│  │  ├─ pages.py             # 旋转 / 删除 / 移动 / 插入 / 提取
│  │  ├─ export.py            # 保存与导出
│  │  └─ tools/               # merge split extract rotate compress to_images to_word to_excel
│  ├─ platform/               # windows.py（注册表、文件关联）+ 通用降级实现
│  ├─ vendor/pdf2docx/        # 内置的 pdf2docx 源码（保留其 LICENSE）
│  └─ ui/
│     ├─ main_window.py
│     ├─ viewer/              # PageView、PageItem、渲染缓存
│     ├─ editing/             # TextBlockEditor、对象选择框、编辑模式
│     ├─ panels/              # 缩略图、属性面板
│     ├─ dialogs/             # 各工具对话框、密码、设置、关于
│     ├─ workers.py           # 子进程任务 + 进度
│     └─ resources/           # 图标、QSS、翻译
├─ assets/fonts/              # Noto Sans SC / Noto Serif SC 静态 OTF（Regular、Bold）
├─ tests/
│  ├─ core/  ui/  tools/  visual/
│  └─ corpus/
│     ├─ synthetic/           # 脚本生成，入库
│     └─ real/                # 真实样本，不入库（.gitignore），缺失时相关测试自动跳过
├─ spikes/                    # 阶段 0 的试验脚本
├─ scripts/                   # make_corpus.py、fetch_fonts.py、build.ps1
└─ packaging/                 # frpdf.spec、installer.iss、图标、版本信息
```

---

## 8. 核心接口草案（Codex 可调整细节，但要保持分层）

```python
# core/models.py
@dataclass
class TextSpan:
    text: str
    font_name: str            # 原始字体名（可能带子集前缀）
    font_xref: int            # 嵌入字体 xref，0 = 未嵌入
    size: float
    color: int                # 0xRRGGBB
    flags: int                # PyMuPDF span flags（粗体 / 斜体 / 衬线 / 等宽）
    origin: Point
    bbox: Rect
    char_origins: list[Point]
    char_bboxes: list[Rect]

@dataclass
class TextBlock:
    id: str                   # 页内稳定 ID
    page_no: int
    bbox: Rect
    lines: list[TextLine]     # TextLine: bbox, dir, spans
    align: Align              # LEFT / CENTER / RIGHT / JUSTIFY
    line_pitch: float         # 基线间距
    editable: bool
    reason: str | None        # 不可编辑的原因

@dataclass
class RunStyle:
    font: FontFace            # 字体字节 / 路径 + 字面索引 + 显示名
    size: float
    color: int
    bold: bool = False
    italic: bool = False
    underline: bool = False
    strike: bool = False

@dataclass
class PositionedRun:          # 已排好版的一段文字，坐标为页面坐标
    text: str
    style: RunStyle
    x: float
    baseline: float

# core/document.py
class PdfDocument:
    @classmethod
    def open(cls, path: Path, password: str | None = None) -> "PdfDocument": ...
    page_count: int
    def page_size(self, page_no: int) -> tuple[float, float]: ...
    def render(self, page_no: int, scale: float, clip: Rect | None = None) -> RenderedImage: ...
    def revision(self, page_no: int) -> int: ...       # 页面被修改后递增，用作渲染缓存键
    def operation(self, name: str) -> ContextManager[None]: ...
    def undo(self) -> None: ...
    def redo(self) -> None: ...
    can_undo: bool
    can_redo: bool
    is_dirty: bool
    def save_as(self, path: Path, options: SaveOptions) -> None: ...

# 其他模块（签名示意）
text_model.extract_blocks(doc, page_no) -> list[TextBlock]
text_model.block_at(doc, page_no, point) -> TextBlock | None
fonts.FontResolver.resolve(style_hint, text) -> list[tuple[str, FontFace]]
text_edit.replace_block(doc, page_no, block, runs: list[PositionedRun]) -> None
text_edit.layout_paragraphs(paragraphs, rect, align, line_pitch) -> list[PositionedRun]  # 无界面排版（测试 / CLI 用）
text_edit.add_text(...) / delete_block(...) / move_block(..., dx, dy)
objects.list_objects(doc, page_no) -> list[PageObject]   # ImageObject / VectorGroup / FormObject
objects.transform(doc, page_no, obj, matrix) / delete(...) / replace_image(..., scope) / insert_image(...)
pages.rotate(doc, pages, angle) / delete(...) / move(...) / insert_blank(...) / insert_from(...) / extract(...)
tools.<name>.run(spec, progress) -> ToolResult
```

---

## 9. 里程碑与任务

难度：★ 简单 → ★★★★★ 最难。**每个任务都要附带测试；每个里程碑结束后由 JF 手工验收，再进入下一个。**

### 阶段 0：技术验证（Spike）★★★
目标：写正式代码之前，用脚本证明最难的部分可行。代码放 `spikes/`，不追求整洁。

- **0.1 测试语料**：`scripts/fetch_fonts.py` 下载 Noto Sans SC / Noto Serif SC 静态 OTF（校验 SHA256，也可手动放入 `assets/fonts/`）。`scripts/make_corpus.py` 用 PyMuPDF 生成合成 PDF（只用 PyMuPDF 内置字体和 `assets/fonts`，不依赖系统字体）：中文宋体 / 黑体段落、中英混排、双栏、图片上叠文字、带裁剪路径的图片、内联图片、多页共享的图片、旋转 90° 的页面、CropBox 偏移的页面、页眉放在多页共享的 Form XObject 中、子集字体（写入后 `subset_fonts()`）、带表格的页面。JF 另外准备 15–30 份真实 PDF 放到 `tests/corpus/real/`（Word / WPS 导出的中文文档、LaTeX 论文、网页打印、PPT 导出、扫描件、报表）。
- **0.2 同文回写试验**（最关键）：对每个文字段落做"内容不变的替换"——redaction 删除后，按原字符坐标、用匹配到的字体重新写入同样的文字。输出 HTML 报告（改前 / 改后 / 差异图），统计差异低于阈值的段落比例，失败按原因归类（缺字、字体不匹配、误删相邻行、漏删、共享 XObject 被波及……）。
- **0.3 改字试验**：把段落改成更长 / 更短 / 中英混排的新文字，验证换行、字体回退、相邻内容未被破坏。
- **0.4 图片移动试验**：在合成语料上完成图片的移动、缩放、删除、替换（含裁剪路径、内联图片、共享图片三种情况），用 `get_image_info()` 和像素对比验证。
- **0.5 撤销试验**：开启 journal 后依次执行 redaction + 写字、改内容流、旋转、删页、移动页、`insert_pdf`；全部撤销后与原文件逐页渲染比对应完全一致，全部重做后与修改后状态一致。记录哪些操作与 journal 不兼容（不兼容的改用"操作前把整份文档存到临时文件"的快照方案）。
- **0.6 编辑器一致性试验**：用 `QT_QPA_PLATFORM=offscreen` 在 `QGraphicsTextItem` 中排一段中英混排文字，按第 4 节的方法写入 PDF，比较每行的换行位置与行尾 x 坐标（误差 < 1%）。
- **0.7 依赖与打包冒烟**：确认 `pymupdf-lite` 下所需 API 可用；内置的 pdf2docx 能在 PyMuPDF 2.x 上转换样例；PyInstaller onedir 打包后的 exe 能打开 PDF、渲染、转一页 Word。

验收：`docs/spike-report.md` 写明每项的结果、数据、问题和结论。同文回写差异达标率：合成语料 100%；真实语料中 1.5 "必须做好"那一类（Word / WPS / 浏览器打印导出的文件）≥ 90%（在 JF 的 Windows 电脑上测）。其他真实样本只统计和归类，不设门槛——修起来代价大的类别直接变成"只读 + 原因"的判定规则。只有"必须做好"那一类明显达不到时，才停下来讨论方案。

### M1：工程骨架 + 阅读器 ★★
- 1.1 `pyproject.toml`（src 布局、依赖、`[dev]` 额外依赖）、ruff 与 pytest 配置、`python -m frpdf` 可启动；GitHub Actions（windows-latest）：lint → test → PyInstaller 打包并上传产物。
- 1.2 `core/document.py`：从内存打开；密码文件（`needs_pass` / `authenticate`）；页数、页面尺寸、渲染、修订号；损坏文件自动修复后提示（`is_repaired`）；作者禁止修改（无 `PDF_PERM_MODIFY`）的文件以只读模式打开并提示。
- 1.3 页面视图：`QGraphicsView` 连续纵向排列，按页面尺寸预先布局占位矩形；只渲染可见页 ±1 页；LRU 像素图缓存，键为（页、缩放、修订号）；高 DPI 清晰；缩放 10%–800%（Ctrl + 滚轮、工具栏、适合宽度 / 适合页面）；页码跳转、键盘翻页。
- 1.4 缩略图面板：`QListView` + 自定义模型，分批渲染，点击跳转。
- 1.5 打开方式：菜单、拖放、命令行参数、最近文件（`QSettings`）。
- 1.6 查找（Ctrl + F）：`page.search_for()`，高亮结果，上一个 / 下一个。
- 1.7 全局异常处理：错误对话框（可复制详情）+ 滚动日志 `%LOCALAPPDATA%\FRPDF\logs\`。

验收：500 页 PDF 首屏显示 < 1.5 s；滚动流畅；滚动全文后内存不持续增长；200% 缩放在高 DPI 屏上文字清晰；CI 产出的 exe 在干净的 Windows（Windows 沙盒）中能运行。

### M2：页面管理 + 撤销重做 + 保存导出 ★★
- 2.1 撤销框架：`doc.operation()` 包装 journal；Ctrl + Z / Ctrl + Y；标题栏显示未保存标记 `*`；有未保存修改时关闭会询问。
- 2.2 页面操作（缩略图多选 + 右键菜单 + 工具栏）：向左 / 向右旋转、删除、拖拽排序、插入空白页、从其他 PDF 插入页面、提取选中页为新 PDF。
- 2.3 保存（Ctrl + S，覆盖原文件）、另存为 / **导出为 PDF**（Ctrl + Shift + S），按 3.3 的流程；选项：压缩、清除元数据；原文件有密码时询问是否保留加密；目标文件被其他程序占用时给出明确提示。

验收：每种页面操作都有单元测试，"操作 → 撤销"后与原状态逐页渲染一致；导出文件能被 Edge / Chrome / WPS / Acrobat Reader 正常打开（自动化部分：pikepdf `Pdf.check()` 无错误，PyMuPDF 重新打开后 `is_repaired == False`）；全程无任何水印。

### M3：工具箱——合并 / 拆分 / 提取 / 旋转 / 压缩 / 转图片 ★★
- 3.1 任务框架：`core/tools/` 通用的 Spec / Progress / ToolResult；子进程执行器（进度、取消、异常回传）；`frpdf cli <tool>` 子命令。
- 3.2 合并　3.3 拆分　3.4 提取页面　3.5 批量旋转　3.6 压缩　3.7 PDF → 图片（均按第 6 节实现）。
- 3.8 工具中心界面：卡片式入口；通用工具对话框（文件列表可拖放 / 增删 / 排序、选项区、输出位置、开始、进度条、取消、完成后"打开所在文件夹"）。

验收：每个工具都有 CLI 测试；压缩 200 MB 文件时界面不卡、可取消、取消后不留半成品；合并后书签页码正确；压缩结果比原文件大时不覆盖。

### M4：格式转换——PDF → Word / Excel ★★
- 4.1 内置 pdf2docx：复制源码到 `vendor/pdf2docx/`（保留 LICENSE，去掉 `fire` 命令行依赖），只修复与 PyMuPDF 2.x 的兼容问题和崩溃，不改进转换算法；查清 opencv 依赖的用途，若只服务于少数功能则改为可选依赖，减小安装包。
- 4.2 PDF → Word：页码范围、进度、取消；扫描件警告。
- 4.3 PDF → Excel：按第 6 节实现。
- 4.4 两个工具接入工具中心。

验收：语料中的简单文档转 Word 后文字顺序正确，能在 Word / WPS 中打开；带框线的表格转 Excel 后单元格内容与预期 CSV 一致；转换在子进程中执行、可取消。

### M5：文字编辑引擎（core，无界面）★★★★★
- 5.1 `text_model`：提取、段落重建、对齐与行距推断、可编辑性判定、`block_at()` 命中测试。
- 5.2 `fonts`：系统字体索引与缓存、别名表、匹配与回退链、TTC 拆分、嵌入许可检查、字体对象缓存。
- 5.3 `text_edit`：`replace_block()`、`add_text()`、`delete_block()`、`move_block()`、无界面排版 `layout_paragraphs()`、共享 Form XObject 的 copy-on-write、编辑后校验。
- 5.4 视觉回归框架 `tests/visual/`：以 144 dpi 渲染改前 / 改后；"编辑区域"（新旧 bbox 并集外扩 2 pt）之外，差值 > 8/255 的像素占比必须 < 0.1%；生成 `reports/visual/index.html` 供人工查看。
- 5.5 开发者命令：`python -m frpdf dev edit-text in.pdf --page 1 --block 3 --text "新内容" -o out.pdf --report`，让 JF 在界面完成前就能用自己的 PDF 试验。

验收分两类：
- **安全要求（对所有允许编辑的段落必须 100% 满足，做不到就判定为只读）**：被编辑段落的原文字无法再被提取到；其他段落的文字和 bbox 不变（误差 0.5 pt）；编辑区域外像素不变；编辑共享页眉中的文字不影响其他页（或该文字已判定为只读）；新文字的每个字符都有字形（无豆腐块）。
- **效果要求（尽力而为）**：插入一段中文后导出文件的体积增量 < 200 KB；同文回写达标率不低于阶段 0。

### M6：文字编辑交互（界面）★★★★
- 6.1 编辑模式开关（工具栏"编辑"）：鼠标悬停时用虚线框标出文字段落和对象；任何模式下双击文字都能直接进入编辑；Alt + 双击只编辑单行。
- 6.2 `TextBlockEditor`（基于 `QGraphicsTextItem`）：按 4.2 ④ 实现背景与前景，双击后 300 ms 内出现；支持中文输入法。
- 6.3 格式工具栏 / 属性面板：字体（系统字体 + "原字体"项）、字号、颜色、粗体、斜体、下划线、删除线、对齐、行距；有选区时作用于选区，否则作用于整段。
- 6.4 提交与取消：点击编辑框外或 Ctrl + Enter 提交，Esc 取消；提交按 4.2 ⑤ 执行；一次提交 = 一个撤销步骤。
- 6.5 新增文本框：点击或拖出矩形后直接输入。
- 6.6 文字块整体操作：选中段落后拖动边框移动、Delete 删除、拖动左右手柄改变宽度（重新换行）。
- 6.7 提示：不可编辑的原因（悬停提示）；含数字签名的文档首次编辑前警告"签名将失效"；段落变长溢出时提示。

验收：pytest-qt 覆盖"双击 → 编辑 → 提交 → 撤销"；提交后的渲染与编辑时的预览每行末端偏差 < 1 pt；同一页连续编辑 20 次无累积错位；微软拼音输入正常；1.5 "必须做好"那一类真实样本的手工清单逐项通过，其余样本的问题记为已知限制。

### M7：图片与图形编辑 ★★★★
- 7.1 `content_stream`：解析、对象切分（CTM 跟踪、q/Q 嵌套、裁剪识别、内联图片、Form XObject）、序列化；用手工构造的内容流做单元测试。
- 7.2 `objects`：按第 5 节实现枚举、移动 / 缩放、删除、替换（单处 / 共享）、插入、导出。
- 7.3 界面：选中框带 8 个手柄；拖动移动、Shift 保持比例；方向键微移（1 pt，Shift 10 pt）；Delete 删除；右键菜单（替换、导出、删除）；属性面板可直接输入 X / Y / 宽 / 高。

验收：移动后 `get_image_info()` 中的 bbox 与预期一致；新旧位置之外的像素不变；删除后导出文件中该图片对象被回收（共享图片除外）；替换时宽高比处理正确；带专属裁剪路径的图片连同裁剪一起移动；全部操作可撤销；无法安全处理的对象不可被选中。

### M8：打磨与发布 v1.0 ★★★
- 8.1 打包：PyInstaller onedir（带字体、图标、Qt 插件；排除用不到的 Qt 模块以减小体积）；Inno Setup 中文安装向导、桌面快捷方式、可选"设为 .pdf 默认打开方式"、卸载；另提供便携版 zip。
- 8.2 "关于"对话框：版本、AGPL 源码地址、第三方许可列表（Qt LGPL、PyMuPDF AGPL、pdf2docx MIT、字体 OFL 等）。
- 8.3 设置：默认保存位置、默认压缩预设、渲染质量、界面主题。
- 8.4 性能与内存：大文件（1000 页、500 MB）剖析与优化。
- 8.5 发布流程：打 tag → GitHub Actions 构建安装包 → 发布到 GitHub Releases。可申请 SignPath（对开源项目免费）做代码签名，减少 SmartScreen 警告。
- 8.6 `docs/manual-test.md` 手工测试清单与用户帮助（含 4.3 的已知限制）。

验收：在干净的 Windows 10 / 11（Windows 沙盒）上安装、按手工清单全部通过、卸载干净。

---

## 10. 测试策略
- **单元测试**：core 的每个模块。
- **语料测试**：`tests/corpus/synthetic` 必跑；`tests/corpus/real` 存在时才跑（真实文件可能涉及隐私，不入库），且以 JF 的 Windows 电脑上的结果为准（见 1.5）。
- **视觉回归**：见 M5.4；所有文字与图片编辑类测试都必须使用。
- **界面测试**：pytest-qt + `QT_QPA_PLATFORM=offscreen`，覆盖关键交互的冒烟测试。
- **性能基准**：打开、渲染、提交编辑的耗时，标记为 `slow`，CI 夜间运行。
- **手工验收**：每个里程碑结束时按 `docs/manual-test.md` 执行。

---

## 11. 风险与对策

| 风险 | 影响 | 对策 |
|---|---|---|
| 子集字体缺字 | 编辑后字体与原文不同 | 4.2 ⑥ 的匹配链；界面明确提示 |
| 段落识别不准 | 双击选中的范围不对 | 启发式 + Alt + 双击编辑单行 + 可拖动调整宽度 |
| redaction 误删 / 漏删 | 内容损坏 | 收缩矩形 + 编辑后校验 + 视觉回归 |
| 预览与结果不一致 | 体验差 | 同一字体文件；关闭 hinting / 字距 / 连字；用 Qt 的排版坐标写入 |
| pdf2docx 已停更 | 与新版 PyMuPDF 不兼容 | 内置源码，只修兼容性和崩溃；转换质量按现状接受 |
| 难题拖慢整体进度 | 迟迟发布不了 | 1.5 的限时投入与降级规则 |
| Linux 环境缺 Windows 字体 | 测试结果与用户实际体验不符 | 真实样本在 JF 的 Windows 电脑上测 |
| PyMuPDF 2.x 很新（2026-10 发布） | 可能有回归 | 锁定小版本；升级前跑全量回归 |
| PyMuPDF 不支持多线程 | 界面卡顿 | 子进程 + 分批渲染 |
| 杀毒误报 / SmartScreen 警告 | 用户不敢安装 | onedir 打包；代码签名；向微软提交误报申诉 |
| AGPL 合规 | 法律风险 | 公开源码；"关于"中列出许可 |
| 加密 / 权限受限的 PDF | 法律与伦理 | 需要打开密码时提示输入；作者禁止修改的文件只读打开 |
| 带数字签名的 PDF | 编辑后签名失效 | 首次编辑前警告 |
| 名称相近 | PHP 库 FPDF，以及 2000 年公有领域工具 PDFmus 里的命令行程序 FRPDF | 产品名定为 FRPDF；Python 包、仓库和安装包使用 frpdf |

---

## 12. 如何交给 Codex

**准备**
1. 安装 Python 3.12（64 位，python.org 安装包）和 Git。
2. 在 `D:\FRPDF` 执行 `git init`，提交 `AGENTS.md` 和 `docs/PLAN.md`。用 Codex CLI / IDE 插件可直接在本地目录工作；用 Codex 云端则先推到 GitHub，并在环境的 setup 脚本里执行 `pip install -e ".[dev]"` 和 `python scripts/fetch_fonts.py`。
3. 准备真实样本 PDF，放到 `tests/corpus/real/`。

**节奏**：一次只给一个任务（或同一里程碑里 2–3 个相关的小任务）→ Codex 跑通测试 → JF 运行程序看效果 → 提交 → 下一个任务。阶段 0 和 M5–M7 必须由 JF 查看 HTML 报告和实际效果，不能只看测试是否通过。

**提示词模板**
```
请先阅读 AGENTS.md 和 docs/PLAN.md。
本次只完成：M1 的任务 1.1 和 1.2（以 PLAN.md 中的描述和验收标准为准）。
要求：
1. 先列出实现计划和要改动的文件，再开始编码；
2. 为新功能编写测试，运行 ruff check、ruff format --check、pytest，全部通过；
3. 完成后更新 docs/PROGRESS.md（完成内容、测试结果、已知问题、下一步建议）；
4. 不要实现本任务范围之外的功能；遇到与 PLAN.md 冲突或做不到的地方，停下来说明原因和备选方案。
```

**建议的任务切分顺序**
0.1 → 0.2 + 0.3 → 0.4 → 0.5 → 0.6 + 0.7 → 1.1 + 1.2 → 1.3 + 1.4 → 1.5–1.7 → 2.1 → 2.2 → 2.3 → 3.1 → 3.2–3.5 → 3.6 → 3.7 → 3.8 → 4.1 → 4.2 → 4.3 + 4.4 → 5.1 → 5.2 → 5.3 → 5.4 + 5.5 → 6.1 + 6.2 → 6.3 + 6.4 → 6.5–6.7 → 7.1 → 7.2 → 7.3 → 8.x

---

## 13. 后续版本（Backlog）
- OCR：RapidOCR（PyMuPDF 官方推荐，ONNX 模型，无需安装 Tesseract）→ 扫描件转为可搜索 / 可编辑
- 全文查找替换（复用文字编辑引擎）
- 注释：高亮、下划线、便签、手绘、形状；表单填写；签名图章
- 图片 → PDF；Word / Excel / PPT → PDF（调用本机已安装的 Office / WPS，或 LibreOffice）
- 加密 / 解密、水印、页眉页脚、页码、书签编辑
- 自动保存与崩溃恢复（可利用 journal 与 `save_snapshot()`）
- 编辑 Form XObject 内部对象（复制一份到本页再递归编辑）、竖排文字编辑、调整叠放顺序
- 多标签页、深色模式、英文界面
- 改进 PDF → Word 转换质量（工作量大，视社区贡献而定）
