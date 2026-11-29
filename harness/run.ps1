# Full chaos run from the host: seed, register 200 users, run 5,000 checkouts inside the compose
# network, kill -9 app1 a few seconds into the checkouts, check invariants, wait 6 minutes, check
# settled, restart app1, benchmark allocation.
#
# Docker writes progress to stderr. Windows PowerShell 5.1 turns that into errors under "Stop", so
# this script uses "Continue" and checks exit codes itself.
param([int]$N = 5000, [int]$KillAfter = 5)
$ErrorActionPreference = "Continue"
$run = @("compose", "run", "--rm", "-T", "-e", "PYTHONUNBUFFERED=1", "harness", "python")

docker compose build harness 2>$null | Out-Null
docker compose up -d 2>$null | Out-Null
& docker @run harness/datagen.py
if ($LASTEXITCODE -ne 0) { throw "datagen failed" }

$log = Join-Path $env:TEMP "p1-load.log"
$load = Start-Job {
    param($n, $dir, $log)
    Set-Location $dir
    docker compose run --rm -T -e PYTHONUNBUFFERED=1 harness python harness/load.py --n $n --concurrency 200 *> $log
    $LASTEXITCODE
} -ArgumentList $N, (Get-Location), $log

# Kill only once the users exist and checkouts are flowing.
$deadline = (Get-Date).AddMinutes(2)
while (-not ((Test-Path $log) -and (Select-String -Path $log -Pattern "users registered" -Quiet)) -and (Get-Date) -lt $deadline) {
    Start-Sleep -Milliseconds 500
}
Start-Sleep -Seconds $KillAfter
Write-Host "!! kill -9 app1"
docker compose kill -s SIGKILL app1 2>$null | Out-Null
$loadExit = Receive-Job $load -Wait
Get-Content $log
if ($loadExit -ne 0) { Write-Host "load reported a failure" }

& docker @run harness/check.py
Write-Host "waiting 6 minutes for holds to expire and sagas to settle..."
Start-Sleep -Seconds 360
& docker @run harness/check.py --settled
docker compose start app1 2>$null | Out-Null
& docker @run harness/alloc_bench.py
