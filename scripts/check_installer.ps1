# Run only inside Windows Sandbox or a disposable GitHub-hosted Windows runner.
param(
    [Parameter(Mandatory = $true)] [string] $Installer,
    [string] $Pdf = (Join-Path $PSScriptRoot '../tests/corpus/synthetic/shared_image.pdf'),
    [string] $OutputDirectory = (Join-Path $PSScriptRoot '../reports/m8/installer')
)

$ErrorActionPreference = 'Stop'

function Read-RegistryValue {
    param([Microsoft.Win32.RegistryKey] $Hive, [string] $Path, [string] $Name)
    $key = $Hive.OpenSubKey($Path)
    if ($null -eq $key) { return }
    try {
        if ($key.GetValueNames() -contains $Name) {
            [pscustomobject]@{
                kind = $key.GetValueKind($Name).ToString()
                data = $key.GetValue($Name, $null, [Microsoft.Win32.RegistryValueOptions]::DoNotExpandEnvironmentNames)
            }
        }
    } finally {
        $key.Dispose()
    }
}

function Read-RegistryTree {
    param([Microsoft.Win32.RegistryKey] $Hive, [string] $Path)
    $key = $Hive.OpenSubKey($Path)
    if ($null -eq $key) { return }
    try {
        $state = [ordered]@{}
        foreach ($name in ($key.GetValueNames() | Sort-Object)) {
            $state["value:$name"] = Read-RegistryValue $Hive $Path $name
        }
        foreach ($name in ($key.GetSubKeyNames() | Sort-Object)) {
            $state["key:$name"] = Read-RegistryTree $Hive "$Path\$name"
        }
        $state
    } finally {
        $key.Dispose()
    }
}

function Get-PdfDefaults {
    $explorer = 'Software\Microsoft\Windows\CurrentVersion\Explorer\FileExts\.pdf'
    [ordered]@{
        userChoice = Read-RegistryTree ([Microsoft.Win32.Registry]::CurrentUser) "$explorer\UserChoice"
        userChoiceLatest = Read-RegistryTree ([Microsoft.Win32.Registry]::CurrentUser) "$explorer\UserChoiceLatest"
        userDefault = Read-RegistryValue ([Microsoft.Win32.Registry]::CurrentUser) 'Software\Classes\.pdf' ''
        machineDefault = Read-RegistryValue ([Microsoft.Win32.Registry]::LocalMachine) 'Software\Classes\.pdf' ''
    } | ConvertTo-Json -Depth 20 -Compress
}

function Test-RegistryKey {
    param([Microsoft.Win32.RegistryKey] $Hive, [string] $Path)
    $key = $Hive.OpenSubKey($Path)
    if ($null -eq $key) { return $false }
    $key.Dispose()
    return $true
}

function Get-FrpdfFootprints {
    foreach ($path in @($installPath, $startShortcut, $desktopShortcut)) {
        if (Test-Path -LiteralPath $path) { $path }
    }
    foreach ($hive in @($userHive, $machineHive)) {
        foreach ($key in @($capabilities, $progIdKey, $application, $uninstallKey)) {
            if (Test-RegistryKey $hive $key) { "$($hive.Name)\$key" }
        }
        if ($null -ne (Read-RegistryValue $hive $registered 'FRPDF')) {
            "$($hive.Name)\$registered => FRPDF"
        }
        if ($null -ne (Read-RegistryValue $hive $openWith $progId)) {
            "$($hive.Name)\$openWith => $progId"
        }
    }
    $legacyMachineUninstall = 'Software\WOW6432Node\' + $uninstallKey.Substring('Software\'.Length)
    if (Test-RegistryKey $machineHive $legacyMachineUninstall) {
        "$($machineHive.Name)\$legacyMachineUninstall"
    }
}

function Assert-RegistryString {
    param([string] $Path, [string] $Name, [string] $Expected)
    $entry = Read-RegistryValue $userHive $Path $Name
    if ($null -eq $entry -or $entry.kind -ne 'String' -or $entry.data -ne $Expected) {
        throw "Unexpected per-user registry value: $Path => $Name"
    }
}

