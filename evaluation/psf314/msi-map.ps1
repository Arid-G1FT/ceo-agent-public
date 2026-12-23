param([Parameter(Mandatory)][string]$Msi)
$ErrorActionPreference='Stop'
# Mode 0 = read-only database. No InstallProduct, configure, scripts, or custom actions.
$wi=New-Object -ComObject WindowsInstaller.Installer
$db=$wi.OpenDatabase($Msi,0)
function Rows([string]$sql,[int]$n) {
 $v=$db.OpenView($sql);$v.Execute()
 try {while ($r=$v.Fetch()) {$row=@();for($i=1;$i -le $n;$i++){if($n -eq 4 -and $i -eq 4){$row+=([string]$r.IntegerData($i))}else{$row+=([string]$r.StringData($i))}}; ,$row}}
 finally {$v.Close()}
}
$rows=@{dirs=@(Rows 'SELECT `Directory`,`Directory_Parent`,`DefaultDir` FROM `Directory`' 3);
 components=@(Rows 'SELECT `Component`,`Directory_` FROM `Component`' 2);
 files=@(Rows 'SELECT `File`,`Component_`,`FileName`,`FileSize` FROM `File`' 4);
 media=@(Rows 'SELECT `Cabinet` FROM `Media`' 1)}
# SQL identifiers use MSI SQL quoting: keywords/underscores require backticks.
$rows | ConvertTo-Json -Depth 5 -Compress
