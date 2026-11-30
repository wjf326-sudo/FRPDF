param(
    [string] $Python = 'python',
    [string] $InnoCompiler,
    [string] $OutputDirectory = 'dist',
    [string] $BundleDirectory
)

$ErrorActionPreference = 'Stop'
$root = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path

if (-not $InnoCompiler) {
    $command = Get-Command 'ISCC.exe' -CommandType Application -ErrorAction SilentlyContinue
    if ($command) {
        $InnoCompiler = $command.Source
    } else {
        $InnoCompiler = @(${env:ProgramFiles(x86)}, $env:ProgramFiles) |
            Where-Object { $_ } |
            ForEach-Object { Join-Path $_ 'Inno Setup 6/ISCC.exe' } |
            Where-Object { Test-Path -LiteralPath $_ -PathType Leaf } |
            Select-Object -First 1
    }
}
if (-not $InnoCompiler) {
    throw 'Inno Setup 6.5 or later is required. Pass its ISCC.exe with -InnoCompiler.'
}
$compiler = (Resolve-Path -LiteralPath $InnoCompiler).Path

$readVersion = @'
import sys
import sysconfig
import tomllib

if sysconfig.get_platform() != 'win-amd64':
    sys.exit('Packaging requires x64 Windows Python.')
with open(sys.argv[1], 'rb') as file:
    print(tomllib.load(file)['project']['version'])
'@
$version = & $Python -c $readVersion (Join-Path $root 'pyproject.toml')
if ($LASTEXITCODE -ne 0 -or -not $version) {
    throw 'Could not read the FRPDF version using x64 Windows Python.'
}
$dist = (New-Item -ItemType Directory -Path $OutputDirectory -Force).FullName

if ($BundleDirectory) {
    $bundle = (Resolve-Path -LiteralPath $BundleDirectory).Path
} else {
    $work = Join-Path $root 'build/windows'
    & $Python -m PyInstaller --noconfirm --distpath $dist --workpath $work `
        (Join-Path $root 'packaging/frpdf.spec')
    if ($LASTEXITCODE -ne 0) {
        throw "PyInstaller failed with exit code $LASTEXITCODE."
    }
    $bundle = Join-Path $dist 'FRPDF'
}
if ((Split-Path -Leaf $bundle) -ne 'FRPDF' -or
    -not (Test-Path -LiteralPath (Join-Path $bundle 'FRPDF.exe') -PathType Leaf) -or
    -not (Test-Path -LiteralPath (Join-Path $bundle '_internal') -PathType Container)) {
    throw 'Expected an onedir FRPDF folder with FRPDF.exe and _internal.'
}
$bundlePrefix = $bundle.TrimEnd([char[]]@('\', '/')) + [IO.Path]::DirectorySeparatorChar
if ($dist -eq $bundle -or $dist.StartsWith($bundlePrefix, [StringComparison]::OrdinalIgnoreCase)) {
    throw 'Put the release directory outside the onedir FRPDF folder.'
}

$stem = "FRPDF-$version-windows-x64"
$installer = Join-Path $dist "$stem-setup.exe"
& $compiler "/DBuildDir=$bundle" "/DAppVersion=$version" "/DOutputDir=$dist" `
    (Join-Path $root 'packaging/frpdf.iss')
if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath $installer -PathType Leaf)) {
    throw "Inno Setup could not build $installer."
}

Add-Type -AssemblyName System.IO.Compression.FileSystem
$portable = Join-Path $dist "$stem-portable.zip"
$temporary = Join-Path $dist ('.frpdf-portable-' + [guid]::NewGuid().ToString('N') + '.zip')
try {
    [IO.Compression.ZipFile]::CreateFromDirectory(
        $bundle, $temporary, [IO.Compression.CompressionLevel]::Optimal, $true
    )
    Move-Item -LiteralPath $temporary -Destination $portable -Force
} finally {
    if (Test-Path -LiteralPath $temporary -PathType Leaf) {
        Remove-Item -LiteralPath $temporary
    }
}

Get-Item -LiteralPath $installer, $portable | Select-Object FullName, Length
