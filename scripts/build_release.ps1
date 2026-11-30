param(
    [string] $Python = 'python',
    [string] $InnoCompiler,
    [string] $OutputDirectory = 'dist/release',
    [string] $Tag,
    [string] $RepositoryUrl
)

$ErrorActionPreference = 'Stop'
$root = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path
$env:PYTHONUTF8 = '1'
$readVersion = @'
import sys
import tomllib

with open(sys.argv[1], 'rb') as file:
    print(tomllib.load(file)['project']['version'])
'@
$version = & $Python -c $readVersion (Join-Path $root 'pyproject.toml')
if ($LASTEXITCODE -ne 0 -or $version -cnotmatch '^\d+\.\d+\.\d+$') {
    throw 'A release requires a three-component version in pyproject.toml.'
}
if ($Tag -and $Tag -cne "v$version") {
    throw "Tag $Tag must match the project version v$version."
}
$checkout = & git -C $root rev-parse --show-toplevel
if ($LASTEXITCODE -ne 0 -or [IO.Path]::GetFullPath($checkout) -ne $root) {
    throw 'Build a release from an FRPDF Git checkout to match the source to the binaries.'
}
$commit = & git -C $root rev-parse --verify HEAD
if ($LASTEXITCODE -ne 0 -or $commit -notmatch '^[a-f0-9]{40,64}$') {
    throw 'Could not identify the source commit.'
}
if ($Tag) {
    $tagCommit = & git -C $root rev-parse --verify "refs/tags/$Tag^{commit}"
    if ($LASTEXITCODE -ne 0 -or $tagCommit -ne $commit) {
        throw "Check out the commit named by $Tag before building."
    }
}
$generated = @(
    '?? assets/fonts/NotoSansSC-Regular.otf'
    '?? assets/fonts/NotoSansSC-Bold.otf'
    '?? assets/fonts/NotoSerifSC-Regular.otf'
    '?? assets/fonts/NotoSerifSC-Bold.otf'
    '?? assets/fonts/OFL.txt'
)
$changes = & git -C $root status --porcelain --untracked-files=all
if ($LASTEXITCODE -ne 0 -or ($changes | Where-Object { $_ -cnotin $generated })) {
    throw 'A release requires a clean source checkout.'
}
$localOnly = & git -C $root ls-tree -r --name-only $commit -- tests/corpus/real/ reports/ build/ dist/ .venv/
if ($LASTEXITCODE -ne 0 -or ($localOnly | Where-Object { $_ -cne 'tests/corpus/real/.gitkeep' })) {
    throw 'Remove local reports, binaries, environments and private corpus files from the release commit.'
}

& $Python (Join-Path $PSScriptRoot 'fetch_fonts.py')
if ($LASTEXITCODE -ne 0) {
    throw 'Could not verify the release fonts and their license.'
}
$sourceLink = $null
if ($RepositoryUrl) {
    $uri = [uri]$RepositoryUrl
    if (-not $uri.IsAbsoluteUri -or $uri.Scheme -ne 'https' -or -not $uri.Host -or
        $uri.UserInfo -or $uri.Query -or $uri.Fragment -or $uri.Segments.Length -lt 3) {
        throw 'RepositoryUrl must be the HTTPS URL of the FRPDF source repository.'
    }
    $sourceLink = $uri.AbsoluteUri.TrimEnd('/') + "/tree/$commit"
}
$dist = (New-Item -ItemType Directory -Path $OutputDirectory -Force).FullName
$savedSource = $env:FRPDF_BUILD_SOURCE_URL
try {
    $env:FRPDF_BUILD_SOURCE_URL = $sourceLink
    & (Join-Path $PSScriptRoot 'package_windows.ps1') -Python $Python `
        -InnoCompiler $InnoCompiler -OutputDirectory $dist
} finally {
    $env:FRPDF_BUILD_SOURCE_URL = $savedSource
}

$source = Join-Path $dist "FRPDF-$version-source.zip"
& git -C $root archive --format=zip "--prefix=FRPDF-$version/" "--output=$source" $commit
if ($LASTEXITCODE -ne 0) {
    throw 'Could not create the matching source archive.'
}
$names = @(
    "FRPDF-$version-windows-x64-setup.exe"
    "FRPDF-$version-windows-x64-portable.zip"
    "FRPDF-$version-source.zip"
)
$hashes = foreach ($name in $names) {
    $hash = Get-FileHash -Algorithm SHA256 -LiteralPath (Join-Path $dist $name)
    '{0}  {1}' -f $hash.Hash.ToLowerInvariant(), $name
}
[IO.File]::WriteAllText(
    (Join-Path $dist 'SHA256SUMS.txt'), ($hashes -join "`n") + "`n", [Text.UTF8Encoding]::new($false)
)
Get-Item -LiteralPath $source,(Join-Path $dist 'SHA256SUMS.txt') | Select-Object FullName, Length
