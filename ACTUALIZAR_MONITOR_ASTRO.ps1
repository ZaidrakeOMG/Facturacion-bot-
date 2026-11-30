# Build isolated monitor, preserve authentication and task. Does not stop Polaris.
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$node = Get-Command node.exe -ErrorAction Stop
$npm = Get-Command npm.cmd -ErrorAction Stop
$version = & $node.Source -p 'process.versions.node'
if ([version]$version -lt [version]'22.12.0') { throw 'Se requiere Node.js 22.12 o superior.' }
Push-Location (Join-Path $root 'monitor_astro')
try {
  & $npm.Source install --no-audit --no-fund
  if ($LASTEXITCODE -ne 0) { throw 'No se pudo instalar Astro.' }
  & $npm.Source run build
  if ($LASTEXITCODE -ne 0) { throw 'No se pudo compilar Astro.' }
} finally { Pop-Location }
$task = 'ARY - Monitor Web Solo Lectura'
if (Get-ScheduledTask -TaskName $task -ErrorAction SilentlyContinue) {
  Stop-ScheduledTask -TaskName $task -ErrorAction SilentlyContinue
  Start-ScheduledTask -TaskName $task
  Write-Host 'Monitor Astro actualizado. Abre http://10.20.20.182:8787 en la red privada.'
} else {
  Write-Host 'Build listo. El monitor aun no tiene tarea instalada. Ejecuta INSTALAR_MONITOR_ARY.ps1 como administrador.'
}
