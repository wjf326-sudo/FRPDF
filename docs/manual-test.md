# FRPDF Windows 手工验收清单

本清单用于记录每个发行版本的实际验收。请分别在干净的 Windows 10 x64 和 Windows 11 x64 中执行安装、默认应用和卸载测试。可用 Windows 沙盒时使用独立的沙盒实例，否则使用可还原的虚拟机。普通功能测试可以在安装版或便携版上进行，请记录所用版本。

## 记录方式

- 记录 FRPDF 版本、安装包 SHA-256、Windows 版本和内部版本号、显示缩放、测试日期，以及 Word、Excel、WPS、Acrobat 和浏览器的实际版本。
- 每项记为通过、失败或未执行。失败时保留复现步骤、预期和实际结果，以及截图或日志。缺少相应系统或应用时记为未执行。
- 使用合成 PDF 或授权的测试副本。编辑、另存、覆盖和清理测试只操作副本。正常应用日志位于 `%LOCALAPPDATA%\FRPDF\logs`。
- 离屏冒烟、自动安装脚本和手工首屏是不同检查。运行了其中一项时，只记录该项的结果。

## 准备样本

- 阅读和文字用 `tests/corpus/synthetic/zh_en_mixed.pdf`、`two_column.pdf`、`subset_font.pdf`、`text_over_image.pdf`。
- 图片、图形和页面用 `shared_image.pdf`、`clipped_image.pdf`、`inline_image.pdf`、`shared_form_header.pdf`、`cropbox_offset.pdf`、`rotated_90.pdf`，都在同一个合成语料目录。
- 表格转换用 `table.pdf`。扫描页和大文件可先在源码工作目录生成，再把所需文件复制到测试环境。

```powershell
python scripts/benchmark_large_pdf.py --output reports/manual/large --fixtures-only
```

生成的 `text-1000.pdf` 有 1000 页，查找 `Benchmark Needle` 应得到 91 处。`raster-500mb.pdf` 约 499 MB，包含 128 页图像且没有文字层。

如需权限、修复和签名提示样本，可在已安装开发依赖的源码工作目录运行以下命令。

```powershell
@'
from pathlib import Path
from runpy import run_path
import pymupdf

folder = Path('reports/manual/fixtures')
folder.mkdir(parents=True, exist_ok=True)
with pymupdf.open() as pdf:
    pdf.new_page().insert_text((45, 75), 'Editable manual test sample')
    for name, permissions in (
        ('password.pdf', pymupdf.PDF_PERM_PRINT | pymupdf.PDF_PERM_MODIFY | pymupdf.PDF_PERM_COPY),
        ('read-only.pdf', pymupdf.PDF_PERM_PRINT),
    ):
        pdf.save(folder / name, encryption=pymupdf.PDF_ENCRYPT_AES_256,
                 user_pw='frpdf-test', owner_pw='frpdf-test-owner', permissions=permissions)
    data = pdf.tobytes()
    (folder / 'repairable.pdf').write_bytes(data.rsplit(b'startxref', 1)[0] + b'startxref\n1\n%%EOF\n')
fixture = run_path('tests/ui/test_signature_warning.py')['_fixture']
(folder / 'signature-warning.pdf').write_bytes(fixture('signed'))
'@ | python -
```

`signature-warning.pdf` 用于触发签名提示。验证真实数字签名的有效性时，应由测试人员给合成文档签名并保留其原件。

## 安装、关联和卸载

### 隔离环境中的自动检查

从源码工作目录准备 Windows 沙盒配置。把示例路径改为本次实际安装包。

```powershell
./scripts/prepare_windows_sandbox.ps1 -Installer './dist/release/FRPDF-1.0.0-windows-x64-setup.exe'
```

