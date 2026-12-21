param([Parameter(Mandatory=$true)][string]$Target)
$ErrorActionPreference = 'Stop'
$word = New-Object -ComObject Word.Application
$word.Visible = $false
$word.DisplayAlerts = 0
$doc = $null
try {
    $doc = $word.Documents.Add()
    $doc.Range(0,0).Paste()
    if (-not $doc.Content.Text.Contains('ORD-0056')) { throw "Clipboard does not contain the synthetic report" }
    $doc.RemovePersonalInformation = $true
    $doc.SaveAs2($Target,16)
    $doc.Close(0)
    $doc = $word.Documents.Open($Target,$false,$true,$false)
    if ($doc.Tables.Count -ne 2 -or $doc.InlineShapes.Count -ne 2) { throw "Expected two tables and two images" }
    foreach ($table in $doc.Tables) {
        if ($table.Rows.Count -ne 57 -or $table.Columns.Count -ne 19 -or
            $table.Cell(57,1).Range.Text.TrimEnd([char[]]@(13,7)) -cne "ORD-0056") { throw "Pasted range changed" }
    }
    Write-Output "Word $($word.Build) verified both tables and images"
} finally {
    if ($null -ne $doc) { $doc.Close(0) }
    $word.Quit(0)
}
