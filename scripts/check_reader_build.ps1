param(
    [Parameter(Mandatory = $true)] [string] $Exe,
    [string] $Pdf = 'tests/corpus/synthetic/shared_image.pdf',
    [string] $OutputDirectory = 'reports/m1'
)

$ErrorActionPreference = 'Stop'
$executable = (Resolve-Path -LiteralPath $Exe).Path
$sample = (Resolve-Path -LiteralPath $Pdf).Path
$outputRoot = (New-Item -ItemType Directory -Path $OutputDirectory -Force).FullName
$runRoot = (New-Item -ItemType Directory -Path (Join-Path $outputRoot ([guid]::NewGuid().ToString('N')))).FullName
$workingDir = (New-Item -ItemType Directory -Path (Join-Path $runRoot 'cwd')).FullName
$localData = (New-Item -ItemType Directory -Path (Join-Path $runRoot 'local-data')).FullName
$logFile = Join-Path $localData 'FRPDF/logs/frpdf.log'
$sampleName = [System.IO.Path]::GetFileName($sample)

$removedVars = @('PYTHONPATH', 'PYTHONHOME', 'PYTHONUSERBASE', 'QT_PLUGIN_PATH', 'QT_QPA_PLATFORM_PLUGIN_PATH')
$changedVars = @('PATH', 'LOCALAPPDATA', 'QT_QPA_PLATFORM') + $removedVars
$saved = @{}
foreach ($name in $changedVars) {
    $saved[$name] = [Environment]::GetEnvironmentVariable($name, 'Process')
}

$process = $null
try {
    foreach ($name in $removedVars) {
        [Environment]::SetEnvironmentVariable($name, $null, 'Process')
    }
    $env:PATH = "$env:SystemRoot\System32;$env:SystemRoot"
    $env:LOCALAPPDATA = $localData
    $env:QT_QPA_PLATFORM = 'offscreen'
    $argument = '"' + $sample + '"'
    $timer = [System.Diagnostics.Stopwatch]::StartNew()
    $process = Start-Process -FilePath $executable -ArgumentList $argument `
        -WorkingDirectory $workingDir -WindowStyle Hidden -PassThru
    $didOpen = $false
    while ($timer.Elapsed.TotalSeconds -lt 15) {
        $process.Refresh()
        if ($process.HasExited) {
            throw "FRPDF exited before opening the fixture (code $($process.ExitCode))"
        }
        if (Test-Path -LiteralPath $logFile) {
            $log = Get-Content -LiteralPath $logFile -Raw -Encoding UTF8
            if ($log -match '已打开 PDF' -and $log.Contains($sampleName)) {
                $didOpen = $true
                break
            }
        }
        Start-Sleep -Milliseconds 75
    }
    if (-not $didOpen) {
        throw "FRPDF did not open the fixture within 15 seconds. Log: $logFile"
    }
    $module = $process.Modules | Where-Object ModuleName -eq 'qoffscreen.dll' | Select-Object -First 1
    $internalDirectory = Join-Path ([System.IO.Path]::GetDirectoryName($executable)) '_internal'
    if ($null -eq $module -or -not $module.FileName.StartsWith(
        $internalDirectory + [System.IO.Path]::DirectorySeparatorChar,
        [StringComparison]::OrdinalIgnoreCase
    )) {
        throw 'FRPDF did not load its bundled Qt platform plugin'
    }
    $result = [ordered]@{
        passed = $true
        executable = $executable
        inputName = $sampleName
        elapsedMs = [math]::Round($timer.Elapsed.TotalMilliseconds, 2)
        qtPlatform = $module.FileName
        logFile = $logFile
    }
    $reportPath = Join-Path $outputRoot 'reader-build.json'
    $result | ConvertTo-Json | Set-Content -LiteralPath $reportPath -Encoding UTF8
    Get-Content -LiteralPath $reportPath
} finally {
    if ($null -ne $process) {
        $process.Refresh()
        if (-not $process.HasExited) {
            $process.Kill()
        }
        $process.Dispose()
    }
    foreach ($name in $changedVars) {
        [Environment]::SetEnvironmentVariable($name, $saved[$name], 'Process')
    }
}
