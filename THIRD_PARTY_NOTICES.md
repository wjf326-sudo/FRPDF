# 第三方声明

本文件登记当前已经用到的第三方组件。后续里程碑新增依赖时继续补在这里。

## Noto Sans CJK / Noto Serif CJK

- 许可证：SIL Open Font License 1.1（全文见 `assets/fonts/OFL.txt`）
- 来源：<https://github.com/notofonts/noto-cjk>
- 用途：程序自带的可嵌入中文字体。只用静态区域子集 OTF 的 Regular 与 Bold。
- Noto Sans SC 2.004，压缩包 `18_NotoSansSC.zip`
  - `NotoSansSC-Regular.otf`：`faa6c9df652116dde789d351359f3d7e5d2285a2b2a1f04a2d7244df706d5ea9`
  - `NotoSansSC-Bold.otf`：`c6cb5a93abaa9edc8ee7463b7ebb7f42d618d40e6ed2f7a5371c97b0b64767c0`
- Noto Serif SC 2.003，压缩包 `14_NotoSerifSC.zip`
  - `NotoSerifSC-Regular.otf`：`e8f396decc1f0963a016a989c3d8852e863d1350996f573860a80767c83a1cd3`
  - `NotoSerifSC-Bold.otf`：`24693d48bdb9152f0a06b02af625638a1097abd6de4010ebba027f6e82710527`

## PyMuPDF / MuPDF

- 许可证：AGPL-3.0
- 本阶段使用的发行包是 `pymupdf-lite`（没有 onnxruntime、pymupdf-layout、pymupdf4llm）
- 代码中的导入名是 `pymupdf`
- 上游源码：[PyMuPDF](https://github.com/pymupdf/PyMuPDF) · [MuPDF](https://github.com/ArtifexSoftware/mupdf)。发行目录附带 AGPL-3.0 正文及 Python 包的原始发行元数据。

## pikepdf / qpdf

- pikepdf 许可证为 MPL-2.0。pikepdf 安装包附带的 qpdf 许可证为 Apache-2.0。
- 用途：校验合成样本的内容流和对象引用

## fontTools

- 许可证：MIT
- 用途：`Document.subset_fonts(fallback=True)`。MuPDF 自带的子集化对这批 CFF OTF 会报错，回退路径由 fontTools 完成

## Pillow

- Pillow 13.0.0 的许可证标识为 MIT-CMU。完整许可随发行包提供。
- 阶段 0.2 和 0.3 使用 Pillow 比较页面像素并生成本地差异图。

## PySide6 / Qt

- PySide6-Essentials 与 Shiboken6 的许可证是 LGPL-3.0。Qt 本身按 LGPL-3.0 使用。
- 阶段 0.6 用 `QGraphicsTextItem` 做离屏排版，核对编辑器预览和写入 PDF 的换行。
- 发行包是 `PySide6-Essentials`，不包含 Qt 的附加模块。
- Windows 构建以动态库提供 Qt。LGPL-3.0 和其引用的 GPL-3.0 全文见 `packaging/licenses/`，打包后见 `_internal/licenses/qt/`。[Qt 许可与第三方组件](https://doc.qt.io/qt-6/licensing.html) · [Qt Base 源码](https://code.qt.io/cgit/qt/qtbase.git) · [PySide6 和 Shiboken 源码](https://code.qt.io/cgit/pyside/pyside-setup.git/)

## 开发与构建工具

| 工具 | 许可证 | 用途 |
|---|---|---|
| pytest | MIT | 运行自动化测试 |
| pytest-qt | MIT | PySide6 界面测试 |
| Ruff | MIT | 检查代码和格式 |
| setuptools | MIT | 提供 Python 包的构建后端 |
| PyInstaller | GPL-2.0-or-later，带交付引导程序例外 | Windows onedir 应用构建 |
| pyinstaller-hooks-contrib | Apache-2.0 | 分析并收集 Python 原生模块 |
| altgraph、pefile | MIT | PyInstaller 分析依赖 |
| pywin32-ctypes | BSD-3-Clause | PyInstaller Windows 构建依赖 |
| packaging | Apache-2.0 或 BSD-2-Clause | 上述构建和运行依赖的版本处理 |
| Inno Setup 6.7.4 | Inno Setup License | Windows 安装器编译及安装引导程序 |
| Inno Setup 简体中文翻译 | MIT | 中文安装向导和卸载组件 |

安装器使用 Inno Setup 6.7.4 标签中的简体中文翻译。完整许可随 `packaging/licenses/Inno-Setup.txt` 和 `packaging/ChineseSimplified.LICENSE.txt` 提供，打包后见 `_internal/licenses/inno-setup/`。[Inno Setup 源码和许可](https://github.com/jrsoftware/issrc/tree/is-6_7_4) · [简体中文翻译来源](https://github.com/kira-96/Inno-Setup-Chinese-Simplified-Translation)

## PDF 转 Word 与 Excel

| 组件 | 许可证 | 用途 |
|---|---|---|
| pdf2docx 0.5.13 | MIT | 以源码内置，许可证在 `src/frpdf/vendor/pdf2docx/LICENSE` |
| python-docx | MIT | 编写 DOCX |
| lxml | BSD-3-Clause | DOCX XML 读写，随 wheel 提供 libxml2 等第三方许可 |
| NumPy | BSD-3-Clause | pdf2docx 使用的数组及图像处理，其他随 wheel 附带的许可见其许可文件 |
| OpenCV Headless | Apache-2.0 | 可选的复杂矢量轮廓与旋转位图处理，其他随 wheel 附带的许可见 `LICENSE-3RD-PARTY.txt` |
| openpyxl、et-xmlfile | MIT | 编写和校验 XLSX |
| typing_extensions | PSF-2.0 | python-docx 等依赖的类型辅助 |

pdf2docx 源码来自 [Artifex 的 MIT 版本](https://github.com/ArtifexSoftware/pdf2docx)。标准构建随附运行依赖的许可文件和内置 pdf2docx 的许可证。OpenCV 可通过源码运行环境的 `word-graphics` 额外依赖安装。
