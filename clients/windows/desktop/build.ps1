param([Parameter(Mandatory)][string] $Destination, [switch] $TestPanel)
$ErrorActionPreference = "Stop"
$fx = "$env:WINDIR\Microsoft.NET\Framework64\v4.0.30319"
$speech = (Get-ChildItem "$env:WINDIR\Microsoft.NET\assembly\GAC_MSIL\System.Speech" -Recurse -Filter System.Speech.dll | Select-Object -First 1).FullName
$flags = @()
if ($TestPanel) { $flags += "/define:PANEL_TEST" }
& "$fx\csc.exe" @flags /nologo /target:winexe /platform:x64 /optimize+ /codepage:65001 "/out:$Destination\Skyfall.exe" "/win32icon:$PSScriptRoot\..\packaging\Skyfall.ico" "/resource:$PSScriptRoot\Panel.xaml,Panel.xaml" "/resource:$PSScriptRoot\..\..\..\app\Resources\Skyfall.png,logo.png" "/r:$fx\WPF\PresentationCore.dll" "/r:$fx\WPF\PresentationFramework.dll" "/r:$fx\WPF\WindowsBase.dll" /r:System.Xaml.dll /r:System.Windows.Forms.dll /r:System.Drawing.dll "/r:$speech" "$PSScriptRoot\Panel.cs"
if ($LASTEXITCODE) { throw "Windows panel compilation failed" }
