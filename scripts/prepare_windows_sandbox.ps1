# Create fresh offline Windows Sandbox configurations without starting the guest.
param(
    [Parameter(Mandatory = $true)] [string] $Installer,
    [string] $OutputDirectory = (Join-Path $PSScriptRoot '../reports/m8/windows-sandbox')
)

$ErrorActionPreference = 'Stop'

function Write-SandboxConfig {
    param([string] $Path, [hashtable[]] $Mappings, [string] $LogonCommand)
    $settings = New-Object System.Xml.XmlWriterSettings
    $settings.Indent = $true
    $settings.OmitXmlDeclaration = $true
    $settings.Encoding = [Text.UTF8Encoding]::new($false)
    $xml = [Xml.XmlWriter]::Create($Path, $settings)
    try {
        $xml.WriteStartElement('Configuration')
        $xml.WriteElementString('Networking', 'Disable')
        $xml.WriteElementString('ClipboardRedirection', 'Disable')
        $xml.WriteStartElement('MappedFolders')
        foreach ($mapping in $mappings) {
            $xml.WriteStartElement('MappedFolder')
            $xml.WriteElementString('HostFolder', $mapping.HostFolder)
            $xml.WriteElementString('SandboxFolder', $mapping.SandboxFolder)
            $xml.WriteElementString('ReadOnly', $mapping.ReadOnly)
            $xml.WriteEndElement()
        }
        $xml.WriteEndElement()
        if ($LogonCommand) {
            $xml.WriteStartElement('LogonCommand')
            $xml.WriteElementString('Command', $LogonCommand)
            $xml.WriteEndElement()
        }
        $xml.WriteEndElement()
    } finally {
        $xml.Dispose()
    }
}

$setup = Get-Item -LiteralPath $Installer
if ($setup.PSIsContainer -or $setup.Extension -ne '.exe' -or ([string]$setup.VersionInfo.ProductName).Trim() -ne 'FRPDF') {
    throw "Expected an FRPDF installer: $Installer"
}
$sample = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '../tests/corpus/synthetic/shared_image.pdf')).ProviderPath
$checkInstaller = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot 'check_installer.ps1')).ProviderPath
$checkReader = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot 'check_reader_build.ps1')).ProviderPath

$parent = (New-Item -ItemType Directory -Path $OutputDirectory -Force).FullName
$kitName = 'FRPDF-' + [guid]::NewGuid().ToString('N')
$kit = (New-Item -ItemType Directory -Path $parent -Name $kitName).FullName
$inputFolder = (New-Item -ItemType Directory -Path $kit -Name 'input').FullName
$resultsFolder = (New-Item -ItemType Directory -Path $kit -Name 'results').FullName
Copy-Item -LiteralPath $setup.FullName -Destination (Join-Path $inputFolder 'FRPDF-setup.exe')
Copy-Item -LiteralPath @($sample, $checkInstaller, $checkReader) -Destination $inputFolder

$runner = @'
$ErrorActionPreference = 'Stop'
$results = 'C:\FRPDF-Test\Results'
try {
    & (Join-Path $PSScriptRoot 'check_installer.ps1') `
        -Installer (Join-Path $PSScriptRoot 'FRPDF-setup.exe') `
        -Pdf (Join-Path $PSScriptRoot 'shared_image.pdf') `
        -OutputDirectory $results
} catch {
    $errorName = 'sandbox-error-' + [guid]::NewGuid().ToString('N') + '.txt'
    $_ | Out-String | Set-Content -LiteralPath (Join-Path $results $errorName) -Encoding UTF8
    throw
}
'@
$runner | Set-Content -LiteralPath (Join-Path $inputFolder 'run-in-sandbox.ps1') -Encoding UTF8

$mappings = @(
    @{ HostFolder = $inputFolder; SandboxFolder = 'C:\FRPDF-Test\Input'; ReadOnly = 'true' }
    @{ HostFolder = $resultsFolder; SandboxFolder = 'C:\FRPDF-Test\Results'; ReadOnly = 'false' }
)
$automatic = Join-Path $kit 'FRPDF-installer-check.wsb'
$manual = Join-Path $kit 'FRPDF-manual.wsb'
$powershell = 'C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe'
# This execution policy applies only to the guest PowerShell process.
$command = "$powershell -NoLogo -NoProfile -NonInteractive -WindowStyle Hidden -ExecutionPolicy Bypass -File C:\FRPDF-Test\Input\run-in-sandbox.ps1"
Write-SandboxConfig -Path $automatic -Mappings $mappings -LogonCommand $command
Write-SandboxConfig -Path $manual -Mappings $mappings

[pscustomobject]@{
    AutomaticConfig = $automatic
    ManualConfig = $manual
    InputDirectory = $inputFolder
    ResultsDirectory = $resultsFolder
    InstallerVersion = ([string]$setup.VersionInfo.FileVersion).Trim()
    InstallerSha256 = (Get-FileHash -LiteralPath (Join-Path $inputFolder 'FRPDF-setup.exe') -Algorithm SHA256).Hash
}
