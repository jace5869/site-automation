# site-automation - Windows check: stig (roles/win_check_stig, run by playbooks/win_stig_drift_report.yml).
# The STIG scan with Evaluate-STIG: runs it on the server - as SYSTEM, in a one-time scheduled task (deleted after) -
# or reads the checklists it already wrote, and keeps each checklist's result on the server, one folder per checklist
# (a STIG, or a STIG of one web site or database instance) in the folder dir: its summary (JSON) and the checklist.
# Prints every checklist's rules with their result, the result of the scan before and when the rule last passed; the
# comparison with STIG Manager and the report are done on the AAP side (roles/check_stig, plugins/filter/stig_filters.py).
# Changes nothing on the server but its own folder, the scheduled task, and (when win_check_stig_evaluate_fix_acl is true
# and the chosen Evaluate-STIG folder is writable/owned by non-admins) the permissions of that Evaluate-STIG folder alone.
# ---- common to every site-automation Windows check (keep identical in all of them) -----------
# Settings arrive as JSON in $env:SITE_CHECK_CONFIG (the role's defaults and your inventory).
# The script prints ONE line: ###SITE-JSON### {"findings": [{id, severity, summary, hint}], "facts": {...}}
# Windows PowerShell 5.1 and PowerShell 7; also works in Constrained Language Mode (a few parts
# that need full .NET say so and are skipped there).
$ErrorActionPreference = 'Stop'
$cfgText = '{}'
if ($env:SITE_CHECK_CONFIG) { $cfgText = $env:SITE_CHECK_CONFIG }
$cfg = ConvertFrom-Json -InputObject $cfgText
$findings = @()
$facts = @{}
$fullLanguage = ($ExecutionContext.SessionState.LanguageMode -eq 'FullLanguage')
function Add-Finding([string] $Id, [string] $Severity, [string] $Summary, [string] $Hint) {
    $script:findings += @(@{ id = $Id; severity = $Severity; summary = $Summary; hint = $Hint })
}
function Get-Setting([string] $Name, $Default) {
    if ($null -ne $cfg -and $null -ne $cfg.$Name) { return $cfg.$Name }
    return $Default
}
function Write-Result {
    '###SITE-JSON### ' + (ConvertTo-Json -InputObject @{ findings = @($script:findings); facts = $script:facts } -Depth 12 -Compress)
}
# A program (auditpol, net, w32tm, netsh, certreq ...): its output lines and exit code. Windows PowerShell 5.1
# makes each line a program writes to stderr an error when 2>&1 is used, and with 'Stop' above that ends the
# script - here they are lines like the others, and the exit code says whether it worked (-1: it did not start).
function Invoke-Native([string] $Exe, [string[]] $Arguments) {
    $old = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    $global:LASTEXITCODE = -1
    try { $out = @(& $Exe @Arguments 2>&1 | ForEach-Object { [string]$_ }) }
    catch { $out = @([string]$_) }
    finally { $ErrorActionPreference = $old }
    return New-Object -TypeName PSObject -Property @{ Out = $out; Code = $global:LASTEXITCODE }
}
# ---- end of the common part --------------------------------------------------------------------
# ---- who besides SYSTEM and the Administrators can change a file or folder (keep identical where it is used) ----
# Read from its SDDL (Get-Acl): SIDs, the same in every language, and no .NET methods (Constrained Language too). Windows
# writes some accounts as an alias: LA is the built-in Administrator, which can never be taken out of the Administrators
# (on a domain controller the domain's, an administrator there too), so it counts as them; any other alias (DA, DU ...)
# counts as someone else.
# Allowed: SYSTEM, the Administrators, TrustedInstaller, and the SIDs given. A CREATOR OWNER or OWNER RIGHTS entry
# gives nobody else anything here (the owner is checked); an inherit-only entry is not for the item itself.
$SDDL_RIGHTS = @{ GA = 268435456; GX = 536870912; GW = 1073741824; GR = 2147483648; FA = 2032127; FR = 1179785; FW = 1180054; FX = 1179817
    SD = 65536; RC = 131072; WD = 262144; WO = 524288; CC = 1; DC = 2; LC = 4; SW = 8; RP = 16; WP = 32; DT = 64; LO = 128; CR = 256 }
$ADMIN_SIDS = @('SY', 'BA', 'LA', 'S-1-5-18', 'S-1-5-32-544', 'S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464')
$RIGHTS_WRITE = 1343029590      # any change: data, append, attributes, delete, delete a child, permissions, owner, generic write/all
$RIGHTS_SWAP = 269221952        # a folder above: delete a child, permissions, owner, generic all (and delete it, below a drive's root)
# an SDDL entry's rights ('FA', '0x1301bf' or two-letter codes) as a number; a code not known counts as every right
function Get-SddlRights([string] $Text) {
    if ($Text -match '^0[xX][0-9a-fA-F]+$') { return [int64]$Text }
    if (-not $Text -or $Text.Length % 2) { return [int64]-1 }
    $n = [int64]0
    for ($i = 0; $i -lt $Text.Length; $i += 2) {
        $v = $SDDL_RIGHTS[$Text.Substring($i, 2)]
        if ($null -eq $v) { return [int64]-1 }
        $n = $n -bor [int64]$v
    }
    return $n
}
# '' when the owner is allowed and no allow entry gives anyone else one of the $Mask rights; else who (SIDs)
function Get-SddlOthers([string] $Sddl, [int64] $Mask, [string[]] $Allowed) {
    $ok = @($ADMIN_SIDS) + @($Allowed | Where-Object { $_ })
    $o = [regex]::Match($Sddl, '^O:(S-1-[0-9-]+|[A-Z][A-Z])')
    if (-not $o.Success) { return 'its owner could not be read' }
    if ($Sddl -match 'D:[A-Z]*NO_ACCESS_CONTROL') { return 'it has no access list: everyone can change it' }
    $who = @()
    if ($ok -notcontains $o.Groups[1].Value) { $who += @('owner ' + $o.Groups[1].Value) }
    $d = [regex]::Match($Sddl, 'D:[A-Z]*((?:\([^)]*\))*)')
    if (-not $d.Success) { return 'its access list could not be read' }
    foreach ($ace in [regex]::Matches($d.Groups[1].Value, '\(([^)]*)\)')) {
        $p = @($ace.Groups[1].Value -split ';')
        if ($p.Count -lt 6) { $who += @('an entry not read: ' + $ace.Value); continue }
        if (@('A', 'OA', 'XA', 'ZA') -notcontains $p[0]) { continue }        # deny and audit entries
        $flags = @()
        for ($i = 0; $i + 1 -lt $p[1].Length; $i += 2) { $flags += @($p[1].Substring($i, 2)) }
        if ($flags -contains 'IO') { continue }
        if ($ok -contains $p[5] -or @('CO', 'S-1-3-0', 'OW', 'S-1-3-4') -contains $p[5]) { continue }
        if ((Get-SddlRights $p[2]) -band $Mask) { $who += @($p[5] + ' (' + $p[2] + ')') }
    }
    return ($who -join ', ')
}
# '' when only SYSTEM, the Administrators (and the SIDs given) own and can change $Path and everything in it, and no
# folder above it lets anyone else delete, rename or replace it; else where and who
function Get-ChangeableBy([string] $Path, [string[]] $Allowed) {
    try {
        $items = @(Get-Item -LiteralPath $Path -Force -ErrorAction Stop)
        if (Test-Path -LiteralPath $Path -PathType Container) { $items += @(Get-ChildItem -LiteralPath $Path -Recurse -Force -ErrorAction Stop) }
        foreach ($i in $items) {
            $w = Get-SddlOthers ([string](Get-Acl -LiteralPath $i.FullName).Sddl) $RIGHTS_WRITE $Allowed
            if ($w) { return ([string]$i.FullName + ': ' + $w) }
        }
        $up = Split-Path -Parent $Path
        while ($up) {
            $above = Split-Path -Parent $up
            $mask = $RIGHTS_SWAP
            if ($above) { $mask = $mask -bor 65536 }
            $w = Get-SddlOthers ([string](Get-Acl -LiteralPath $up).Sddl) $mask $Allowed
            if ($w) { return ($up + ': ' + $w) }
            $up = $above
        }
    }
    catch { return ('its permissions could not be read: ' + [string]$_.Exception.Message) }
    return ''
}
# the SID of the account this runs as ('' when not known)
function Get-MySid {
    foreach ($l in @((Invoke-Native 'whoami.exe' @('/user', '/fo', 'csv', '/nh')).Out)) {
        $sid = [regex]::Match([string]$l, '"(S-1-[0-9-]+)"\s*$')
        if ($sid.Success) { return $sid.Groups[1].Value }
    }
    return ''
}
# ---- end of the permission check ----

