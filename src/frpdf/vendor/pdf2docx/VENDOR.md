# pdf2docx 上游源码

此目录包含 Artifex pdf2docx 0.5.13 的 Python 转换代码，保留随版本发布的 [MIT 许可证](LICENSE)。源码取自官方 PyPI 发布文件 `pdf2docx-0.5.13-py3-none-any.whl`，其 SHA-256 为 `a293e9e78d89b12a4a43fcefba1346de220681c3daf20b8a7d3e1fce77f0fe97`。[PyPI 发布文件](https://pypi.org/project/pdf2docx/0.5.13/#files) · [GitHub 对应标签](https://github.com/ArtifexSoftware/pdf2docx/releases/tag/v0.5.13)

- 使用 `pymupdf` 模块名，兼容 FRPDF 采用的 PyMuPDF-lite 2.1。
- 移除上游 GUI 和 Fire 命令行入口。库入口为 `frpdf.vendor.pdf2docx.Converter`。
- OpenCV 仅在非轴对齐矢量图轮廓识别和位图旋转采样时加载。这两种转换需要 FRPDF 的 `word-graphics` 可选依赖。
- 导出 DOCX 时将 PDF 的 Helvetica 及 MuPDF 的 Nimbus Sans 名称写为兼容的 Arial，避免 WPS 用无关字体显示。
- 渲染局部图像时，对单页临时副本隐藏内容并渲染，保证输入文档的内容流和共享 Form 不受影响。