- [ ] 启动返回的 `AutomaticConfig`，即 `FRPDF-installer-check.wsb`。生成目录的 `results/installer-check.json` 应显示自动检查通过。保留输出中的版本、哈希和结果文件。
- [ ] 在另一个干净的沙盒中启动 `ManualConfig`，即 `FRPDF-manual.wsb`。安装程序和两页样本分别位于 `C:\FRPDF-Test\Input\FRPDF-setup.exe` 和 `C:\FRPDF-Test\Input\shared_image.pdf`。需要编辑时先把样本复制到来宾桌面。
- [ ] 若使用 GitHub 托管运行器，可在其中直接运行下列脚本，核对安装注册、启动和卸载清理。使用普通 Windows 虚拟机时，按下一节操作 Windows 设置和资源管理器并记录结果。

```powershell
./scripts/check_installer.ps1 -Installer './dist/release/FRPDF-1.0.0-windows-x64-setup.exe' -Pdf './tests/corpus/synthetic/shared_image.pdf'
```

### Windows 设置和资源管理器

- [ ] 记录安装前 `.pdf` 的默认应用。从资源管理器双击安装包，运行中文安装向导并选择桌面快捷方式。安装完成后，开始菜单和桌面都显示 FRPDF 的正式图标，两处均能启动程序。
- [ ] 先保留原默认应用，双击含空格和中文的本地 PDF 文件名。文件仍由原应用打开，右键「打开方式」应列出 FRPDF。
- [ ] 在另一轮安装中勾选「打开 Windows 默认应用设置以选择 PDF 阅读器」。确认打开的是 Windows 设置。手动在「应用 → 默认应用」中找到 `.pdf` 并选择 FRPDF。关闭设置后，再双击中文 PDF，确认 FRPDF 直接加载该文件且页数正确。[微软默认应用说明](https://support.microsoft.com/zh-cn/windows/apps/change-default-apps-in-windows)
- [ ] 从完整解压的便携包运行 `FRPDF.exe`，打开同一 PDF。程序可以运行，Windows 的默认应用保持原选择。删除便携文件夹之前保留需要的用户资料。
- [ ] 将 `.pdf` 默认应用恢复为测试前选项，再从 Windows 已安装应用卸载 FRPDF。确认安装目录中的程序、开始菜单和桌面快捷方式已移除，「打开方式」中不再列出该安装。测试 PDF 和其他应用的默认关联保留。

## 阅读、编辑和页面

- [ ] 用 `Ctrl+O`、拖放、最近打开各打开测试副本。滚动、页码跳转、`Page Up`、`Page Down`、缩略图跳转均到达期望页面。中英文显示清楚，200% 缩放和适合宽度、适合页面均可切换。
- [ ] 按 `Ctrl+F` 查找中英文。用 `Enter` 和 `Shift+Enter` 切换命中，核对高亮位置。切换到扫描样本后，查找结果应更新到当前文档。
- [ ] 双击文字并使用本机微软拼音输入中文，核对候选、上屏和草稿文本。`Ctrl+Enter` 提交只产生一步撤销，`Ctrl+Z` 还原原文字，`Ctrl+Y` 恢复。另开草稿，按 `Esc` 取消并确认 PDF 无改动。
- [ ] 用 `Alt+双击` 选择一行，设置字号、颜色、粗体、斜体、下划线、删除线、对齐或行距。分别检验选区和整段格式。试用「缩小字号以适应」，新增一个文本框并复核相邻文字和底图位置。
- [ ] 在「编辑」模式移动文字块、拖动左右手柄调整宽度，并删除另一块。逐步撤销和重做。连续改动同页并复核未选文字位置。检查只读段落的悬停理由。
- [ ] 选中 `clipped_image.pdf` 的图片，拖动和缩放，确认其专属裁剪随图移动。检查八个手柄、`Shift` 等比例缩放、方向键微移、属性面板输入位置尺寸、删除和撤销。检查复杂裁剪或不可安全处理的对象能显示原因。
- [ ] 用 `shared_image.pdf` 替换一处共享图片，再另测所有位置替换。前者保留其他位置，后者更新全部确认的位置。分别检查适应、填充、拉伸和导出原图。插入一张图片并撤销，确认周围矢量图形仍在。
- [ ] 在可编辑副本旋转、拖动重排、插入空白页、从另一 PDF 插页、提取和删除。按原操作顺序逐步撤销和重做，核对页序、文字、旋转和可见图形都恢复。删除全部页的动作不可用。
- [ ] 用 `Ctrl+S` 保存测试副本，用 `Ctrl+Shift+S` 另存，再用「导出 PDF」转存。复核输出文件名、页数、修改内容和相邻对象。另存、导出和提取产生的新文件应能独立打开，保留未覆盖的源文件。
- [ ] 分别在 Edge、Chrome、WPS PDF 和 Acrobat Reader 打开同一份导出副本，核对页数、页面文字、图形和书签。记录每个阅读器的结果及修复提示。没有安装的应用记为未执行。
- [ ] 打开密码样本，依次测试错误密码、取消和正确密码 `frpdf-test`。失败或取消时保留原打开文档。分别另存保留加密和移除加密的副本，重新打开核对密码行为。
- [ ] 打开权限受限样本并检查只读提示、文字图片编辑和页操作禁用状态。需要复制文字的转档应遵循该文件的权限。打开修复样本，确认修复提示和阅读结果。
- [ ] 打开签名提示样本，尝试文字编辑、图片操作、页面改动、保存或导出。确认警告的取消分支保留原文件和历史。真实签名测试另用签名合成副本复核输出的签名状态。

## 工具中心和设置

- [ ] 合并时调整文件顺序、每份页码范围和文件名书签。拆分时验证固定页数、自定义范围及书签模式。提取、批量旋转中选择非连续页，验证输出页数、顺序、角度和源文件状态。
- [ ] 运行无损、推荐和强力压缩，检查原件保留及压缩结果。选用一个大样本启动压缩，运行中取消。确认可继续操作阅读器，取消后保留原件和已有文件，输出位置没有半成品。
- [ ] 将旋转和裁剪样本转成 PNG 或 JPG，检查尺寸、图像方向和选页。另测多页 TIFF、纵向长图和提取原始图片。
- [ ] 用 `zh_en_mixed.pdf` 转 Word，在 Word 或 WPS 中核对中英文、文字顺序和选页内容。用 `table.pdf` 转 Excel，核对列、行、数值和单元格。另测无框线和按文本行输出，记录可复现的版面限制。
- [ ] 将默认保存位置设为现有目录，确认另存、导出和工具输出建议位置。修改默认压缩预设，重新打开工具检查预设。切换渲染质量和主题，检查页面坐标、白纸底色和导出结果。退出再启动验证持久化，同时验证设置对话框的取消操作。
- [ ] 按 `F1` 和「帮助 → 用户指南」离线打开帮助。「关于 FRPDF」显示本机应用版本，并能读出项目许可证及第三方声明。记录实际显示的源码地址状态。

## 大文件和可复跑检查

- [ ] 分别打开千页文本 PDF 和约 499 MB 图像 PDF，记录打开到首屏绘制、跳页、连续滚动和查找耗时。换开小 PDF 后记录进程内存。注明系统、硬件、显示缩放、渲染质量和是否使用 Windows 沙盒。
- [ ] 运行离屏基准时把下文作为独立结果记录。该基准使用真实 FRPDF 阅读器和 Qt 离屏绘制，可分别报告 Windows 进程工作集、私有提交量及采样峰值。离屏结果不代替手工观察显示器上的响应。

```powershell
python scripts/benchmark_large_pdf.py --output reports/manual/performance --label manual --runs 3 --edit-save
```

开发复查时可运行 `python -m pytest -m visual`，并保存 `reports/visual` 中生成的图像与差异记录。比较保存或导出结果时，可在源码环境中用 PyMuPDF 重开文件并确认无修复提示，也可用 pikepdf 检查语法。缺少对应的查看器、输入法或虚拟化环境时，请把相关行记为未执行。