# Settings (roles/win_check_stig/defaults/main.yml):
#   evaluate   Evaluate-STIG's folder or Evaluate-STIG.ps1; '' = found: a scheduled task that runs it, else a folder named
#              Evaluate-STIG* on the local drives (search_depth levels down). A script found (not set) runs as SYSTEM
#              only when SYSTEM and the Administrators alone own and can change it (a task that runs as SYSTEM: its own)
#   read       '' = run it; 'auto' = read the checklists it already wrote (the folder its scheduled task writes to, else
#              its default, C:\Users\Public\Documents\STIG_Compliance); or that folder
#   select, exclude, args, output, rejected, run_as (task or direct), powershell, timeout, dir, keep, save,
#   details_max, search (the folders to search; [] = the local drives), search_depth, host ('' = this computer's name)
#   vulns      the STIG recheck (playbooks/win_stig_recheck.yml): only these rules (V-254238 ...) - Evaluate-STIG with
#              -SelectVuln when it has it (else it runs in full) - and only they are printed; [] = every rule
#   history    $false (the recheck): not compared with the earlier scans nor kept with them - the checklist is kept as
#              dir\recheck\<checklist>.<ext>
#   copy_to    1.83.0 (the STIG full scan, with history $false): 'auto' - a folder of this run's own under TEMP
#              (copy_dir: its path), each checklist copied there (copied: its path), in a dry run too; the job takes them to
#              the AAP side, then runs this script again with remove: that folder
#   remove     1.83.0: that folder removed - only a folder named site-stig-full-* right under TEMP, nothing else - and done
$onWindows = ($env:OS -eq 'Windows_NT')
$aclOn = [bool](Get-Command -Name Get-Acl -ErrorAction SilentlyContinue)
$privateOk = @()
$me = [string](Get-Setting 'host' '')
if (-not $me) { $me = [string]$env:COMPUTERNAME }
$dir = [string](Get-Setting 'dir' '')
if (-not $dir) { $dir = Join-Path ([string]$env:ProgramData) 'site-automation\stig' }
$keep = [int](Get-Setting 'keep' 10)
if ($keep -lt 1) { $keep = 1 }
$save = [bool](Get-Setting 'save' $true)
$copyTo = [string](Get-Setting 'copy_to' '')
$timeout = [int](Get-Setting 'timeout' 3600)
$runAs = [string](Get-Setting 'run_as' 'task')
$readFrom = [string](Get-Setting 'read' '')
$output = [string](Get-Setting 'output' 'CKLB')
$takeRejected = [bool](Get-Setting 'rejected' $true)
$detailsMax = [int](Get-Setting 'details_max' 4000)
$select = @(Get-Setting 'select' @() | Where-Object { $_ })
$exclude = @(Get-Setting 'exclude' @() | Where-Object { $_ })
$extra = @(Get-Setting 'args' @() | Where-Object { $null -ne $_ })
$searchDepth = [int](Get-Setting 'search_depth' 4)
$searchIn = @(Get-Setting 'search' @() | Where-Object { $_ })
$shellSet = [string](Get-Setting 'powershell' '')
$vulns = @(Get-Setting 'vulns' @() | Where-Object { $_ } | ForEach-Object { [string]$_ })
$history = [bool](Get-Setting 'history' $true)
$selectedOnly = [bool](Get-Setting 'selected_only' $false)      # 1.105.0: the STIG answer keys - the named rules or nothing, never a full scan
$withTexts = [bool](Get-Setting 'texts' $false)          # 1.105.0: the STIG answer keys - DISA's check text of the rules left Not Reviewed too
$fixAcl = [bool](Get-Setting 'fix_acl' $true)             # 1.148.4: lock down the chosen Evaluate-STIG folder's ACL before running as SYSTEM
$checkMode = [bool](Get-Setting 'check_mode' $false)      # 1.148.4: Ansible Check mode - report would-fix without changing permissions or running as SYSTEM
# 1.77.1: the answer files Evaluate-STIG read (Set-AfFolder) - for the report's Answer files sections
$script:afFolder = ''; $script:afGiven = ''; $script:afRead = @{ files = @(); more = 0 }
# 1.77.1c: in read mode, the Evaluate-STIG whose scheduled task writes to the folder read; one task only: that one;
# several and none of them that: '' (not known - the report says so)
function Get-AfTaskScript($Tasks, [string] $Where) {
    $with = @($Tasks | Where-Object { $_.script })
    $w = ([string]$Where).TrimEnd('\', '/').ToLower()
    # 1.77.1d: the folder read is the task's output folder or one below it (<out>\HOST\Checklist); the deepest wins
    $w = ($w -replace '\\', '/')
    $hit = @($with | Where-Object { $_.output } | Where-Object {
        $o = ([string]$_.output).TrimEnd('\', '/').ToLower() -replace '\\', '/'
        $w -eq $o -or $w.StartsWith($o + '/') } | Sort-Object -Property @{ Expression = { ([string]$_.output).Length } } -Descending)
    if ($hit.Count -ge 1) { return [string]$hit[0].script }
    if ($with.Count -eq 1) { return [string]$with[0].script }
    return ''
}

function Set-AfFolder([string] $Script, [string] $Given) {
    # 1.77.1c: CLM-safe (no .NET path calls), and never fails the scan - an error is the folder's, said in the report
    try {
        $base = ''
        if ($Script) { $base = Split-Path -Parent $Script }
        for ($i = 0; $i -lt $extra.Count - 1; $i++) {
            if (([string]$extra[$i]).TrimStart('-').ToLower() -eq 'afpath') {
                $f = [string]$extra[$i + 1]
                $script:afGiven = $(if ($Given -eq 'read') { 'read' } else { 'args' })
                if ($f -notmatch '^([A-Za-z]:[\\/]|[\\/])') {
                    # Evaluate-STIG runs in its own folder: a relative folder is from there - not known: not read
                    if (-not $base) { $script:afFolder = $f; $script:afRead = @{ files = @(); more = 0; error = "folder not read: a relative -AFPath, and Evaluate-STIG's own folder is not known" }; return }
                    $f = Join-Path $base $f
                }
                $script:afFolder = $f
                $script:afRead = Read-AnswerFiles $f $true      # 1.77.1e: given - not there is said
                return
            }
        }
        if ($base -and (Test-Path -LiteralPath (Join-Path $base 'AnswerFiles') -PathType Container)) {
            $script:afFolder = Join-Path $base 'AnswerFiles'; $script:afGiven = $Given
            $script:afRead = Read-AnswerFiles $script:afFolder
        }
    }
    catch { $script:afRead = @{ files = @(); more = 0; error = 'folder not read' } }
}
$wanted = @{}
foreach ($v in $vulns) { $wanted[$v] = $true }
$pickVulns = $false
$stamp = (Get-Date).ToUniversalTime().ToString('yyyyMMdd\THHmmss\Z')
$nowText = (Get-Date).ToUniversalTime().ToString('yyyy-MM-dd\THH:mm:ss\Z')
$facts.scanned = $false
$facts.why = ''
$facts.evaluate = ''
$facts.evaluate_version = ''
$facts.found_by = ''
$facts.older_copies = @()
$facts.acl_fix = $null
$facts.acl_fixed = $false
$facts.read = ''
$facts.scans = @()
$facts.os = ''
# 1.83.0 (the STIG full scan): remove - the folder of an earlier run of it, by its name only; copy_to 'auto' - one for this run
# Constrained Language Mode safe (Codex): Get-Item's own properties, never a .NET path method
$tempBase = [string]$env:TEMP
if (-not $tempBase) { $tempBase = [string]$env:TMP }
$removeDir = [string](Get-Setting 'remove' '')
if ($removeDir) {
    $facts.removed = $false
    $facts.why = 'not removed: ' + $removeDir + ' is not a folder of the STIG full scan right under TEMP'
    $item = Get-Item -LiteralPath $removeDir -Force -ErrorAction SilentlyContinue
    $base = if ($tempBase) { Get-Item -LiteralPath $tempBase -Force -ErrorAction SilentlyContinue } else { $null }
    # only the folder copy_to 'auto' makes: a real folder (no link or junction), site-stig-full-<32 hex>, right under TEMP
    # and its owner mark: the token this run's copy_to wrote in it (never another run's folder, or one made by hand)
    $token = [string](Get-Setting 'remove_token' '')
    $mark = if ($item -and $item.PSIsContainer) { Join-Path $item.FullName '.site-stig-owner' } else { '' }
    $owned = $token -cmatch '^[0-9a-f]{32}$' -and $mark -and (Test-Path -LiteralPath $mark -PathType Leaf) -and
             ([string](Get-Content -LiteralPath $mark -Raw -ErrorAction SilentlyContinue)).Trim() -ceq $token
    if ($item -and $base -and $owned -and $item.PSIsContainer -and -not $item.LinkType -and $item.Name -cmatch '^site-stig-full-[0-9a-f]{32}$' -and
        ([string]$item.Parent.FullName).TrimEnd('\', '/') -eq ([string]$base.FullName).TrimEnd('\', '/')) {
        Remove-Item -LiteralPath $item.FullName -Recurse -Force -ErrorAction SilentlyContinue
        $facts.removed = -not (Test-Path -LiteralPath $item.FullName)
        $facts.why = if ($facts.removed) { '' } else { 'not removed: ' + $item.FullName + ' could not be deleted' }
    }
    Write-Result
    exit 0
}
if ($onWindows) {
    try { $facts.os = [string](Get-CimInstance -ClassName Win32_OperatingSystem -ErrorAction Stop).Caption } catch { }
}
$CKL_RESULT = @{ notafinding = 'pass'; open = 'fail'; notapplicable = 'notapplicable'; notreviewed = 'notchecked' }
$CKL_SEV = @{ high = 'high'; medium = 'medium'; low = 'low'; cati = 'high'; catii = 'medium'; catiii = 'low' }

function Get-Plain($Text) { return ([string]$Text).ToLower() -replace '[^a-z]', '' }
function Get-Quoted($Text) { return "'" + ([string]$Text).Replace("'", "''") + "'" }
# a time read back from JSON: PowerShell 7 makes ISO times DateTime objects
function Get-TimeText($Value) {
    if ($Value -is [datetime]) { return $Value.ToUniversalTime().ToString('yyyy-MM-dd\THH:mm:ss\Z') }
    return [string]$Value
}
# an XML element's text ('' when it is empty or not there)
function Get-XText($Node) {
    if ($null -eq $Node) { return '' }
    if ($Node -is [string]) { return $Node }
    return [string]$Node.InnerText
}
function Get-Short([string] $Name) { return ($Name.Split('.')[0]).ToLower() }

# Evaluate-STIG.ps1 in a folder (or its Src\Evaluate-STIG, or an Evaluate-STIG folder in it), or the script itself
function Find-EvaluateIn([string] $Path) {
    if (-not $Path) { return '' }
    if (Test-Path -LiteralPath $Path -PathType Leaf) { return $Path }
    foreach ($sub in @('', 'Evaluate-STIG', (Join-Path 'Src' 'Evaluate-STIG'))) {
        $p = Join-Path $Path 'Evaluate-STIG.ps1'
        if ($sub) { $p = Join-Path (Join-Path $Path $sub) 'Evaluate-STIG.ps1' }
        if (Test-Path -LiteralPath $p -PathType Leaf) { return $p }
    }
    return ''
}

# The scheduled tasks that run Evaluate-STIG.ps1: the script, the folder it writes to (-OutputPath), and whether the
# task runs as SYSTEM (only an administrator can make such a task)
function Get-EvaluateTasks {
    $out = @()
    if (-not (Get-Command -Name Get-ScheduledTask -ErrorAction SilentlyContinue)) { return $out }
    foreach ($t in @(Get-ScheduledTask -ErrorAction SilentlyContinue)) {
        foreach ($a in @($t.Actions)) {
            $text = ([string]$a.Execute) + ' ' + ([string]$a.Arguments)
            if ($text -notmatch '(?i)evaluate-stig\.ps1') { continue }
            $script = ''
            $m = [regex]::Match($text, '(?i)((?:[a-z]:\\|\\\\)[^"'']*?evaluate-stig\.ps1)')
            if ($m.Success) { $script = $m.Groups[1].Value }
            $outPath = ''
            $o = [regex]::Match($text, '(?i)-OutputPath\s+(?:"([^"]+)"|''([^'']+)''|(\S+))')
            if ($o.Success) { $outPath = ($o.Groups[1].Value + $o.Groups[2].Value + $o.Groups[3].Value) }
            $system = ([string]$t.Principal.UserId -match '^(S-1-5-18|SYSTEM|NT AUTHORITY\\SYSTEM)$')
            $out += @(@{ task = ([string]$t.TaskPath + [string]$t.TaskName); script = $script; output = $outPath; system = $system })
        }
    }
    return $out
}

# A folder named Evaluate-STIG* with the script, at most $Depth levels down the local drives (or the folders given):
# [@{folder; script}]
function Search-Evaluate([int] $Depth) {
    $skip = @('Windows', '$Recycle.Bin', 'System Volume Information', 'Recovery', 'PerfLogs', 'AppData', 'WinSxS', 'Config.Msi', '.git', 'node_modules')
    $level = @($searchIn)
    if (-not $level.Count -and $onWindows) {
        $level = @(Get-PSDrive -PSProvider FileSystem -ErrorAction SilentlyContinue | Where-Object { [string]$_.Root -match '^[A-Za-z]:\\$' } | ForEach-Object { [string]$_.Root })
    }
    $found = @()
    $seen = 0
    for ($d = 0; $d -lt $Depth -and $level.Count -and $seen -lt 50000; $d++) {
        $next = @()
        foreach ($r in $level) {
            foreach ($c in @(Get-ChildItem -LiteralPath $r -Directory -Force -ErrorAction SilentlyContinue)) {
                $seen++
                if ($skip -contains $c.Name -or [string]$c.Attributes -match 'ReparsePoint') { continue }
                if ($c.Name -like 'Evaluate-STIG*') {
                    $s = Find-EvaluateIn $c.FullName
                    if ($s) { $found += @(@{ folder = $c.FullName; script = $s }); continue }
                }
                $next += @($c.FullName)
            }
        }
        $level = $next
    }
    return $found
}

# The checklists (.cklb, .ckl) under a folder, newest first: this server's own folder when there is one per server
# (Evaluate-STIG writes <OutputPath>\<computer>\Checklist), never its Previous folders
function Get-Checklists([string] $Root) {
    $base = $Root
    if ($me) {
        $mine = Join-Path $Root $me
        if (Test-Path -LiteralPath $mine -PathType Container) { $base = $mine }
    }
    return @(Get-ChildItem -LiteralPath $base -Recurse -File -Force -ErrorAction SilentlyContinue |
        Where-Object { @('.cklb', '.ckl') -contains ([string]$_.Extension).ToLower() -and $_.FullName -notmatch '[\\/]Previous[\\/]' } |
        Sort-Object -Property LastWriteTimeUtc -Descending)
}

# 1.77.1: whether an answer file set a rule - its key from the comment ("Evaluate-STIG answer file for Key 'NAME'"), and its
# file when the checklist names it (a CKL's <Evaluate-STIG><AnswerFile> comment in the VULN, a CKLB rule's evaluate-stig
# object) -> @{answered; key; file}. The comment itself is not kept.
function Get-AfOf([string] $Comments, [string] $File, [string] $Mod = '') {
    # 1.77.1c: set from a file = its marker with AFMod true, or Evaluate-STIG's own words ("Evaluate-STIG answer file for
    # Key '...'") - not any prose about answer files; a marker with AFMod false: the file did not set it
    $key = ''
    $said = [regex]::Match($Comments, "Evaluate-STIG answer file for Key '([^'\n]+)'")
    if ($said.Success) { $key = $said.Groups[1].Value }
    else { $kl = [regex]::Match($Comments, '(?im)^\s*Answer\s*Key\s*:\s*(\S+)\s*$'); if ($kl.Success) { $key = $kl.Groups[1].Value } }
    if ($File) { $File = ($File -replace '\\', '/').Split('/')[-1] }
    # 1.77.1e: the marker's AFMod decides whether or not it names a file - false: no answer file set it; true: one did
    # (its name, or not known); none (an older Evaluate-STIG): Evaluate-STIG's own words decide, and only then the file
    if ($Mod -match '^\s*(?i)(false|0|no)\s*$') { return @{ answered = $false; key = $key; file = '' } }
    if ($Mod -match '^\s*(?i)(true|1|yes)\s*$') { return @{ answered = $true; key = $key; file = [string]$File } }
    if (-not $said.Success) { $File = '' }
    return @{ answered = [bool]$said.Success; key = $key; file = [string]$File }
}

function Get-AfFileOfObject($Rule) {
    # -> @(file, afmod) of a CKLB rule's evaluate-stig object ('' '' when none)
    foreach ($p in @($Rule.PSObject.Properties)) {
        if ($p.Name -notmatch 'evaluate' -or $null -eq $p.Value -or $p.Value -isnot [System.Management.Automation.PSCustomObject]) { continue }
        $f = ''; $m = ''
        foreach ($q in @($p.Value.PSObject.Properties)) {
            $n = (($q.Name -replace '[-_ ]', '').ToLower())
            if ($n -in @('answerfile', 'afname') -and $q.Value) { $f = [string]$q.Value }
            if ($n -eq 'afmod') { $m = [string]$q.Value }
        }
        if ($f -or $m) { return @($f, $m) }     # 1.77.1e: AFMod alone is a marker too
    }
    return @('', '')
}

$AF_STATUS = @{ notafinding = 'NotAFinding'; open = 'Open'; notapplicable = 'Not_Applicable'; notreviewed = 'Not_Reviewed' }
function Get-AfStatus($Value) {
    # 1.77.1c: a status element's own text, through PowerShell's XML adapter: a plain text -> the known status, empty ->
    # ''; an element with elements in it (its InnerText would carry them) or an unknown word -> 'invalid status'
    if ($null -eq $Value) { return '' }
    if ($Value -isnot [string]) { return 'invalid status' }
    $t = $Value.Trim()
    if (-not $t) { return '' }
    $w = $AF_STATUS[(Get-Plain $t)]
    if ($w) { return $w }
    return 'invalid status'
}

# 1.77.1: the answer files in a folder - each one's name, size, SHA-256, time, STIGComments Name, Vuln IDs, keys and
# each key's ExpectedStatus / ValidTrueStatus / ValidFalseStatus; never its comments or code. Not Evaluate-STIG's own
# template; at most 200. A file with a DOCTYPE or entities is not parsed; the others with DTDs prohibited.
# 1.77.1e: XML helpers that Constrained Language Mode allows (no XPath, no .NET method of the XML types)
# A DTD is a DOCTYPE declaration in the prolog - before the root element; "<!DOCTYPE" in a comment or a text is none
function Test-XDtd([string] $Text) {
    # 1.77.1e (Codex): a scan, not a regex - each prolog token consumed once, to its FIRST end (no backtracking, no stall);
    # it stops at the root element (what follows - a comment or a finding's text - is never looked at), and goes to the
    # end of the input however many tokens (each step moves on). Characters compared by their code (ordinal: never the
    # culture's rules, under which an ignorable character could hide a delimiter); no [Math] or static calls (CLM)
    $i = 0; $n = $Text.Length
    if ($n -gt 0 -and [int]$Text[0] -eq 0xFEFF) { $i = 1 }
    while ($true) {
        while ($i -lt $n -and " `t`r`n".IndexOf($Text[$i]) -ge 0) { $i++ }
        if ($i -ge $n) { return $false }
        if (Test-XAt $Text $i '<?') { $e = Find-XEnd $Text ($i + 2) '?>'; if ($e -lt 0) { return $false }; $i = $e + 2; continue }
        if (Test-XAt $Text $i '<!--') { $e = Find-XEnd $Text ($i + 4) '-->'; if ($e -lt 0) { return $false }; $i = $e + 3; continue }
        return (Test-XAt $Text $i '<!DOCTYPE')
    }
}
# the text at position P is W, character by character (by code)
function Test-XAt([string] $T, [int] $P, [string] $W) {
    if ($P + $W.Length -gt $T.Length) { return $false }
    for ($q = 0; $q -lt $W.Length; $q++) { if ([int]$T[$P + $q] -ne [int]$W[$q]) { return $false } }
    return $true
}
# the first W at or after FROM (IndexOf of one char is ordinal), or -1
function Find-XEnd([string] $T, [int] $From, [string] $W) {
    # the first W at or after FROM, searched whole and ordinal in one call (Codex: no function call per character)
    return $T.IndexOf($W, $From, [StringComparison]::Ordinal)
}
# an element's own attribute - never a child element or the element's own name, as the XML adapter would give
function Get-XAttr($Node, [string] $Name) {
    # an element's own attribute: of no namespace, its name equal ordinal (never a prefixed meta:ID, never a name that
    # only compares equal linguistically) - through psbase, never a child element the XML adapter shows by that name
    if ($null -eq $Node) { return '' }
    foreach ($at in @($Node.psbase.Attributes)) {
        if ($null -ne $at -and -not [string]$at.psbase.NamespaceURI -and ([string]$at.psbase.LocalName).Equals($Name, [StringComparison]::Ordinal)) {
            return [string]$at.psbase.Value
        }
    }
    return ''
}
# 1.77.1e (Codex): an element of that exact name - no namespace, equal ordinal (as Linux's tag compare)
function Test-XName($Node, [string] $Name) {
    return ($null -ne $Node -and [string]$Node.psbase.NodeType -eq 'Element' -and -not [string]$Node.psbase.NamespaceURI -and
            ([string]$Node.psbase.LocalName).Equals($Name, [StringComparison]::Ordinal))
}
# every element of that name below a node (as Linux's iter), depth-first, at most 64 levels
function Find-XElems($Node, [string] $Name) {
    # every element of that name below a node, in document order (as Linux's iter) - walked with a stack of its own, no
    # recursion (PowerShell's call depth would cap it) and no depth cut-off; each match written out as found (Codex)
    if ($null -eq $Node) { return }
    $st = @{}; $top = 0
    $kids = @($Node.psbase.ChildNodes)
    for ($q = $kids.Count - 1; $q -ge 0; $q--) { $st[$top] = $kids[$q]; $top++ }
    while ($top -gt 0) {
        $top--; $c = $st[$top]; $st.Remove($top)
        if ($null -eq $c -or [string]$c.psbase.NodeType -ne 'Element') { continue }
        if (Test-XName $c $Name) { $c }
        $kids = @($c.psbase.ChildNodes)
        for ($q = $kids.Count - 1; $q -ge 0; $q--) { $st[$top] = $kids[$q]; $top++ }
    }
}
# 1.77.1 (Codex P1): the element children of that name of a node - its own, never one inside a comment's or a
# ValidationCode's markup (a Vuln of STIGComments, an AnswerKey of its Vuln)
function Get-XKids($Node, [string] $Name) {
    if ($null -eq $Node) { return }
    foreach ($c in @($Node.psbase.ChildNodes)) { if (Test-XName $c $Name) { $c } }
}
# a status: the text of the first child element of that name; one with elements in it: 'invalid status'
function Get-XStatus($Node, [string] $Name) {
    foreach ($c in @($Node.psbase.ChildNodes)) {
        if (-not (Test-XName $c $Name)) { continue }
        foreach ($g in @($c.psbase.ChildNodes)) { if ($null -ne $g -and [string]$g.psbase.NodeType -eq 'Element') { return 'invalid status' } }
        return (Get-AfStatus ([string]$c.psbase.InnerText))
    }
    return ''
}

# every U+FFFD in the text is one the file holds as written (the bytes EF BF BD as many times) - else one was a byte that
# is not UTF-8. Only when the text has one (rare): the bytes read and counted
function Test-OnlyWrittenFffd([string] $Path, [string] $Text) {
    # 1.77.1e (Codex): the bytes read in chunks of 64 KiB (Windows PowerShell 5.1 boxes each byte: never the whole file at
    # once), the last two bytes of a chunk carried to the next
    $want = $Text.Split([char]0xFFFD).Count - 1
    $have = 0; $carry = @()
    if ($PSVersionTable.PSVersion.Major -ge 6) { $chunks = Get-Content -LiteralPath $Path -AsByteStream -ReadCount 65536 -ErrorAction Stop }
    else { $chunks = Get-Content -LiteralPath $Path -Encoding Byte -ReadCount 65536 -ErrorAction Stop }
    foreach ($ch in $chunks) {
        $buf = @($carry) + @($ch); $x = 0
        while ($x -le $buf.Count - 3) {
            if ($buf[$x] -eq 0xEF -and $buf[$x + 1] -eq 0xBF -and $buf[$x + 2] -eq 0xBD) { $have++; $x += 3 } else { $x++ }
        }
        $carry = $(if ($x -lt $buf.Count) { @($buf[$x..($buf.Count - 1)]) } else { @() })
    }
    return ($have -eq $want)
}

function Read-AnswerFiles([string] $Folder, [bool] $Named = $false) {
    $out = @(); $more = 0
    if (-not $Folder -or -not (Test-Path -LiteralPath $Folder -PathType Container)) {
        # 1.77.1e: a folder given (-AFPath) that is not there, or not a folder: said - never shown as an empty one
        return @{ files = @(); more = 0; error = $(if ($Named -and $Folder) { 'folder not read: not found or not a folder' } else { '' }) }
    }
    try {
        $names = @(Get-ChildItem -LiteralPath $Folder -File -ErrorAction Stop | Where-Object {
            $_.Name.ToLower().EndsWith('.xml') -and $_.Name.ToLower() -ne 'answerfile_template.xml' } | Sort-Object -Property Name)
    } catch { return @{ files = @(); more = 0; error = 'folder not read' } }
    if ($names.Count -gt 200) { $more = $names.Count - 200; $names = $names[0..199] }
    foreach ($f in $names) {
        $one = @{ name = $f.Name; size = [int64]$f.Length; sha256 = ''; modified = $f.LastWriteTimeUtc.ToString('yyyy-MM-dd\THH:mm:ss\Z')
                  stig = ''; keys = @(); vulns = @{}; error = '' }
        try {
            if ($f.Length -gt 20MB) { $one.error = 'larger than 20 MB - not read'; $out += @($one); continue }
            # 1.77.1 (Codex P1): read where it is - no copy written anywhere; its hash taken before and after its bytes and
            # text are read: a file that changed meanwhile is "not read: changed while read" (cmdlets only: Constrained
            # Language Mode)
            $snap = $f.FullName
            try {
                if ([int64](Get-Item -LiteralPath $snap -ErrorAction Stop).Length -gt 20MB) { $one.error = 'larger than 20 MB - not read'; $out += @($one); continue }
                $one.sha256 = ([string](Get-FileHash -LiteralPath $snap -Algorithm SHA256 -ErrorAction Stop).Hash).ToLower()
                # UTF-8 (or ASCII) only - another encoding is refused, never decoded; a DTD is refused before it is read
                if ($PSVersionTable.PSVersion.Major -ge 6) { $h4 = @(Get-Content -LiteralPath $snap -AsByteStream -TotalCount 4 -ErrorAction Stop) }
                else { $h4 = @(Get-Content -LiteralPath $snap -Encoding Byte -TotalCount 4 -ErrorAction Stop) }
                if (($h4.Count -ge 2 -and (($h4[0] -eq 0xFF -and $h4[1] -eq 0xFE) -or ($h4[0] -eq 0xFE -and $h4[1] -eq 0xFF))) -or ($h4 -contains 0)) {
                    $one.error = 'not read: not UTF-8'; $out += @($one); continue
                }
                $text = Get-Content -LiteralPath $snap -Raw -Encoding UTF8 -ErrorAction Stop
                if ($null -eq $text) { $text = '' }         # an empty file: nothing at all, not ''
                $text = [string]$text
                # a byte that is not UTF-8 was read as U+FFFD (the cmdlet does not stop on it): not UTF-8, not read; a
                # U+FFFD written in the file (EF BF BD) is a character like any other - only the bytes tell them apart
                if ($text.Contains([string][char]0xFFFD) -and -not (Test-OnlyWrittenFffd $snap $text)) { $one.error = 'not read: not UTF-8'; $out += @($one); continue }
                if (([string](Get-FileHash -LiteralPath $snap -Algorithm SHA256 -ErrorAction Stop).Hash).ToLower() -ne $one.sha256) {
                    $one.error = 'not read: changed while read'; $out += @($one); continue
                }
            } finally { }
            $em = [regex]::Match($text, '^\uFEFF?\s*<\?xml[^>]*?encoding\s*=\s*["'']([^"'']*)["'']')
            if ($em.Success -and @('utf-8', 'utf8', 'us-ascii', 'ascii') -notcontains $em.Groups[1].Value.Trim().ToLower()) {
                $one.error = 'not read: not UTF-8'; $out += @($one); continue
            }
            if (Test-XDtd $text) { $one.error = 'not read: has a DTD'; $out += @($one); continue }
            if (-not $text.Trim()) { $one.error = 'not read: XML error at line 1, col 1'; $out += @($one); continue }
            $doc = [xml]$text
            $root = $doc.psbase.DocumentElement
            if ($null -eq $root) { $one.error = 'not read: XML error at line 1, col 1'; $out += @($one); continue }
            # 1.77.1e: STIGComments wherever it is (a wrapper around it too), as on Linux; attributes only
            $sc = $(if (Test-XName $root 'STIGComments') { $root } else { @(Find-XElems $root 'STIGComments')[0] })
            $one.stig = Get-XAttr $sc 'Name'
            $keys = @{}
            foreach ($vn in @(Get-XKids $(if ($null -ne $sc) { $sc } else { $root }) 'Vuln')) {
                $vid = (Get-XAttr $vn 'ID').Trim()
                if (-not $vid) { continue }
                foreach ($kn in @(Get-XKids $vn 'AnswerKey')) {
                    $kname = (Get-XAttr $kn 'Name').Trim()
                    if ($kname) { $keys[$kname] = $true }
                    if (-not $one.vulns.ContainsKey($vid)) { $one.vulns[$vid] = @{} }
                    $one.vulns[$vid][$kname] = @((Get-XStatus $kn 'ExpectedStatus'), (Get-XStatus $kn 'ValidTrueStatus'), (Get-XStatus $kn 'ValidFalseStatus'))
                }
            }
            $one.keys = @($keys.psbase.Keys | Sort-Object)
        }
        catch {
            # 1.77.1c: where, never what the file says
            if (-not $one.error) {
                $x = $_.Exception
                while ($null -ne $x -and $x -isnot [System.Xml.XmlException] -and $null -ne $x.InnerException) { $x = $x.InnerException }
                if ($x -is [System.Xml.XmlException]) {
                    if ([string]$x.Message -match 'DTD') { $one.error = 'not read: has a DTD' }
                    else { $one.error = 'not read: XML error at line ' + $x.LineNumber + ', col ' + $x.LinePosition }
                } else { $one.error = 'not read' }
            }
        }
        $out += @($one)
    }
    return @{ files = $out; more = $more; error = '' }
}

function New-Rule($Rule, $V, $StigId, $Severity, $Title, $Status, $Details, $Check, $Fix, $Af = $null) {
    $res = $CKL_RESULT[(Get-Plain $Status)]
    if (-not $res) { $res = 'notchecked' }
    $sev = $CKL_SEV[(Get-Plain $Severity)]
    if (-not $sev) { $sev = '' }
    # 1.73.0: DISA's check text and fix text, as the checklist carries them (the report shows them for a fail)
    if ($null -eq $Af) { $Af = @{ answered = $false; key = ''; file = '' } }
    return @{ rule = [string]$Rule; v = [string]$V; stigid = [string]$StigId; severity = $sev; title = [string]$Title; result = $res; details = [string]$Details
              check_text = [string]$Check; fix_text = [string]$Fix; af = $Af }
}

# A checklist -> its STIGs: @{stig_id, title, version, release, host, site, instance, rules}
function Read-Checklist([string] $Path) {
    $text = Get-Content -LiteralPath $Path -Raw -Encoding UTF8
    $out = @()
    if ($text.TrimStart().StartsWith('{')) {
        $d = ConvertFrom-Json -InputObject $text
        $hostName = ''; $site = ''; $inst = ''
        $t = $d.target_data
        if ($null -ne $t) {
            $hostName = [string]$t.host_name
            if ([string]$t.is_web_database -eq 'True' -or [string]$t.is_web_database -eq 'true') { $site = [string]$t.web_db_site; $inst = [string]$t.web_db_instance }
        }
        foreach ($s in @($d.stigs)) {
            if ($null -eq $s) { continue }
            $rules = @()
            foreach ($r in @($s.rules)) {
                if ($null -eq $r) { continue }
                $fo = @('', '')
                try { $fo = @(Get-AfFileOfObject $r) } catch { $fo = @('', '') }
                $rules += @(New-Rule $r.rule_id $r.group_id $r.rule_version $r.severity $r.rule_title $r.status $r.finding_details $r.check_content $r.fix_text `
                                     (Get-AfOf ([string]$r.comments) ([string]$fo[0]) ([string]$fo[1])))
            }
            $title = [string]$s.display_name
            if (-not $title) { $title = [string]$s.stig_name }
            $out += @(@{ stig_id = [string]$s.stig_id; title = $title; version = [string]$s.version; release = [string]$s.release_info
                    host = $hostName; site = $site; instance = $inst; rules = $rules })
        }
        return $out
    }
    if (Test-XDtd $text) { throw 'checklist not read: has a DTD' }       # 1.77.1d/e: as on Linux
    $x = [xml]$text
    $hostName = ''; $site = ''; $inst = ''
    $asset = $x.CHECKLIST.ASSET
    if ($null -ne $asset) {
        $hostName = Get-XText $asset.HOST_NAME
        if ((Get-XText $asset.WEB_OR_DATABASE) -eq 'true') { $site = Get-XText $asset.WEB_DB_SITE; $inst = Get-XText $asset.WEB_DB_INSTANCE }
    }
    foreach ($ist in @($x.CHECKLIST.STIGS.iSTIG)) {
        if ($null -eq $ist) { continue }
        $info = @{}
        foreach ($sd in @($ist.STIG_INFO.SI_DATA)) { if ($null -ne $sd) { $info[(Get-XText $sd.SID_NAME)] = Get-XText $sd.SID_DATA } }
        $rules = @()
        foreach ($v in @($ist.VULN)) {
            if ($null -eq $v) { continue }
            $a = @{}
            foreach ($sd in @($v.STIG_DATA)) {
                $k = Get-XText $sd.VULN_ATTRIBUTE
                if (-not $a.ContainsKey($k)) { $a[$k] = Get-XText $sd.ATTRIBUTE_DATA }
            }
            # 1.77.1c: the VULN's own comments, through its child nodes (no XPath: Constrained Language Mode refuses it);
            # the marker is optional - an error here never fails the scan
            $afFile = ''; $afMod = ''; $afSeen = $false
            try {
                foreach ($cn in @($v.psbase.ChildNodes)) {
                    if ([string]$cn.psbase.NodeType -ne 'Comment') { continue }
                    # 1.77.1e: Evaluate-STIG's marker, its file and its AFMod each read alone (either may be missing)
                    $cv = [string]$cn.psbase.Value
                    if ($afSeen -or $cv -notmatch '^\s*<Evaluate-STIG>') { continue }
                    $afSeen = $true
                    $mm = [regex]::Match($cv, '<AnswerFile>([^<]*)</AnswerFile>')
                    if ($mm.Success) { $afFile = $mm.Groups[1].Value }
                    $md = [regex]::Match($cv, '<AFMod>([^<]*)</AFMod>')
                    if ($md.Success) { $afMod = $md.Groups[1].Value }
                }
            } catch { $afFile = ''; $afMod = '' }
            $rules += @(New-Rule $a['Rule_ID'] $a['Vuln_Num'] $a['Rule_Ver'] $a['Severity'] $a['Rule_Title'] (Get-XText $v.STATUS) (Get-XText $v.FINDING_DETAILS) $a['Check_Content'] $a['Fix_Text'] `
                                 (Get-AfOf (Get-XText $v.COMMENTS) $afFile $afMod))
        }
        $out += @(@{ stig_id = [string]$info['stigid']; title = [string]$info['title']; version = [string]$info['version']; release = [string]$info['releaseinfo']
                host = $hostName; site = $site; instance = $inst; rules = $rules })
    }
    return $out
}

# version 2, release_info 'Release: 4 Benchmark Date: ...' -> V2R4
function Get-StigVersion($S) {
    $v = ([string]$S.version) -replace '\D', ''
    $m = [regex]::Match([string]$S.release, 'Release:\s*(\d+)')
    if ($v -and $m.Success) { return 'V' + $v + 'R' + $m.Groups[1].Value }
    $m = [regex]::Match(([string]$S.title) + ' ' + ([string]$S.release), '\bV(\d+)R(\d+)\b')
    if ($m.Success) { return 'V' + $m.Groups[1].Value + 'R' + $m.Groups[2].Value }
    return ''
}

function Get-Label($S) {
    $t = ([string]$S.title) -replace '\s*Security Technical Implementation Guide\s*$', '' -replace '\s*STIG\s*$', ''
    if (-not $t) { $t = [string]$S.stig_id }
    if ($S.site -or $S.instance) { $t = $t + ' - ' + (@($S.site, $S.instance) | Where-Object { $_ }) -join ' / ' }
    return $t
}

# What Evaluate-STIG printed: the checklists its own schema check moved away, its checks that failed, its log
function Get-EvaluateSaid([string] $Text) {
    $where = ''
    # \s+: Windows PowerShell 5.1 can wrap the line before the folder
    $m = [regex]::Match($Text, '(?im)Moving to\s+((?:[a-z]:\\|\\\\|/)[^''\r\n]*?)\.?\s*$')
    if ($m.Success) { $where = $m.Groups[1].Value.TrimEnd('\', '/') }
    $rejected = @()
    if ($where) {
        foreach ($b in [regex]::Matches($Text, '(?i)''([^''\r\n]+\.cklb?)''\s*:\s*failed schema validation')) {
            $rejected += @(Join-Path $where (Split-Path -Leaf $b.Groups[1].Value))
        }
    }
    $failed = @([regex]::Matches($Text, '(?i)\(Get-V(\d+)\)\s*:\s*Failed') | ForEach-Object { 'V-' + $_.Groups[1].Value } | Sort-Object -Unique)
    $log = ''
    if ($where) {
        $l = Join-Path (Split-Path -Parent $where) 'Evaluate-STIG.log'
        if (Test-Path -LiteralPath $l -PathType Leaf) { $log = $l }
    }
    $lines = @(($Text -split "`r?`n") | Where-Object { $_ -match '(?i)error|failed|total checklists' } | ForEach-Object { $_.Trim() })
    return @{ rejected = $rejected; failed = $failed; log = $log; lines = $lines }
}

# Run Evaluate-STIG into $OutDir: a small script in $Work runs it with every line it prints going to a file, as
# SYSTEM in a one-time scheduled task (run_as: task - outside the WinRM session and its memory quota), or as a
# process of this session (run_as: direct) -> @{ code; said; timed_out; how }
function Invoke-Evaluate([string] $Script, [string] $OutDir, [string] $Work) {
    $log = Join-Path $Work 'evaluate.txt'
    $codeFile = Join-Path $Work 'exit.txt'
    $wrapper = Join-Path $Work 'run.ps1'
    $call = @('&', (Get-Quoted $Script), '-Output', (Get-Quoted $output), '-OutputPath', (Get-Quoted $OutDir))
    if ($select.Count) { $call += @('-SelectSTIG', ((@($select | ForEach-Object { Get-Quoted $_ })) -join ',')) }
    if ($exclude.Count) { $call += @('-ExcludeSTIG', ((@($exclude | ForEach-Object { Get-Quoted $_ })) -join ',')) }
    if ($pickVulns) { $call += @('-SelectVuln', ((@($vulns | ForEach-Object { Get-Quoted $_ })) -join ',')) }
    foreach ($a in $extra) {
        if ([string]$a -match '^-[A-Za-z]\w*$') { $call += @([string]$a) } else { $call += @(Get-Quoted $a) }
    }
    $body = @(
        '$ErrorActionPreference = ''Continue''',
        '$global:LASTEXITCODE = 0',
        ('Set-Location -LiteralPath ' + (Get-Quoted (Split-Path -Parent $Script))),
        # each line as text: *> into a file wraps them at the console's width in Windows PowerShell 5.1
        ('try { ' + ($call -join ' ') + ' *>&1 | ForEach-Object { [string]$_ } | Set-Content -LiteralPath ' + (Get-Quoted $log) + ' -Encoding UTF8; $c = $LASTEXITCODE }'),
        ('catch { Add-Content -LiteralPath ' + (Get-Quoted $log) + ' -Value ([string]$_); $c = 1 }'),
        'if ($null -eq $c) { $c = 0 }',
        ('Set-Content -LiteralPath ' + (Get-Quoted $codeFile) + ' -Value $c')
    )
    Set-Content -LiteralPath $wrapper -Value $body -Encoding UTF8
    $shell = $shellSet
    if (-not $shell -and $onWindows) { $shell = Join-Path ([string]$env:SystemRoot) 'System32\WindowsPowerShell\v1.0\powershell.exe' }
    if (-not $shell) { $shell = (Get-Process -Id $PID).Path }
    $r = @{ code = -1; said = ''; timed_out = $false; how = '' }
    $t0 = Get-Date
    if ($runAs -eq 'task' -and $onWindows -and (Get-Command -Name Register-ScheduledTask -ErrorAction SilentlyContinue)) {
        $r.how = 'a scheduled task as SYSTEM'
        $name = 'site-automation STIG scan ' + (Split-Path -Leaf $Work)
        $action = New-ScheduledTaskAction -Execute $shell -Argument ('-NoProfile -NonInteractive -ExecutionPolicy Bypass -File "' + $wrapper + '"')
        $principal = New-ScheduledTaskPrincipal -UserId 'SYSTEM' -LogonType ServiceAccount -RunLevel Highest
        $settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit (New-TimeSpan -Seconds ($timeout + 120)) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
        Register-ScheduledTask -TaskName $name -TaskPath '\' -Action $action -Principal $principal -Settings $settings -ErrorAction Stop | Out-Null
        try {
            Start-ScheduledTask -TaskName $name -TaskPath '\'
            while (-not (Test-Path -LiteralPath $codeFile)) {
                Start-Sleep -Seconds 5
                $secs = ((Get-Date) - $t0).TotalSeconds
                if ($secs -gt $timeout) { $r.timed_out = $true; break }
                $state = [string](Get-ScheduledTask -TaskName $name -TaskPath '\' -ErrorAction SilentlyContinue).State
                if ($secs -gt 30 -and $state -ne 'Running' -and $state -ne 'Queued') { break }
            }
            if (Test-Path -LiteralPath $codeFile) { $r.code = [int]([string](Get-Content -LiteralPath $codeFile -Raw)).Trim() }
            else {
                $info = Get-ScheduledTaskInfo -TaskName $name -TaskPath '\' -ErrorAction SilentlyContinue
                if ($null -ne $info) { $r.code = [int64]$info.LastTaskResult }
                Stop-ScheduledTask -TaskName $name -TaskPath '\' -ErrorAction SilentlyContinue
            }
        }
        finally { Unregister-ScheduledTask -TaskName $name -TaskPath '\' -Confirm:$false -ErrorAction SilentlyContinue }
    }
    else {
        $r.how = 'this session'
        $p = Start-Process -FilePath $shell -ArgumentList @('-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-File', ('"' + $wrapper + '"')) -NoNewWindow -PassThru
        Wait-Process -Id $p.Id -Timeout $timeout -ErrorAction SilentlyContinue
        if (Get-Process -Id $p.Id -ErrorAction SilentlyContinue) {
            $r.timed_out = $true
            Stop-Process -Id $p.Id -Force -ErrorAction SilentlyContinue
        }
        if (Test-Path -LiteralPath $codeFile) { $r.code = [int]([string](Get-Content -LiteralPath $codeFile -Raw)).Trim() }
    }
    if (Test-Path -LiteralPath $log) { $r.said = [string](Get-Content -LiteralPath $log -Raw) }
    return $r
}

# Why a script found (not set) is not run as SYSTEM: '' when only SYSTEM and the Administrators own and can change
# its folder and everything in it, and no folder above lets anyone else replace it
function Get-NotSafe([string] $Folder) {
    if (-not $aclOn) { return 'its permissions cannot be read here' }
    return (Get-ChangeableBy $Folder @())
}

# 1.148.4: Read Evaluate-STIG's version from Evaluate-STIG.ps1 or its module manifest ('' when unknown)
function Get-EvaluateVersion([string] $Script) {
    if (-not $Script -or -not (Test-Path -LiteralPath $Script -PathType Leaf)) { return '' }
    $folder = Split-Path -Parent $Script
    $reHeader = '(?im)^[ \t]*#[ \t#]*Version\s*:\s*v?([0-9]+(?:\.[0-9]+)+)'
    $reVar = '(?i)\$(?:EvaluateStigVersion|ScriptVersion|Version)\s*=\s*[''"]v?([0-9]+(?:\.[0-9]+)+)[''"]'
    $reMod = '(?im)^[ \t]*ModuleVersion\s*=\s*[''"]v?([0-9]+(?:\.[0-9]+)+)[''"]'
    try {
        $head = (@(Get-Content -LiteralPath $Script -TotalCount 200 -ErrorAction SilentlyContinue) -join "`n")
        $m = [regex]::Match($head, $reHeader)
        if ($m.Success) { return $m.Groups[1].Value }
        $m = [regex]::Match($head, $reVar)
        if ($m.Success) { return $m.Groups[1].Value }
    } catch { }
    $psdPaths = @()
    foreach ($rel in @('Evaluate-STIG.psd1', (Join-Path 'Modules' (Join-Path 'Master_Functions' 'Master_Functions.psd1')))) {
        $p = Join-Path $folder $rel
        if (Test-Path -LiteralPath $p -PathType Leaf) { $psdPaths += @($p) }
    }
    $modDir = Join-Path $folder 'Modules'
    if (Test-Path -LiteralPath $modDir -PathType Container) {
        foreach ($f in @(Get-ChildItem -LiteralPath $modDir -Filter '*.psd1' -Recurse -File -ErrorAction SilentlyContinue | Sort-Object -Property FullName)) {
            if ($psdPaths -notcontains $f.FullName) { $psdPaths += @($f.FullName) }
        }
    }
    foreach ($p in $psdPaths) {
        try {
            $txt = [string](Get-Content -LiteralPath $p -Raw -ErrorAction SilentlyContinue)
            $m = [regex]::Match($txt, $reMod)
            if ($m.Success) { return $m.Groups[1].Value }
        } catch { }
    }
    $fn = Split-Path -Leaf $folder
    $m = [regex]::Match($fn, '(?i)Evaluate-STIG[ _-]?v?([0-9]+(?:\.[0-9]+)+)')
    if ($m.Success) { return $m.Groups[1].Value }
    return ''
}

function ConvertTo-VersionKey([string] $Ver) {
    $v = ([string]$Ver).Trim().TrimStart('v', 'V')
    if ($v -notmatch '^\d+(?:\.\d+)*$') { return @() }
    $parts = @($v.Split('.') | ForEach-Object { [int]$_ })
    while ($parts.Count -gt 1 -and $parts[$parts.Count - 1] -eq 0) {
        $parts = @($parts[0..($parts.Count - 2)])
    }
    return $parts
}

function Compare-VersionKey($A, $B) {
    $aa = @($A); $bb = @($B)
    if ($aa.Count -eq 0 -and $bb.Count -eq 0) { return 0 }
    if ($aa.Count -gt 0 -and $bb.Count -eq 0) { return 1 }
    if ($aa.Count -eq 0 -and $bb.Count -gt 0) { return -1 }
    $n = $aa.Count; if ($bb.Count -gt $n) { $n = $bb.Count }
    for ($i = 0; $i -lt $n; $i++) {
        $x = $(if ($i -lt $aa.Count) { [int]$aa[$i] } else { 0 })
        $y = $(if ($i -lt $bb.Count) { [int]$bb[$i] } else { 0 })
        if ($x -gt $y) { return 1 }
        if ($x -lt $y) { return -1 }
    }
    return 0
}

function Compare-EvaluateCandidate($A, $B) {
    $vc = Compare-VersionKey (ConvertTo-VersionKey $A.version) (ConvertTo-VersionKey $B.version)
    if ($vc -ne 0) { return $vc }
    $tsA = $(if ($A.task_system) { 2 } elseif ($A.from_task) { 1 } else { 0 })
    $tsB = $(if ($B.task_system) { 2 } elseif ($B.from_task) { 1 } else { 0 })
    if ($tsA -ne $tsB) { return $(if ($tsA -gt $tsB) { 1 } else { -1 }) }
    if ([int64]$A.mtime -ne [int64]$B.mtime) { return $(if ([int64]$A.mtime -gt [int64]$B.mtime) { 1 } else { -1 }) }
    $pA = ([string]$A.script).ToLower()
    $pB = ([string]$B.script).ToLower()
    if ($pA -lt $pB) { return 1 }
    if ($pA -gt $pB) { return -1 }
    return 0
}

# Pick ONE Evaluate-STIG candidate (newest version wins); return @{ chosen; older }
function Select-EvaluateCandidate($Candidates) {
    $byKey = @{}
    $order = @()
    foreach ($c in @($Candidates)) {
        if (-not $c -or -not $c.script) { continue }
        $k = (([string]$c.script).Trim().TrimEnd('\', '/') -replace '/', '\').ToLower()
        if ($byKey.ContainsKey($k)) {
            $prev = $byKey[$k]
            if ($c.task_system -and -not $prev.task_system) { $byKey[$k] = $c }
            elseif ($c.from_task -and -not $prev.from_task) { $byKey[$k] = $c }
            continue
        }
        $byKey[$k] = $c
        $order += @($k)
    }
    $list = @($order | ForEach-Object { $byKey[$_] })
    if (-not $list.Count) { return @{ chosen = $null; older = @() } }
    $best = $list[0]
    for ($i = 1; $i -lt $list.Count; $i++) {
        if ((Compare-EvaluateCandidate $list[$i] $best) -gt 0) { $best = $list[$i] }
    }
    $older = @()
    foreach ($c in $list) {
        if ($c.script -eq $best.script) { continue }
        $vl = $(if ($c.version) { $c.version } else { 'unknown version' })
        $older += @(@{
            path = $c.folder
            script = $c.script
            version = $c.version
            note = ('older copy at ' + $c.folder + ' (' + $vl + ') - not used; remove it')
        })
    }
    return @{ chosen = $best; older = $older }
}

# 1.148.4: Inspect permissions of $Folder (and its contents without following reparse points) separately from parent folders
function Get-FolderSafety([string] $Folder) {
    $res = @{ safe = $false; inside = ''; above = ''; reparse = ''; error = ''; summary = '' }
    if (-not $aclOn) {
        $res.error = 'its permissions cannot be read here'
        $res.summary = $res.error
        return $res
    }
    try {
        $rootItem = Get-Item -LiteralPath $Folder -Force -ErrorAction Stop
        if ([string]$rootItem.Attributes -match 'ReparsePoint') {
            $res.reparse = $rootItem.FullName
            $res.summary = ($rootItem.FullName + ': symbolic link or junction (not modified)')
            return $res
        }
        $insideIssues = @()
        $seenWho = @{}
        $queue = @($rootItem)
        $idx = 0
        while ($idx -lt $queue.Count) {
            $it = $queue[$idx]; $idx++
            if ([string]$it.Attributes -match 'ReparsePoint') {
                $res.reparse = $it.FullName
                $res.summary = ($it.FullName + ': symbolic link or junction inside folder (not modified)')
                return $res
            }
            $w = Get-SddlOthers ([string](Get-Acl -LiteralPath $it.FullName).Sddl) $RIGHTS_WRITE @()
            if ($w -and -not $seenWho.ContainsKey($w)) {
                $seenWho[$w] = $true
                if ($insideIssues.Count -lt 5) { $insideIssues += @([string]$it.FullName + ': ' + $w) }
            }
            if ($it.PSIsContainer) {
                foreach ($ch in @(Get-ChildItem -LiteralPath $it.FullName -Force -ErrorAction Stop)) {
                    $queue += @($ch)
                }
            }
        }
        $res.inside = ($insideIssues -join '; ')
        $up = Split-Path -Parent $Folder
        while ($up) {
            $above = Split-Path -Parent $up
            $mask = $RIGHTS_SWAP
            if ($above) { $mask = $mask -bor 65536 }
            $w = Get-SddlOthers ([string](Get-Acl -LiteralPath $up).Sddl) $mask @()
            if ($w) { $res.above = ($up + ': ' + $w); break }
            $up = $above
        }
    }
    catch {
        $res.error = ('its permissions could not be read: ' + [string]$_.Exception.Message)
        $res.summary = $res.error
        return $res
    }
    $parts = @($res.inside, $res.above) | Where-Object { $_ }
    $res.summary = ($parts -join '; ')
    $res.safe = (-not $res.inside -and -not $res.above -and -not $res.reparse -and -not $res.error)
    return $res
}

# Never touch anything outside the chosen Evaluate-STIG folder (refuse drive roots, reparse points, and shared OS roots)
function Test-SafeToFixFolder([string] $Folder) {
    if (-not $Folder -or -not (Test-Path -LiteralPath $Folder -PathType Container)) { return 'folder not found' }
    $item = Get-Item -LiteralPath $Folder -Force -ErrorAction SilentlyContinue
    if (-not $item -or -not $item.PSIsContainer) { return 'not a folder' }
    if ([string]$item.Attributes -match 'ReparsePoint') { return 'symbolic link or junction' }
    $full = ([string]$item.FullName).TrimEnd('\', '/')
    $parent = Split-Path -Parent $full
    if (-not $parent) { return 'drive root' }
    $protected = @()
    foreach ($p in @($env:SystemRoot, $env:ProgramData, $env:ProgramFiles, ${env:ProgramFiles(x86)}, $env:TEMP, $env:TMP, $env:PUBLIC, '/tmp', '/var', '/etc', '/usr', '/home')) {
        if ($p) { $protected += @(([string]$p).TrimEnd('\', '/').ToLower()) }
    }
    if ($env:SystemDrive) {
        $protected += @((Join-Path ([string]$env:SystemDrive + '\') 'Users').TrimEnd('\', '/').ToLower())
    }
    if ($protected -contains $full.ToLower()) { return ('protected system folder ' + $full) }
    return ''
}

$SDDL_ALIAS_SID = @{
    WD = 'S-1-1-0'; AU = 'S-1-5-11'; IU = 'S-1-5-4'; AN = 'S-1-5-7'
    BG = 'S-1-5-32-546'; PU = 'S-1-5-32-547'; NO = 'S-1-5-32-556'; SO = 'S-1-5-32-549'
    BO = 'S-1-5-32-551'; PO = 'S-1-5-32-550'; AO = 'S-1-5-32-548'; CO = 'S-1-3-0'; OW = 'S-1-3-4'
    LS = 'S-1-5-19'; NS = 'S-1-5-20'; BU = 'S-1-5-32-545'; SY = 'S-1-5-18'; BA = 'S-1-5-32-544'
}

# 1.148.4: Lock down ONLY the chosen Evaluate-STIG folder and its contents using language-independent SIDs:
# owner = Administrators (S-1-5-32-544); ACL = SYSTEM (S-1-5-18) Full, Administrators Full, Users (S-1-5-32-545) ReadAndExecute,
# inheritance off, applied to the folder and everything in it (never touching anything outside $Folder).
function Repair-EvaluateAcl([string] $Folder) {
    # 1. Owner -> Administrators (S-1-5-32-544) on folder and everything in it (/L: never follow symlinks)
    Invoke-Native 'icacls.exe' @($Folder, '/setowner', '*S-1-5-32-544', '/T', '/C', '/L', '/Q') | Out-Null
    # 2. Root folder ACL: inheritance off, SYSTEM Full, Administrators Full, Users ReadAndExecute
    Invoke-Native 'icacls.exe' @($Folder, '/inheritance:r', '/grant:r', '*S-1-5-18:(OI)(CI)F', '*S-1-5-32-544:(OI)(CI)F', '*S-1-5-32-545:(OI)(CI)RX', '/L', '/Q') | Out-Null
    # In FullLanguage on Windows, replace the DACL atomically via Set-Acl + SDDL so any other explicit ACEs (e.g. DA/DU) are stripped too
    if ($fullLanguage -and $onWindows -and (Get-Command -Name Set-Acl -ErrorAction SilentlyContinue)) {
        try {
            $sd = Get-Acl -LiteralPath $Folder -ErrorAction Stop
            $sd.SetSecurityDescriptorSddlForm('O:BAD:P(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)(A;OICI;0x1200a9;;;BU)')
            Set-Acl -LiteralPath $Folder -AclObject $sd -ErrorAction Stop
        } catch { }
    }
    # Remove any remaining non-target explicit trustee ACEs on $Folder (Constrained Language Mode / fallback)
    try {
        $sddl = [string](Get-Acl -LiteralPath $Folder -ErrorAction Stop).Sddl
        $d = [regex]::Match($sddl, 'D:[A-Z]*((?:\([^)]*\))*)')
        if ($d.Success) {
            $keep = @('SY', 'BA', 'BU', 'S-1-5-18', 'S-1-5-32-544', 'S-1-5-32-545')
            $rmSeen = @{}
            foreach ($ace in [regex]::Matches($d.Groups[1].Value, '\(([^)]*)\)')) {
                $p = @($ace.Groups[1].Value -split ';')
                if ($p.Count -lt 6) { continue }
                $tr = $p[5]
                if ($keep -contains $tr) { continue }
                $sid = $(if ($tr -match '^S-1-[0-9-]+$') { $tr } elseif ($SDDL_ALIAS_SID.ContainsKey($tr)) { $SDDL_ALIAS_SID[$tr] } else { '' })
                if ($sid -and -not $rmSeen.ContainsKey($sid)) {
                    $rmSeen[$sid] = $true
                    Invoke-Native 'icacls.exe' @($Folder, '/remove', ('*' + $sid), '/L', '/Q') | Out-Null
                }
            }
        }
    } catch { }
    # 3. Reset every child inside $Folder so files/subfolders inherit cleanly from $Folder (no stray explicit ACEs, no (OI)(CI) on files)
    foreach ($ch in @(Get-ChildItem -LiteralPath $Folder -Force -ErrorAction SilentlyContinue)) {
        if ([string]$ch.Attributes -match 'ReparsePoint') { continue }
        Invoke-Native 'icacls.exe' @($ch.FullName, '/reset', '/T', '/C', '/L', '/Q') | Out-Null
    }
}

# A folder only SYSTEM and the Administrators can open: made so when it is not there; one that is there (anyone can
# make a folder in ProgramData) is used only when SYSTEM, the Administrators or this job's account alone own and can
# change it and everything in it - else an error says what to do
function New-PrivateFolder([string] $Path) {
    if (-not (Test-Path -LiteralPath $Path -PathType Container)) {
        New-Item -ItemType Directory -Path $Path -Force | Out-Null
        if ($onWindows) { Invoke-Native 'icacls.exe' @($Path, '/inheritance:r', '/grant:r', '*S-1-5-18:(OI)(CI)F', '*S-1-5-32-544:(OI)(CI)F') | Out-Null }
    }
    if (-not $aclOn -or $script:privateOk -contains $Path) { return }
    $who = Get-ChangeableBy $Path @(Get-MySid)
    if ($who) {
        throw ('the folder ' + $Path + ' can be changed by others than SYSTEM and the Administrators (' + $who + '): nothing is run or kept there. ' +
            'Delete it (the job makes it again, for SYSTEM and the Administrators only), or make them its only owners and writers (win_check_stig_dir)')
    }
    $script:privateOk += @($Path)
}

# One checklist (a STIG, or a STIG of one web site or database instance): its rules with the scan before and when
# each last passed, and - save - its summary and the checklist kept in its own folder, the last $keep runs
function Get-Scan($S, $File, [bool] $ReadMode) {
    $key = ((@($S.stig_id, $S.site, $S.instance) | Where-Object { $_ }) -join '_') -replace '[^A-Za-z0-9._-]+', '_'
    if (-not $key) { $key = 'checklist' }
    $hd = Join-Path $dir $key
    $prev = $null
    $sums = @()
    if ($history) { $sums = @(Get-ChildItem -LiteralPath $hd -File -ErrorAction SilentlyContinue | Where-Object { $_.Name -match '^\d{8}T\d{6}Z_summary\.json$' } | Sort-Object -Property Name) }
    for ($i = $sums.Count - 1; $i -ge 0 -and $null -eq $prev; $i--) {
        try { $prev = ConvertFrom-Json -InputObject ([string](Get-Content -LiteralPath $sums[$i].FullName -Raw)) } catch { $prev = $null }
    }
    $prevItems = @{}
    $before = @{}
    $prevTime = ''
    if ($null -ne $prev) {
        $prevTime = Get-TimeText $prev.time
        if ($null -ne $prev.items) { foreach ($p in @($prev.items.PSObject.Properties)) { $prevItems[$p.Name] = [string]$p.Value } }
        if ($null -ne $prev.passed_before) { foreach ($p in @($prev.passed_before.PSObject.Properties)) { $before[$p.Name] = Get-TimeText $p.Value } }
    }
    $by = @{}
    foreach ($r in $S.rules) {
        $m = [regex]::Match($r.rule, 'SV-\d+')
        if (-not $m.Success) { continue }
        $k = $m.Value
        $v = $r.v
        if (-not $v) { $v = 'V-' + $k.Substring(3) }
        if ($vulns.Count -and -not $wanted.ContainsKey([string]$v)) { continue }
        $it = @{ key = $k; v = $v; rule = $r.rule; stigid = $r.stigid; severity = $r.severity; result = $r.result }
        # 1.105.0: the STIG answer keys (texts: true) need DISA's check text of the rules Evaluate-STIG leaves Not Reviewed too
        if ($r.result -eq 'fail' -or ($withTexts -and $r.result -eq 'notchecked')) {
            $it.title = $r.title
            $d = $r.details.Trim()
            if ($d) { if ($d.Length -gt $detailsMax) { $d = $d.Substring(0, $detailsMax) }; $it.details = $d }
            foreach ($tk in @('check_text', 'fix_text')) {
                $tt = ([string]$r[$tk]).Trim()
                if ($tt) { if ($tt.Length -gt 8000) { $tt = $tt.Substring(0, 8000) }; $it[$tk] = $tt }
            }
        }
        if ($prevItems.ContainsKey($k)) { $it.prev = $prevItems[$k] }
        if ($before.ContainsKey($k)) { $it.passed = $before[$k] }
        $by[$k] = $it
    }
    $items = @()
    $counts = @{}
    $results = @{}
    $passedNow = @{}
    foreach ($k in $before.Keys) { $passedNow[$k] = $before[$k] }
    foreach ($k in @($by.Keys | Sort-Object)) {
        $it = $by[$k]
        $items += @($it)
        $counts[$it.result] = 1 + [int]$counts[$it.result]
        $results[$k] = $it.result
        if ($it.result -eq 'pass') { $passedNow[$k] = $nowText }
    }
    $scan = @{ scanned = $true; why = ''; key = $key; benchmark = $S.stig_id; label = (Get-Label $S); profile_title = $S.title
        stig_version = (Get-StigVersion $S); site = $S.site; instance = $S.instance; scanner = 'Evaluate-STIG'; platform = 'windows'
        history = 'items'; os = $facts.os; counts = $counts; items = $items; previous = @{ time = $prevTime }; saved = @{}
        checklist = (Split-Path -Leaf $File.FullName) }
    if ($ReadMode) { $scan.checklist_time = $File.LastWriteTimeUtc.ToString('yyyy-MM-dd\THH:mm:ss\Z') }
    # 1.77.1: the answer files Evaluate-STIG read, how many of each one's rules this STIG has, and each rule one set
    $here = @{}
    foreach ($r in $S.rules) { if ($r.v) { $here[[string]$r.v] = $true } }
    $afl = @()
    foreach ($f in @($script:afRead.files)) {
        $n = 0
        foreach ($vid in @($f.vulns.psbase.Keys)) { if ($here.ContainsKey([string]$vid)) { $n++ } }
        # psbase: the summary has an entry named "keys", which $f.Keys would give instead of its own keys
        $c = @{}; foreach ($k in @($f.psbase.Keys)) { $c[$k] = $f[$k] }
        $c.in_checklist = $n
        $afl += @($c)
    }
    $ans = @()
    foreach ($r in $S.rules) {
        if ($vulns.Count -and -not $wanted.ContainsKey([string]$r.v)) { continue }     # 1.77.1c: the recheck - its rules only
        if ($r.af -and $r.af.answered) {
            $ans += @(@{ v = $r.v; key = $r.af.key; file = $r.af.file; status = $r.result; severity = $r.severity; stigid = $r.stigid })
        }
    }
    $scan.answer_files = @{ folder = $script:afFolder; given = $script:afGiven; files = $afl; more = [int]$script:afRead.more; rules = $ans
                            error = [string]$script:afRead.error }
    if (-not $history) {
        $scan.history = ''
        if ($save) {
            $rd = Join-Path $dir 'recheck'
            New-PrivateFolder $dir
            New-Item -ItemType Directory -Path $rd -Force | Out-Null
            $kept = Join-Path $rd ($key + ([string]$File.Extension).ToLower())
            Copy-Item -LiteralPath $File.FullName -Destination $kept -Force
            $scan.saved = @{ dir = $rd; results = $kept }
        }
        if ($copyTo -and (Test-Path -LiteralPath $copyTo -PathType Container)) {
            $copied = Join-Path $copyTo ($key + ([string]$File.Extension).ToLower())
            $n = 2           # two checklists of one name (sites "Main Site" and "Main_Site"): each its own copy (Codex)
            while (Test-Path -LiteralPath $copied) { $copied = Join-Path $copyTo ($key + '-' + $n + ([string]$File.Extension).ToLower()); $n++ }
            Copy-Item -LiteralPath $File.FullName -Destination $copied
            $scan.copied = $copied
        }
        return $scan
    }
    if ($save) {
        New-PrivateFolder $dir
        New-Item -ItemType Directory -Path $hd -Force | Out-Null
        $kept = Join-Path $hd ($stamp + '_checklist' + ([string]$File.Extension).ToLower())
        Copy-Item -LiteralPath $File.FullName -Destination $kept -Force
        $summary = @{ time = $nowText; stamp = $stamp; counts = $counts; scanner = 'Evaluate-STIG'; benchmark = $S.stig_id; label = $scan.label
            title = $S.title; stig_version = $scan.stig_version; site = $S.site; instance = $S.instance; checklist = $scan.checklist
            items = $results; passed_before = $passedNow }
        $sumPath = Join-Path $hd ($stamp + '_summary.json')
        Set-Content -LiteralPath $sumPath -Value (ConvertTo-Json -InputObject $summary -Depth 4 -Compress) -Encoding UTF8
        Copy-Item -LiteralPath $sumPath -Destination (Join-Path $hd 'latest-summary.json') -Force
        $stamps = @(@($sums | ForEach-Object { $_.Name.Substring(0, 16) }) + @($stamp))
        if ($stamps.Count -gt $keep) {
            foreach ($old in $stamps[0..($stamps.Count - $keep - 1)]) {
                Get-ChildItem -LiteralPath $hd -File | Where-Object { $_.Name.StartsWith($old + '_') } | Remove-Item -Force -ErrorAction SilentlyContinue
            }
        }
        $scan.saved = @{ dir = $hd; results = $kept; summary = $sumPath }
    }
    return $scan
}

# 1.83.0 (the STIG full scan): copy_to 'auto' - a private folder of this run's own under TEMP, for its checklists
if ($copyTo -eq 'auto') {
    if ($tempBase) {
        $copyTo = Join-Path $tempBase ('site-stig-full-' + [guid]::NewGuid().ToString('N'))
        New-PrivateFolder $copyTo
        $facts.copy_token = [guid]::NewGuid().ToString('N')       # its owner mark: remove takes only a folder that has it
        Set-Content -LiteralPath (Join-Path $copyTo '.site-stig-owner') -Value $facts.copy_token -Encoding ASCII
        $facts.copy_dir = $copyTo
    } else { $copyTo = '' }
}
try {
    $files = @()
    $readMode = [bool]$readFrom
    # where Evaluate-STIG is: the setting, a scheduled task that runs it, a folder named Evaluate-STIG* on the drives
    $tasks = @()
    if ($onWindows) { $tasks = @(Get-EvaluateTasks) }
    if ($readMode) {
        $where = $readFrom
        if ($readFrom -eq 'auto') {
            $where = ''
            foreach ($t in $tasks) { if ($t.output -and -not $where) { $where = $t.output; $facts.found_by = 'the scheduled task ' + $t.task } }
            if (-not $where -and $env:PUBLIC) { $where = Join-Path ([string]$env:PUBLIC) (Join-Path 'Documents' 'STIG_Compliance'); $facts.found_by = "Evaluate-STIG's default output folder" }
            if (-not $where) { throw "no folder to read Evaluate-STIG's checklists from: no scheduled task of it names one (-OutputPath), and no Public folder (win_check_stig_evaluate_read)" }
        }
        $facts.read = $where
        if (-not (Test-Path -LiteralPath $where -PathType Container)) {
            throw ('no folder ' + $where + " to read Evaluate-STIG's checklists from (win_check_stig_evaluate_read)")
        }
        $files = @(Get-Checklists $where)
        if (-not $files.Count) { throw ('no Evaluate-STIG checklist (.cklb or .ckl) in ' + $where + ' (win_check_stig_evaluate_read)') }
        $how = 'read from ' + $where
    }
    else {
        $script = ''
        $chosenFolder = ''
        $chosenTaskSystem = $false
        $evaluate = [string](Get-Setting 'evaluate' '')
        if ($evaluate) {
            $script = Find-EvaluateIn $evaluate
            if (-not $script) { throw ('Evaluate-STIG is not at ' + $evaluate + ': no Evaluate-STIG.ps1 there (win_check_stig_evaluate)') }
            $chosenFolder = Split-Path -Parent $script
            $facts.found_by = 'win_check_stig_evaluate'
            $facts.evaluate_version = Get-EvaluateVersion $script
        }
        else {
            # 1.148.4: collect every copy found (scheduled tasks + Evaluate-STIG* folders), pick ONE (the newest version);
            # other copies are NOT a reason to refuse - they are listed in the report (never deleted)
            $candidates = @()
            foreach ($t in $tasks) {
                if (-not $t.script -or -not (Test-Path -LiteralPath $t.script -PathType Leaf)) { continue }
                $sItem = Get-Item -LiteralPath $t.script -Force -ErrorAction SilentlyContinue
                $mt = $(if ($sItem) { [int64]$sItem.LastWriteTimeUtc.Ticks } else { [int64]0 })
                $candidates += @(@{
                    folder = (Split-Path -Parent $t.script)
                    script = $t.script
                    version = (Get-EvaluateVersion $t.script)
                    found_by = ('the scheduled task ' + $t.task)
                    from_task = $true
                    task_system = [bool]$t.system
                    mtime = $mt
                })
            }
            foreach ($h in @(Search-Evaluate $searchDepth)) {
                $sItem = Get-Item -LiteralPath $h.script -Force -ErrorAction SilentlyContinue
                $mt = $(if ($sItem) { [int64]$sItem.LastWriteTimeUtc.Ticks } else { [int64]0 })
                $candidates += @(@{
                    folder = $h.folder
                    script = $h.script
                    version = (Get-EvaluateVersion $h.script)
                    found_by = 'a search of the local drives'
                    from_task = $false
                    task_system = $false
                    mtime = $mt
                })
            }
            $picked = Select-EvaluateCandidate $candidates
            if ($null -eq $picked.chosen) {
                $why = 'Evaluate-STIG was not found on the server: no scheduled task runs Evaluate-STIG.ps1'
                $unreachable = @($tasks | Where-Object { $_.script } | ForEach-Object { $_.script })
                if ($unreachable.Count) { $why = 'Evaluate-STIG was not found on the server: its scheduled task runs ' + $unreachable[0] + ', which this job cannot open' }
                $why += (', and no folder named Evaluate-STIG* with Evaluate-STIG.ps1 in it, ' + $searchDepth + ' levels down the local drives. Set win_check_stig_evaluate to its folder')
                $def = ''
                if ($env:PUBLIC) { $def = Join-Path ([string]$env:PUBLIC) (Join-Path 'Documents' 'STIG_Compliance') }
                if ($def -and (Test-Path -LiteralPath $def -PathType Container)) {
                    $old = @(Get-Checklists $def)
                    if ($old.Count) { $why += ('; or read the checklists it wrote to ' + $def + ' (the newest ' + $old[0].LastWriteTimeUtc.ToString('yyyy-MM-dd') + ') with win_check_stig_evaluate_read: auto') }
                }
                throw $why
            }
            $script = $picked.chosen.script
            $chosenFolder = $picked.chosen.folder
            $chosenTaskSystem = [bool]$picked.chosen.task_system
            $facts.found_by = $picked.chosen.found_by
            $facts.evaluate_version = $picked.chosen.version
            $facts.older_copies = @($picked.older)
        }
        # 1.148.4: Check (and, when win_check_stig_evaluate_fix_acl is true, lock down) ONLY the chosen Evaluate-STIG folder
        # before running as SYSTEM. Never touch anything outside $chosenFolder.
        $mustCheckAcl = ((-not $evaluate) -or ($runAs -eq 'task' -and ($onWindows -or $aclOn)))
        if ($chosenTaskSystem -and -not $fixAcl) { $mustCheckAcl = $false }
        if ($mustCheckAcl) {
            $before = Get-FolderSafety $chosenFolder
            if (-not $before.safe) {
                $noFixWhy = ''
                if ($before.error) { $noFixWhy = $before.error }
                elseif ($before.reparse) { $noFixWhy = $before.summary }
                elseif ($before.above) { $noFixWhy = $before.summary }
                else { $noFixWhy = Test-SafeToFixFolder $chosenFolder }
                if ($noFixWhy) {
                    $facts.acl_fix = @{ status = 'refused'; folder = $chosenFolder; wrong = $before.summary; changed = ('none (' + $noFixWhy + ')') }
                    $facts.refused = @($script + ' (' + $before.summary + ')')
                    throw ('Evaluate-STIG was found, but it is not run as SYSTEM: others than SYSTEM and the Administrators can change it - ' +
                        $script + ' (' + $before.summary + '). Make SYSTEM and the Administrators its folder''s only owners and writers ' +
                        '(owner Administrators, no write access for other accounts, the files in it too), or set win_check_stig_evaluate to its folder')
                }
                if (-not $fixAcl) {
                    $facts.acl_fix = @{ status = 'refused'; folder = $chosenFolder; wrong = $before.inside; changed = 'none (win_check_stig_evaluate_fix_acl is false)' }
                    $facts.refused = @($script + ' (' + $before.inside + ')')
                    throw ('Evaluate-STIG was found, but it is not run as SYSTEM: others than SYSTEM and the Administrators can change it - ' +
                        $script + ' (' + $before.inside + '). Set win_check_stig_evaluate_fix_acl: true to fix its folder permissions automatically, ' +
                        'or make SYSTEM and the Administrators its folder''s only owners and writers (owner Administrators, no write access for other accounts, the files in it too)')
                }
                if ($checkMode) {
                    $facts.acl_fix = @{ status = 'would_fix'; folder = $chosenFolder; wrong = $before.inside; changed = ('would fix the permissions of ' + $chosenFolder) }
                    throw ('would fix the permissions of ' + $chosenFolder + ' (Check mode: nothing changed, Evaluate-STIG not run as SYSTEM; ' + $before.inside + ')')
                }
                Repair-EvaluateAcl $chosenFolder
                $after = Get-FolderSafety $chosenFolder
                if (-not $after.safe) {
                    $facts.acl_fix = @{ status = 'failed'; folder = $chosenFolder; wrong = $before.inside; still_wrong = $after.summary
                        changed = ('attempted to fix permissions of ' + $chosenFolder + ', still unsafe: ' + $after.summary) }
                    $facts.refused = @($script + ' (' + $after.summary + ')')
                    throw ('Evaluate-STIG was found, but it is not run as SYSTEM: permissions of ' + $chosenFolder + ' are still unsafe after fixing - ' +
                        $script + ' (' + $after.summary + '). Make SYSTEM and the Administrators its folder''s only owners and writers')
                }
                $facts.acl_fixed = $true
                $facts.acl_fix = @{ status = 'fixed'; folder = $chosenFolder; wrong = $before.inside
                    changed = 'owner set to Administrators (S-1-5-32-544); ACL set to SYSTEM (S-1-5-18) Full, Administrators (S-1-5-32-544) Full, Users (S-1-5-32-545) ReadAndExecute, inheritance off (folder and contents)' }
            }
        }
        $facts.evaluate = $script
        if ($vulns.Count) {
            # the recheck: only the rules asked for, when this Evaluate-STIG has -SelectVuln (else it runs in full)
            $pickVulns = [bool](Select-String -LiteralPath $script -Pattern 'SelectVuln' -SimpleMatch -Quiet)
            $facts.selected = $pickVulns
            $facts.vulns_asked = $vulns.Count
            if ($selectedOnly -and -not $pickVulns) { throw 'this Evaluate-STIG has no -SelectVuln, and the answer keys never run it in full' }
        }
        $workBase = [string]$env:TEMP
        if (-not $workBase) { $workBase = '/tmp' }
        if ($save) { New-PrivateFolder $dir; $workBase = $dir }
        $work = Join-Path $workBase ('run-' + (New-Guid))
        # Claim the cleanup destination with a same-parent rename that fails if it exists.
        $fresh = (New-Item -ItemType Directory -Path (Join-Path $workBase ('claim-' + (New-Guid))) -ErrorAction Stop).FullName
        try { Rename-Item -LiteralPath $fresh -NewName (Split-Path -Leaf $work) -ErrorAction Stop }
        catch { Remove-Item -LiteralPath $fresh -ErrorAction SilentlyContinue; throw }
        try {
            New-Item -ItemType Directory -Path (Join-Path $work 'out') | Out-Null
            if ($selectedOnly) {
                $parameters = (Get-Command -Name $script -ErrorAction Stop).Parameters
                if ('AFPath' -notin $parameters.Keys -and 'AFPath' -notin @($parameters.Values | ForEach-Object { $_.Aliases })) {
                    throw 'the baseline needs an Evaluate-STIG with -AFPath'
                }
                $answerDir = (New-Item -ItemType Directory -Path (Join-Path $work 'AnswerFiles')).FullName
                $extra = @('-AFPath', $answerDir)
            }
            $ran = Invoke-Evaluate $script (Join-Path $work 'out') $work
            if ($pickVulns -and -not $ran.timed_out -and -not @(Get-Checklists (Join-Path $work 'out')).Count -and
                -not @((Get-EvaluateSaid $ran.said).rejected | Where-Object { Test-Path -LiteralPath $_ -PathType Leaf }).Count) {
                # nothing written with -SelectVuln (a version that wants -SelectSTIG with it, say): once more, in full
                $first = ((Get-EvaluateSaid $ran.said).lines -join ' | ')
                if (-not $first) { $first = ([string]$ran.said).Trim() }
                if (-not $first) { $first = 'no message' }
                if ($first.Length -gt 300) { $first = $first.Substring($first.Length - 300) }
                if ($selectedOnly) { throw ('with -SelectVuln it wrote no checklist (exit ' + $ran.code + '), and the answer keys never run it in full') }
                $facts.select_note = 'with -SelectVuln it wrote no checklist (exit ' + $ran.code + ': ' + $first + '), so it ran in full'
                $pickVulns = $false
                $facts.selected = $false
                Remove-Item -LiteralPath (Join-Path $work 'exit.txt'), (Join-Path $work 'evaluate.txt') -Force -ErrorAction SilentlyContinue
                $ran = Invoke-Evaluate $script (Join-Path $work 'out') $work
            }
            $said = Get-EvaluateSaid $ran.said
            $facts.evaluate_exit = $ran.code
            $facts.evaluate_failed = $said.failed
            $facts.evaluate_log = $said.log
            $facts.stderr = ''
            if ($ran.said -and -not $selectedOnly) {
                $from = $ran.said.Length - 600      # no [Math] in Constrained Language Mode
                if ($from -lt 0) { $from = 0 }
                $facts.stderr = $ran.said.Substring($from).Trim()
            }
            if ($ran.timed_out) { throw ('Evaluate-STIG took longer than ' + $timeout + ' seconds (win_check_stig_timeout) - stopped') }
            $files = @(Get-Checklists (Join-Path $work 'out'))
            $rejected = @($said.rejected | Where-Object { Test-Path -LiteralPath $_ -PathType Leaf })
            if (-not $files.Count -and $rejected.Count -and $takeRejected) {
                # its own schema check moved them away (a check of its that failed leaves a field it does not accept):
                # the statuses are still there - read, and said in the report
                $files = @($rejected | ForEach-Object { Get-Item -LiteralPath $_ } | Sort-Object -Property LastWriteTimeUtc -Descending)
                $facts.evaluate_rejected = @($files | ForEach-Object { $_.FullName })
            }
            if (-not $files.Count) {
                $why = 'Evaluate-STIG wrote no checklist (exit ' + $ran.code + ', run by ' + $ran.how + ')'
                if ($selectedOnly) { throw $why }
                if ($said.rejected.Count) {
                    $why += (': its schema check rejected ' + ((@($said.rejected | ForEach-Object { Split-Path -Leaf $_ })) -join ', ') + ' (moved to ' + (Split-Path -Parent $said.rejected[0]))
                    if (-not $takeRejected) { $why += '; win_check_stig_evaluate_rejected: true reads them)' } else { $why += ', not there any more)' }
                    if ($said.failed.Count) { $why += ('; its checks that failed: ' + ($said.failed -join ', ')) }
                    if ($said.log) { $why += (' - see ' + $said.log) }
                }
                else {
                    $short = ($said.lines -join ' | ')
                    if (-not $short) { $short = $facts.stderr }
                    if (-not $short) { $short = 'no message' }
                    if ($short.Length -gt 600) { $short = $short.Substring($short.Length - 600) }
                    $why += (': ' + $short)
                }
                throw $why
            }
            $how = 'run by ' + $ran.how
            Set-AfFolder $script 'own'
            # read before the run folder goes (Get-Scan copies each checklist it keeps)
            $seen = @{}
            foreach ($f in $files) {
                try { $stigs = @(Read-Checklist $f.FullName) } catch { continue }
                foreach ($s in $stigs) {
                    $sk = (@($s.stig_id, $s.site, $s.instance) -join '|')
                    if ($seen.ContainsKey($sk) -or -not $s.stig_id) { continue }
                    $seen[$sk] = $true
                    $facts.scans += @(Get-Scan $s $f $false)
                }
            }
        }
        finally { Remove-Item -LiteralPath $work -Recurse -Force -ErrorAction SilentlyContinue }
    }
    if ($readMode) {
        # its own run, on its own schedule: the answer files in its folder now - what it had then is not known here
        $es = ''
        $ev = [string](Get-Setting 'evaluate' '')
        try {
            if ($ev) { $es = Find-EvaluateIn $ev }
            if (-not $es) { $es = Get-AfTaskScript $tasks $where }
        } catch { $es = '' }
        if (-not $es -and @($tasks | Where-Object { $_.script }).Count -gt 1) {
            $script:afGiven = 'read'
            $script:afRead = @{ files = @(); more = 0; error = 'folder not read: several Evaluate-STIG tasks, and none writes to the folder read' }
        } else { Set-AfFolder $es 'read' }
        $seen = @{}
        foreach ($f in $files) {
            try { $stigs = @(Read-Checklist $f.FullName) } catch { continue }
            foreach ($s in $stigs) {
                # a folder of several servers' checklists: only this one's
                if ($s.host -and $me -and (Get-Short $s.host) -ne (Get-Short $me)) { continue }
                $sk = (@($s.stig_id, $s.site, $s.instance) -join '|')
                if ($seen.ContainsKey($sk) -or -not $s.stig_id) { continue }
                $seen[$sk] = $true
                $facts.scans += @(Get-Scan $s $f $true)
            }
        }
    }
    if (-not $facts.scans.Count) { throw ('no STIG checklist of this server ' + $how + ' (' + $files.Count + ' checklist files)') }
    $facts.scans = @($facts.scans | Sort-Object -Property @{ Expression = { $_.label } })
    $facts.scanned = $true
}
catch {
    $facts.scanned = $false
    $facts.why = [string]$_.Exception.Message
    if (-not $facts.why) { $facts.why = [string]$_ }
}
Write-Result
