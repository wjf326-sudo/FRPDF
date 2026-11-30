# FRPDF

FRPDF 是面向 Windows 的免费开源 PDF 阅读器和编辑器。它可编辑文字、图片和图形，管理页面，并在本机完成合并、拆分、压缩及 Word、Excel 和图片转换。

## 使用

运行 Windows x64 安装包，或完整解压便携 ZIP 后运行 `FRPDF.exe`。如果要用 FRPDF 双击打开 PDF，可在 Windows 的默认应用设置中为 `.pdf` 选择 FRPDF。

在应用中按 `F1` 可离线打开[用户指南](docs/user-guide.md)。开发和发行验收见 [Windows 手工验收清单](docs/manual-test.md)。

## 从源码运行

在安装了 Python 3.12 的 Windows 工作目录执行以下命令。

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev,build]"
.\.venv\Scripts\python.exe scripts/fetch_fonts.py
.\.venv\Scripts\python.exe -m frpdf
```

可把 PDF 路径作为第一个参数传入。批处理入口可查看 `python -m frpdf cli --help`。

## 许可证

FRPDF 采用 [AGPL-3.0](LICENSE)。外部组件及字体的许可见[第三方声明](THIRD_PARTY_NOTICES.md)。
