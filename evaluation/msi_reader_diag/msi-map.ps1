param([Parameter(Mandatory)][string]$Msi)
$ErrorActionPreference='Stop'
# Read-only database. Never emit the return value of Execute/Close, even when COM
# represents a void return as null. Only ONE top-level JSON document is written.
$wi=New-Object -ComObject WindowsInstaller.Installer
$db=$wi.OpenDatabase($Msi,0)
function Read-Table([string]$sql,[string[]]$keys,[string[]]$types) {
    $rows=[Collections.Generic.List[object]]::new()
    $view=$db.OpenView($sql)
    try {
        [void]$view.Execute()
        while ($null -ne ($rec=$view.Fetch())) {
            if ($rec.FieldCount -ne $keys.Count -or $keys.Count -ne $types.Count -or $rows.Count -ge 12000) {
                throw 'unexpected MSI projection'
            }
            $row=[ordered]@{}
            for ($i=0;$i -lt $keys.Count;$i++) {
                $n=$i+1; $kind=$types[$i]
                if ($rec.IsNull($n)) {
                    if (!$kind.EndsWith('?')) {throw 'null in required MSI column'}
                    $row[$keys[$i]]=$null
                } elseif ($kind.StartsWith('i')) {
                    $row[$keys[$i]]=[int]$rec.IntegerData($n)
                } else {
                    $row[$keys[$i]]=[string]$rec.StringData($n)
                }
            }
            [void]$rows.Add($row)
        }
    } finally { [void]$view.Close() }
    # An explicit object[] as a nested property preserves one row / one column.
    return @{count=$rows.Count;rows=$rows.ToArray()}
}
$all=[ordered]@{}
$all.dirs=Read-Table 'SELECT `Directory`,`Directory_Parent`,`DefaultDir` FROM `Directory`' @('id','parent','name') @('s','s?','s')
$all.components=Read-Table 'SELECT `Component`,`Directory_` FROM `Component`' @('id','dir') @('s','s')
$all.files=Read-Table 'SELECT `File`,`Component_`,`FileName`,`FileSize`,`Sequence`,`Attributes` FROM `File`' @('id','component','name','size','sequence','attributes') @('s','s','s','i','i','i?')
$all.media=Read-Table 'SELECT `DiskId`,`LastSequence`,`Cabinet` FROM `Media` ORDER BY `DiskId`' @('disk','last','cabinet') @('i','i','s?')
ConvertTo-Json -InputObject $all -Depth 6 -Compress