function Assert-Shortcut {
    param([string] $Path, [string] $Executable, [string] $WorkingDirectory)
    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) { throw "Shortcut is missing: $Path" }
    $shell = New-Object -ComObject WScript.Shell
    try {
        $shortcut = $shell.CreateShortcut($Path)
        try {
            if ($shortcut.TargetPath -ne $Executable -or $shortcut.WorkingDirectory -ne $WorkingDirectory -or $shortcut.Arguments) {
                throw "Unexpected shortcut target or arguments: $Path"
            }
        } finally {
            [void][Runtime.InteropServices.Marshal]::FinalReleaseComObject($shortcut)
        }
    } finally {
        [void][Runtime.InteropServices.Marshal]::FinalReleaseComObject($shell)
    }
}

function Invoke-Inno {
    param([string] $Path, [string] $Log, [string[]] $Extra = @())
    $arguments = @('/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART', ('/LOG="' + $Log + '"')) + $Extra
    $process = Start-Process -FilePath $Path -ArgumentList $arguments -WindowStyle Hidden -Wait -PassThru
    try {
        if ($process.ExitCode -ne 0) { throw "Inno Setup exited with code $($process.ExitCode). Log: $Log" }
    } finally {
        $process.Dispose()
    }
}

if ([Environment]::OSVersion.Platform -ne [PlatformID]::Win32NT) { throw 'Windows is required.' }
$hostedRunner = $env:GITHUB_ACTIONS -eq 'true' -and $env:RUNNER_ENVIRONMENT -eq 'github-hosted'
$sandboxUser = [Security.Principal.WindowsIdentity]::GetCurrent().Name -like '*\WDAGUtilityAccount'
if (-not $hostedRunner -and -not $sandboxUser) {
    throw 'Installation verification requires Windows Sandbox or a GitHub-hosted Windows runner.'
}

$setup = (Resolve-Path -LiteralPath $Installer).ProviderPath
$sample = (Resolve-Path -LiteralPath $Pdf).ProviderPath
$version = (Get-Item -LiteralPath $setup).VersionInfo
if (([string]$version.ProductName).Trim() -ne 'FRPDF') {
    throw "Expected an FRPDF installer: $setup"
}
$userHive = [Microsoft.Win32.Registry]::CurrentUser
$machineHive = [Microsoft.Win32.Registry]::LocalMachine
$installPath = Join-Path ([Environment]::GetFolderPath('LocalApplicationData')) 'Programs\FRPDF'
$exe = Join-Path $installPath 'FRPDF.exe'
$uninstaller = Join-Path $installPath 'unins000.exe'
$startShortcut = Join-Path ([Environment]::GetFolderPath('Programs')) 'FRPDF.lnk'
$desktopShortcut = Join-Path ([Environment]::GetFolderPath('DesktopDirectory')) 'FRPDF.lnk'
$capabilities = 'Software\FRPDF\Capabilities'
$registered = 'Software\RegisteredApplications'
$progId = 'FRPDF.PDF'
$progIdKey = 'Software\Classes\' + $progId
$openWith = 'Software\Classes\.pdf\OpenWithProgids'
$application = 'Software\Classes\Applications\FRPDF.exe'
$uninstallKey = 'Software\Microsoft\Windows\CurrentVersion\Uninstall\{24D7C292-9119-4C22-995E-35AD87C10F44}_is1'
$existing = @(Get-FrpdfFootprints)
if ($existing.Count -gt 0 -or (Get-Process -Name FRPDF -ErrorAction SilentlyContinue)) {
    throw "FRPDF already exists in this test environment. $($existing -join ', ')"
}

$reports = (New-Item -ItemType Directory -Path $OutputDirectory -Force).FullName
$run = (New-Item -ItemType Directory -Path (Join-Path $reports ([guid]::NewGuid().ToString('N')))).FullName
$testPdf = Join-Path $run 'installer input with spaces.pdf'
Copy-Item -LiteralPath $sample -Destination $testPdf
$initialDefault = Get-PdfDefaults
$failure = [System.Collections.Generic.List[string]]::new()
$report = [ordered]@{
    passed = $false
    environment = $(if ($hostedRunner) { 'github-hosted' } else { 'windows-sandbox' })
    osVersion = [Environment]::OSVersion.Version.ToString()
    installer = $setup
    installerSha256 = (Get-FileHash -LiteralPath $setup -Algorithm SHA256).Hash
    installedPath = $installPath
    installed = $false
    perUser = $false
    shortcuts = $false
    associations = $false
    defaultPreservedOnInstall = $false
    reader = $null
    uninstalled = $false
    defaultPreservedOnUninstall = $false
    remainingFootprints = @()
    installLog = Join-Path $run 'install.log'
    uninstallLog = Join-Path $run 'uninstall.log'
}

