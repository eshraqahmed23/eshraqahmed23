# Shows a Windows notification in the corner of the screen. Clicking it opens -Open.
# Used by run_daily.bat after the weekday run. If notifications don't work on this PC,
# it opens the file in Notepad instead, so you still see it.
param(
    [string]$Title = "Job search brief",
    [string]$Text = "",
    [string]$TextFile = "",
    [Parameter(Mandatory = $true)][string]$Open
)

if ($TextFile -and (Test-Path $TextFile)) {
    $Text = (Get-Content -Raw -Encoding UTF8 $TextFile).Trim()
}
if (-not $Text) { $Text = "Your brief is ready." }
$Open = (Resolve-Path $Open).Path

try {
    [Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] > $null
    [Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime] > $null
    $e = [System.Security.SecurityElement]
    $uri = ([System.Uri]$Open).AbsoluteUri
    $xmlText = "<toast activationType=`"protocol`" launch=`"$($e::Escape($uri))`" duration=`"long`">" +
        "<visual><binding template=`"ToastGeneric`">" +
        "<text>$($e::Escape($Title))</text><text>$($e::Escape($Text))</text>" +
        "</binding></visual></toast>"
    $xml = New-Object Windows.Data.Xml.Dom.XmlDocument
    $xml.LoadXml($xmlText)
    $toast = New-Object Windows.UI.Notifications.ToastNotification $xml
    # Shown as coming from Windows PowerShell, which every Windows 10/11 PC has registered.
    $appId = '{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe'
    [Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($appId).Show($toast)
}
catch {
    Start-Process notepad.exe -ArgumentList "`"$Open`""
}
