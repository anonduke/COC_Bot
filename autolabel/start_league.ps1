# Start the nonstop TH19 league labeler on the server, detached from the
# console / SSH session that runs this script (a process started inside an
# SSH session dies with it; one created through WMI does not).
#
#   powershell -File autolabel\start_league.ps1          # start
#   python -m autolabel status                           # progress
#   python -m autolabel stop                             # stop after this village
#
# Output goes to dataset\league_run.out and dataset\autolabel.log.
param(
    [string]$Root = "C:\automation\autolabel",
    [string]$Python = "C:\automation\COC_Bot\.venv\Scripts\python.exe",
    [string]$Out = "dataset"
)
$running = Get-CimInstance Win32_Process -Filter "Name = 'python.exe'" |
    Where-Object { $_.CommandLine -like "*autolabel*--league*" }
if ($running) {
    "already running: pid $($running.ProcessId -join ', ')"
    exit 1
}
New-Item -ItemType Directory -Force (Join-Path $Root $Out) | Out-Null
$cmd = "cmd /c `"set PYTHONUNBUFFERED=1&& `"$Python`" -m autolabel --out $Out run --league --supervise >> $Out\league_run.out 2>&1`""
$r = Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments @{
    CommandLine = $cmd; CurrentDirectory = $Root }
if ($r.ReturnValue -ne 0) { "failed to start (WMI code $($r.ReturnValue))"; exit 1 }
"started: pid $($r.ProcessId) - log: $Root\$Out\autolabel.log"
