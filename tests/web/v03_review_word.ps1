param(
    [Parameter(Mandatory = $true)][string]$Directory,
    [switch]$Reopen
)

$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
$original = Join-Path $Directory 'formal-paste.docx'
$edited = Join-Path $Directory 'formal-paste-edited.docx'
$word = New-Object -ComObject Word.Application
$word.Visible = $false
$word.DisplayAlerts = 0
$document = $null
try {
    if ($Reopen) {
        [Console]::Error.WriteLine('Word is reopening the saved document.')
        $document = $word.Documents.Open($original, $false, $false, $false)
    } else {
        $document = $word.Documents.Add()
        [Console]::Error.WriteLine('Word is pasting the Edge clipboard.')
        $document.Range(0, 0).Paste()
        [Console]::Error.WriteLine('Word finished the paste.')
    }
    $document.Repaginate()
    if ($document.Tables.Count -ne 1 -or $document.InlineShapes.Count -ne 2) {
        throw 'Expected one native table and two inline images.'
    }
    $table = $document.Tables.Item(1)
    if ($table.Rows.Count -ne 73 -or $table.Columns.Count -ne 3 -or $table.Rows.Item(1).HeadingFormat -eq 0) {
        throw 'Expected a header and 72 by 3 data cells.'
    }
    if ($document.InlineShapes.Item(1).Range.Start -ge $table.Range.Start -or
        $document.InlineShapes.Item(2).Range.Start -lt $table.Range.End -or
        $document.Content.Text.Contains('OUTSIDE-F09')) {
        throw 'Unexpected answer range or order of products.'
    }
    if (-not $Reopen) {
        $document.RemovePersonalInformation = $true
        [Console]::Error.WriteLine('Word is saving the pasted document.')
        $document.SaveAs2($original, 16)
        [Console]::Error.WriteLine('Word saved the pasted document.')
    } else {
        for ($day = 1; $day -le 72; $day++) {
            $count = 12 + (7 * $day) % 19
            $expected = ('D{0:000}' -f $day), [string]$count, [string]($count * (20 + $day % 6))
            for ($column = 1; $column -le 3; $column++) {
                $actual = $table.Cell($day + 1, $column).Range.Text.TrimEnd([char[]]@(13, 7))
                if ($actual -cne $expected[$column - 1]) {
                    throw "Cell mismatch in day $day, column $column."
                }
            }
        }
        $cell = $table.Cell(52, 3).Range
        $cell.End = $cell.End - 1
        $cell.Text = '76543'
        $document.SaveAs2($edited, 16)
        $document.Close(0)
        $document = $word.Documents.Open($edited)
        if ($document.Tables.Item(1).Cell(52, 3).Range.Text.TrimEnd([char[]]@(13, 7)) -cne '76543') {
            throw 'Edited cell did not survive reopen.'
        }
        Add-Type -AssemblyName System.IO.Compression.FileSystem
        $package = [IO.Compression.ZipFile]::OpenRead($original)
        try {
            $images = @($package.Entries | Where-Object { $_.FullName -like 'word/media/*.png' })
            if ($images.Count -ne 2) { throw 'Expected two PNGs inside the DOCX.' }
            $reader = [IO.StreamReader]::new($package.GetEntry('word/_rels/document.xml.rels').Open())
            try {
                if ($reader.ReadToEnd().Contains('TargetMode="External"')) { throw 'Unexpected external document relationship.' }
            } finally { $reader.Dispose() }
        } finally { $package.Dispose() }
    }
    $document.Repaginate()
    [ordered]@{ word = $word.Build; pages = $document.ComputeStatistics(2); rows = 72; images = 2; reopened = [bool]$Reopen } |
        ConvertTo-Json -Compress
} finally {
    if ($null -ne $document) { $document.Close(0) }
    $word.Quit(0)
}