try {
    Invoke-Inno $setup $report.installLog @('/SP-', '/TASKS=desktopicon')
    if (-not (Test-Path -LiteralPath $exe -PathType Leaf) -or -not (Test-Path -LiteralPath $uninstaller -PathType Leaf)) {
        throw "Installation did not place FRPDF and its uninstaller in $installPath"
    }
    $report.installed = $true
    $report.defaultPreservedOnInstall = $initialDefault -ceq (Get-PdfDefaults)
    if (-not $report.defaultPreservedOnInstall) { throw 'Installing FRPDF changed the PDF default.' }
    $displayName = Read-RegistryValue $userHive $uninstallKey 'DisplayName'
    if ($null -eq $displayName -or $displayName.data -notmatch '^FRPDF(\s|$)') {
        throw 'The per-user uninstall entry is missing.'
    }
    Assert-RegistryString $uninstallKey 'DisplayVersion' (([string]$version.FileVersion).Trim())
    $report.perUser = $true
    Assert-Shortcut $startShortcut $exe $installPath
    Assert-Shortcut $desktopShortcut $exe $installPath
    $report.shortcuts = $true

    $openCommand = '"' + $exe + '" "%1"'
    Assert-RegistryString $registered 'FRPDF' $capabilities
    Assert-RegistryString $capabilities 'ApplicationName' 'FRPDF'
    $description = Read-RegistryValue $userHive $capabilities 'ApplicationDescription'
    if ($null -eq $description -or -not $description.data) { throw 'FRPDF has no registered application description.' }
    Assert-RegistryString "$capabilities\FileAssociations" '.pdf' $progId
    Assert-RegistryString "$progIdKey\DefaultIcon" '' ($exe + ',0')
    Assert-RegistryString "$progIdKey\shell\open\command" '' $openCommand
    Assert-RegistryString $openWith $progId ''
    Assert-RegistryString "$application\SupportedTypes" '.pdf' ''
    Assert-RegistryString "$application\shell\open\command" '' $openCommand
    $report.associations = $true

    # Read the reader check as UTF-8 even when this script runs under Windows PowerShell 5.1.
    $readerScript = [ScriptBlock]::Create([IO.File]::ReadAllText((Join-Path $PSScriptRoot 'check_reader_build.ps1')))
    $readerReport = Join-Path $run 'reader-build.json'
    & $readerScript -Exe $exe -Pdf $testPdf -OutputDirectory $run | Out-Null
    $report.reader = Get-Content -LiteralPath $readerReport -Raw -Encoding UTF8 | ConvertFrom-Json
    if (-not $report.reader.passed) { throw "The installed reader failed to open the fixture. Report: $readerReport" }
} catch {
    $failure.Add("Installation or launch: $($_.Exception.Message)")
} finally {
    try {
        if (Test-Path -LiteralPath $uninstaller -PathType Leaf) {
            foreach ($readerProcess in (Get-Process -Name FRPDF -ErrorAction SilentlyContinue)) {
                try {
                    if (-not $readerProcess.HasExited -and $readerProcess.Path -eq $exe) {
                        [void]$readerProcess.WaitForExit(5000)
                    }
                } finally {
                    $readerProcess.Dispose()
                }
            }
            Invoke-Inno $uninstaller $report.uninstallLog
            $report.uninstalled = $true
        }
        if (-not $report.uninstalled) { throw 'The setup did not create an uninstaller to verify.' }
    } catch {
        $failure.Add("Uninstallation: $($_.Exception.Message)")
    }
    try {
        $report.remainingFootprints = @(Get-FrpdfFootprints)
        if ($report.remainingFootprints.Count -gt 0) {
            $failure.Add("FRPDF files or associations remain: $($report.remainingFootprints -join ', ')")
        }
        $report.defaultPreservedOnUninstall = $initialDefault -ceq (Get-PdfDefaults)
        if (-not $report.defaultPreservedOnUninstall) { throw 'Uninstalling FRPDF changed the PDF default.' }
    } catch {
        $failure.Add($_.Exception.Message)
    }
    $report.errors = $failure.ToArray()
    $report.passed = $failure.Count -eq 0
    $reportPath = Join-Path $reports 'installer-check.json'
    $report | ConvertTo-Json -Depth 8 | Set-Content -LiteralPath $reportPath -Encoding UTF8
}

Get-Content -LiteralPath $reportPath -Encoding UTF8
if (-not $report.passed) { throw "Installer verification failed. Report: $reportPath" }
