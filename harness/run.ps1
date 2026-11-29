# Full chaos run from the host: seed, load inside the compose network, kill -9 app1 mid-run,
# check invariants, wait 6 minutes, check settled, restart app1, benchmark allocation.
param([int]$N = 5000, [int]$KillAfter = 5)
$ErrorActionPreference = "Stop"
docker compose build harness
docker compose run --rm harness python harness/datagen.py
$load = Start-Job { param($n, $dir) Set-Location $dir; docker compose run --rm harness python harness/load.py --n $n --concurrency 200 } -ArgumentList $N, (Get-Location)
Start-Sleep -Seconds $KillAfter
Write-Host "!! kill -9 app1"
docker compose kill -s SIGKILL app1
Receive-Job $load -Wait
docker compose run --rm harness python harness/check.py
Write-Host "waiting 6 minutes for holds to expire and sagas to settle..."
Start-Sleep -Seconds 360
docker compose run --rm harness python harness/check.py --settled
docker compose start app1
docker compose run --rm harness python harness/alloc_bench.py
