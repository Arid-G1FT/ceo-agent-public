param([Parameter(Mandatory)][string]$Directory)
$ErrorActionPreference='Stop'
# Never echo an ErrorRecord, message, stack trace, location, SQL or file content.
# This child has exactly two output forms. Parent independently validates both.
$control=(Join-Path $PSScriptRoot 'msi-reader-control.ps1')
$map=(Join-Path $PSScriptRoot 'msi-map.ps1')
try {
    $text = @(& $control -Directory $Directory)
    if ($text.Count -ne 1 -or $text[0] -isnot [string] -or $text[0].Length -gt 2048) {
        [Console]::Out.WriteLine('{"status":"BLOCK","stage":"RESULT_SHAPE","kind":"CONTRACT","hr":"00000000"}'); exit 1
    }
    # Captured only by a local parent process; never passed through to workflow log.
    [Console]::Out.WriteLine(([ordered]@{status='DATA';text=$text[0]}|ConvertTo-Json -Depth 3 -Compress))
    exit 0
} catch {
    $err=$_
    try {
        # Resolve the deepest trusted source frame. Use only an allowlisted opcode from it.
        $which=''; $line=0
        foreach($raw in @($err.ScriptStackTrace -split '\r?\n')) {
            foreach($p in @($control,$map)){
                $m=[regex]::Match($raw,[regex]::Escape($p)+': line ([1-9][0-9]?)\s*$','IgnoreCase')
                if ($m.Success){$which=$p;$line=[int]$m.Groups[1].Value;break}
            }
            if($which){break}
        }
        if(!$which -and $err.InvocationInfo.ScriptName -in @($control,$map)){
            $which=$err.InvocationInfo.ScriptName;$line=$err.InvocationInfo.ScriptLineNumber
        }
        $stage='UNKNOWN_FRAME'
        if ($which -eq $control){
            $stage=switch($line){
                {$_ -ge 5 -and $_ -le 9}{'HOST_GUARD';break}
                17{'CONTROL_COM';break} 18{'CONTROL_PATH';break} 19{'MSI_CREATE';break}
                22{'IDT_TEXT';break} 23{'IDT_WRITE';break}
                24{
                    # Static ordered IDTs; their presence narrows only which import was attempted.
                    $code='IDT_IMPORT'
                    foreach($f in @('Directory','Component','File','Media')){
                        if ([IO.File]::Exists((Join-Path $Directory ($f+'.idt')))){$code='IMPORT_'+$f.ToUpperInvariant()}
                    }
                    $code;break
                }
                26{'MSI_COMMIT';break} 27{'MSI_RELEASE';break} 28{'MAP_CALL';break}
                default{'CONTROL_OTHER'}
            }
        } elseif ($which -eq $map) {
            $stage=switch($line){
                5{'MAP_COM';break} 6{'MSI_READ_ONLY';break} 9{'SQL_OPEN';break}
                11{'SQL_EXECUTE';break} 12{'SQL_FETCH';break} 13{'RECORD_SHAPE';break}
                14{'RECORD_SHAPE';break} 19{'RECORD_IS_NULL';break} 20{'REQUIRED_NULL';break}
                23{'RECORD_INTEGER';break} 25{'RECORD_STRING';break} 28{'ROW_SAVE';break}
                30{'VIEW_CLOSE';break} 32{'ROWS_FINISH';break} 35{'TABLE_DIR';break}
                36{'TABLE_COMPONENT';break} 37{'TABLE_FILE';break} 38{'TABLE_MEDIA';break}
                39{'JSON_ENCODE';break} default{'MAP_OTHER'}
            }
        }
        $ex=$err.Exception
        for($i=0;$i -lt 8 -and $null -ne $ex.InnerException -and
            $ex -isnot [Runtime.InteropServices.COMException];$i++){$ex=$ex.InnerException}
        $kind=if($ex -is [Runtime.InteropServices.COMException]){'COM'}elseif($ex -is [IO.IOException]){'IO'}elseif($ex -is [UnauthorizedAccessException]){'ACCESS'}elseif($ex -is [System.Management.Automation.RuntimeException]){'POWERSHELL'}else{'MANAGED'}
        $hex=([int]$ex.HResult).ToString('X8',[Globalization.CultureInfo]::InvariantCulture)
        [Console]::Out.WriteLine(([ordered]@{status='BLOCK';stage=$stage;kind=$kind;hr=$hex}|ConvertTo-Json -Compress))
    } catch {[Console]::Out.WriteLine('{"status":"BLOCK","stage":"DIAG_FAIL","kind":"CONTRACT","hr":"00000000"}')}
    exit 1
}
