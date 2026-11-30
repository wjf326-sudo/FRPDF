# PDF 转 Word 和 Excel

从欢迎页或「工具」菜单打开工具中心，选择「PDF 转 Word」或「PDF 转 Excel」。添加源 PDF 后，选中文件即可设置它的打开密码和页码范围。页码从 1 开始，可填 `1-3,5,8-`，留空会处理全部页面。

一份 PDF 导出一个 `.docx` 或 `.xlsx`。批量转换将每份结果写到同一个新文件夹，同名文件会自动加编号。转换期间可以继续使用阅读器并随时取消。任务取消或失败时会清理本次暂存文件并保留已有文件。

## 转 Word

普通横排文字和部分表格可以在导出后编辑。多栏、页眉页脚、列表、文本框及旋转文字可能错位、改变阅读顺序或遗漏。没有可转换文字的扫描件会提示原因。混合文档中的扫描页不会识别出可编辑文字。

标准 Windows 构建支持常见文字和表格。某些复杂矢量轮廓或旋转位图需要 OpenCV，遇到这类图形时会提示所缺依赖。源码运行环境可用 `python -m pip install -e ".[word-graphics]"` 安装可选图形依赖。

## 转 Excel

默认从带框线的表格提取单元格，每个表格占一张工作表。可以选择将全部结果放入一张工作表并用空行分隔。转换会尽量还原合并单元格，识别金额、百分比等数值，保留前导零和超过 Excel 数值精度的编号。

「识别无框线表格」是实验选项，用于补充没有检出框线表格的页面。对齐不规则或接近表格的正文可能识别有误。「没有表格时按文本行导出」可把这些页的文字按行写入单列。扫描图片中的文字需要 OCR。

## 命令行

```powershell
python -m frpdf cli to-word input.pdf -o output.docx --pages 1-3,5
python -m frpdf cli to-excel input.pdf -o output.xlsx --single-sheet --text-fallback
python -m frpdf cli to-excel a.pdf b.pdf -o tables --pages 2=1-3 --borderless
```

用 `to-word --help` 或 `to-excel --help` 查看所有选项。多份输入使用形如 `--pages 2=1-3` 的序号为对应文件设置范围。
