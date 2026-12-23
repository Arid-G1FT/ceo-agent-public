param($rec,$sql,$keys,$types,$rows,$reason,$savedWidth)
$ErrorActionPreference='Stop'
# Only reached from the old reader's failing width/shape guard. Do not print a row, SQL, or raw exception.
function Count-Token($v) {
    if($null -eq $v){return 'NULL'}
    if($v -is [int16] -or $v -is [uint16] -or $v -is [int32] -or $v -is [uint32] -or $v -is [long]){
        if($v -ge 0 -and $v -le 8){return [string]$v};return 'RANGE'
    }
    return 'TYPE'
}
try {
    $t='UNKNOWN'
    foreach($n in @('Directory','Component','File','Media')){if($sql.Contains('FROM `'+$n+'`')){$t=$n;break}}
    $a=if($reason -eq 'GET'){'ERR'}else{Count-Token $savedWidth}
    $b=try{Count-Token ($rec.GetType().InvokeMember('FieldCount',[Reflection.BindingFlags]::GetProperty,$null,$rec,[object[]]@()))}catch{'ERR'}
    $w=if($null -eq $rec){'NULL'}elseif([Runtime.InteropServices.Marshal]::IsComObject($rec)){'COM'}else{'OTHER'}
    [Console]::Error.WriteLine(('R4SHAPE {0} {1} {2} {3} {4} {5} {6} {7}' -f $reason,$t,$w,$a,$b,(Count-Token $keys.Count),(Count-Token $types.Count),(Count-Token $rows.Count)))
} catch { [Console]::Error.WriteLine('R4SHAPE UNKNOWN UNKNOWN OTHER ERR ERR ERR ERR ERR') }
