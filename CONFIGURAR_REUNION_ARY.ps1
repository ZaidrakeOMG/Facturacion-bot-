# Ejecutar como administrador. No subir el archivo de configuracion a Git.
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$url = (Read-Host 'URL de Google Meet').Trim()
if ($url -cnotmatch '^https://meet\.google\.com/[a-z]{3}-[a-z]{4}-[a-z]{3}$') { throw 'URL Meet invalida.' }
$phone = (Read-Host 'Telefono (opcional)').Trim()
$pin = (Read-Host 'PIN (opcional)').Trim()
$more = (Read-Host 'URL de mas numeros (opcional)').Trim()
$code = $url.Split('/')[-1]
if ($phone -notmatch '^[+0-9 ()-]{0,40}$' -or $pin -notmatch '^[0-9 #]{0,32}$') { throw 'Telefono o PIN invalido.' }
if ($more -and $more -cnotmatch ('^https://tel\.meet/' + [regex]::Escape($code) + '(\?hs=\d+)?$')) { throw 'URL telefonica invalida.' }
$path = Join-Path $root 'data\monitor_reunion.json'
$null = New-Item -ItemType Directory -Path (Split-Path $path) -Force
if (-not (Test-Path $path)) { $null = New-Item -ItemType File -Path $path }
& icacls.exe $path '/inheritance:r' '/grant:r' '*S-1-5-18:F' '*S-1-5-32-544:F' | Out-Null
if ($LASTEXITCODE -ne 0) { throw 'No se pudo proteger el archivo. Ejecuta como administrador.' }
@{url=$url;phone=$phone;pin=$pin;more=$more} | ConvertTo-Json | Set-Content -LiteralPath $path -Encoding UTF8
Write-Host 'Reunion guardada localmente. Abre Reuniones en el monitor.'
