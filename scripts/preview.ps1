param([ValidateSet('all','resume','java','python','web')][string]$Service='all')
$ErrorActionPreference='Stop'
$root=Split-Path $PSScriptRoot
$dir=Join-Path $root '.agenthub/preview'
New-Item -ItemType Directory -Force $dir | Out-Null
$settings=Join-Path $dir 'local.json'
if (!(Test-Path $settings)) {
    $keys=@{}
    foreach ($key in 'JWT_SECRET','AGENTHUB_INTERNAL_TOKEN','AGENTHUB_KMS_MASTER_KEY','AGENTHUB_ECOSYSTEM_SIGNING_KEY','DB_PASSWORD') {
        $keys[$key]=[Convert]::ToHexString([Security.Cryptography.RandomNumberGenerator]::GetBytes(32))
    }
    $keys | ConvertTo-Json | Set-Content -LiteralPath $settings
}
$env:SERVER_ADDRESS=$env:GRPC_SERVER_ADDRESS=$env:PYTHON_GRPC_BIND=$env:DB_HOST=$env:PYTHON_GRPC_HOST='127.0.0.1'
$env:SERVER_PORT='58080'
$env:GRPC_SERVER_PORT='59090'
$env:PYTHON_GRPC_PORT='59091'
$env:DB_PORT='55439'
$env:DB_USER=$env:DB_NAME='hub_preview'
$env:REDIS_URL='redis://127.0.0.1:56379/0'
$env:JAVA_CONSOLE_URL=$env:VITE_JAVA_PROXY_TARGET='http://127.0.0.1:58080'
$env:JAVA_GRPC_ADDRESS='127.0.0.1:59090'
$env:PYTHON_RUNTIME_URL=$env:VITE_PYTHON_PROXY_TARGET='http://127.0.0.1:58000'
$env:AGENTHUB_CORS_ORIGINS='http://127.0.0.1:55173'
$env:AGENTHUB_LOAD_DOTENV='false'
$env:SPRING_PROFILES_ACTIVE='dev'
$env:SPRING_CONFIG_IMPORT='optional:classpath:/preview.properties'
$env:AGENTHUB_DEMO_MODE='true'
function Launch($name,$exe,$folder,$arguments) {
    Start-Process -WindowStyle Hidden -FilePath $exe -ArgumentList $arguments -WorkingDirectory (Join-Path $root $folder) -PassThru `
      -RedirectStandardOutput "$dir/$name.out.log" -RedirectStandardError "$dir/$name.err.log" | Select-Object Id,ProcessName
}
if ($Service -eq 'resume') {
    docker start hub-preview-db hub-preview-cache
    if ($LASTEXITCODE) {throw 'Preview containers missing'}
}
if ($Service -in 'all','resume','web') {
    Launch web 'node.exe' 'web-ui' 'node_modules/vite/bin/vite.js --host 127.0.0.1 --port 55173 --strictPort'
}
if ($Service -eq 'web') {return}
(Get-Content -Raw $settings | ConvertFrom-Json).PSObject.Properties | ForEach-Object {
    [Environment]::SetEnvironmentVariable($_.Name,$_.Value,'Process')
}
if ($Service -eq 'all') {
    $env:POSTGRES_PASSWORD=$env:DB_PASSWORD
    docker run -d --name hub-preview-db -e POSTGRES_DB=hub_preview -e POSTGRES_USER=hub_preview -e POSTGRES_PASSWORD -p 127.0.0.1:55439:5432 pgvector/pgvector:pg16
    if ($LASTEXITCODE) {throw 'Database not started'}
    docker run -d --name hub-preview-cache -p 127.0.0.1:56379:6379 redis:7-alpine
    if ($LASTEXITCODE) {throw 'Redis not started'}
}
if ($Service -in 'all','resume','java') {
    Launch java 'mvn.cmd' 'java-console' 'spring-boot:run'
}
if ($Service -in 'all','resume','python') {
    $deadline=(Get-Date).AddMinutes(3)
    while ($true) {
        try {
            Invoke-RestMethod "$env:JAVA_CONSOLE_URL/api/auth/csrf" -TimeoutSec 4 | Out-Null
            break
        } catch {
            if ((Get-Date) -gt $deadline) {throw 'Java unavailable; check java.out.log'}
            Start-Sleep 2
        }
    }
    Launch python "$root/python-engine/.venv/Scripts/python.exe" 'python-engine' '-m uvicorn main:app --host 127.0.0.1 --port 58000'
}
