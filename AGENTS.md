# AGENTS.md — FRPDF

Windows 桌面端免费开源 PDF 编辑器（AGPL-3.0）。完整方案、架构和里程碑见 `docs/PLAN.md`——开始任何任务前先读它；按里程碑顺序开发，不要跳步，不要顺手做任务范围外的事。

## 技术栈
Python 3.12 · PySide6-Essentials · PyMuPDF 2.x（安装 `pymupdf-lite`，代码中 `import pymupdf`，不要用 `fitz`）· pikepdf · fontTools · Pillow · openpyxl · 内置 pdf2docx（`src/frpdf/vendor/pdf2docx/`）· pytest / pytest-qt · ruff · PyInstaller

## 常用命令（PowerShell）
- 建环境：`py -3.12 -m venv .venv; .\.venv\Scripts\Activate.ps1; pip install -e ".[dev]"`
- 下载内置字体：`python scripts/fetch_fonts.py`
- 运行：`python -m frpdf [文件.pdf]`
- 命令行工具：`python -m frpdf cli <merge|split|extract|rotate|compress|to-images|to-word|to-excel> ...`
- 测试：`pytest -q`；视觉回归：`pytest -m visual`（报告在 `reports/visual/index.html`）
- 代码检查：`ruff check .` 和 `ruff format --check .`
- 打包：`pyinstaller packaging/frpdf.spec --noconfirm`
- 无显示器环境（Linux / CI）跑界面测试：设置环境变量 `QT_QPA_PLATFORM=offscreen`

## 架构硬性规则
1. `frpdf.core` 禁止 import PySide6；UI 只能通过 core 的公开 API 修改文档。
2. PyMuPDF 对象不得跨线程使用。耗时任务（合并、拆分、压缩、转换）在子进程（multiprocessing spawn）中执行，经队列回传进度，支持取消。
3. 坐标换算只写在 `core/geometry.py`，其他地方不要手写旋转 / 翻转公式。
4. 每个修改文档的用户动作都包在 `doc.operation(...)`（journal）里，保证可撤销。
5. 文档从内存字节打开。保存 / 导出在副本上执行：`subset_fonts()` → 非增量 `save(garbage=3, deflate=True, use_objstms=1)` 到临时文件 → `os.replace`。禁止增量保存，禁止对工作文档做 garbage 回收。
6. 编辑文字必须用 redaction 真正删除原文字（只删文字，保留图片和矢量图），禁止用白色矩形遮盖。
7. 编辑器预览和写入 PDF 必须使用同一个字体文件和同一份排版坐标。
8. 改写内容流时写入新建的流对象并 `page.set_contents()`，不就地修改可能被多页共享的旧流；不要用 `clean_contents()` 预处理。
9. 不得加入联网请求、遥测、水印、页数限制。
10. 新依赖必须与 AGPL-3.0 兼容，并登记到 `THIRD_PARTY_NOTICES.md`。
11. Windows 专属代码放在 `frpdf/platform/`，并提供降级实现，保证测试能在 Linux 上运行；测试不得依赖系统字体，只用 `assets/fonts` 和 PyMuPDF 内置字体。
12. 安全优先于效果：做不到安全编辑的内容一律判定为只读并提示原因，绝不悄悄改坏文件。难题按 `docs/PLAN.md` 1.5 的限时投入规则处理——连续两个任务无明显进展、或需要大规模工程时，停止深挖，降级并记入已知限制。

## 代码规范
- 所有函数带类型注解；数据模型用 dataclass；core 的公开函数写 docstring。
- 界面文字用中文，并用 `self.tr()` 包裹，便于以后翻译。
- 用 `logging`，不要用 `print`。
- 修 bug 先写能复现的测试。
- 不要提交 `tests/corpus/real/`、`reports/`、`build/`、`dist/`、`.venv/`。

## 每个任务的完成标准
1. 新功能有测试；`ruff check`、`ruff format --check`、`pytest` 全部通过。
2. 涉及文字 / 图片编辑的改动要跑视觉回归，并在汇报中给出报告路径。
3. 更新 `docs/PROGRESS.md`：完成了什么、测试结果、已知问题、下一步建议。
4. 与 `docs/PLAN.md` 冲突或无法实现时，停下来说明原因并给出备选方案，不要擅自改变架构。
