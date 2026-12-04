# FRPDF 构建与发布

发布版本由 `pyproject.toml` 决定。`v1.0.0` 对应 `1.0.0`，标签所指的 Git 提交提供同版本的源代码压缩包。

## 构建与演练

在 Windows x64 上准备 Python 3.12、Git 和 Inno Setup 6.7.4。提交待构建的代码，在检出的项目根目录运行以下命令。

```powershell
python -m pip install -e ".[dev,build]"
./scripts/build_release.ps1 -OutputDirectory dist/release -InnoCompiler 'C:/path/to/ISCC.exe'
```

构建脚本校验字体和源码提交，生成安装包、便携 ZIP、源码 ZIP 及 `SHA256SUMS.txt`。临时报告、个人 PDF 语料、构建产物和开发环境留在发布源码之外。发布脚本会检查禁止入库的目录。用以下命令启动可重复的大文件基准，生成的 PDF 留在报告目录。

```powershell
$env:FRPDF_RUN_PERF = '1'
New-Item -ItemType Directory -Force -Path reports/nightly-perf | Out-Null
python -m pytest -m slow -s --basetemp=reports/nightly-perf/pytest
```

GitHub Actions 的 **Windows release** 可手动触发构建演练并下载产物。公开仓库的构建将当前提交的 HTTPS 源码地址写入「关于」。安装与卸载冒烟在独立 runner 执行。发版前还应在干净的 Windows 10 和 11 上完成手工验收。

## 发布

在实际的 FRPDF 公开仓库完成[手工验收](manual-test.md)后，用待发布提交创建并推送版本标签。

```powershell
git tag -a v1.0.0 -m 'FRPDF 1.0.0'
git push origin refs/tags/v1.0.0
```

新标签触发 Windows 构建。测试、打包和校验通过后，发布任务会重新核对公开仓库、远程标签提交及 SHA-256，再将四个文件发布到 GitHub Releases。代码签名是独立步骤。使用签名服务时，应在生成发布校验清单前完成签名。
