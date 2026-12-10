# Desinstala el nodo NINT de Windows: para la tarea en segundo plano y el motor y quita la app.
# La clave del nodo y sus datos se pueden conservar (para reinstalar y seguir cobrando lo pendiente).
$Data = Join-Path $env:LOCALAPPDATA 'NINT'
$App = Join-Path $Data 'app'
Unregister-ScheduledTask -TaskName 'NINT nodo' -Confirm:$false -ErrorAction SilentlyContinue
Get-Process ollama -ErrorAction SilentlyContinue | Where-Object { $_.Path -like "$App*" } | Stop-Process -Force
Remove-Item -Force -Path 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\NINT' -ErrorAction SilentlyContinue
$r = Read-Host '¿Borrar también la clave del nodo y sus datos? Sin la clave no se puede cobrar lo pendiente. (s/N)'
Set-Location $env:TEMP
Remove-Item -Recurse -Force $App -ErrorAction SilentlyContinue
if ($r -match '^[sS]') {
    Remove-Item -Recurse -Force $Data -ErrorAction SilentlyContinue
    Write-Host 'NINT desinstalado, datos borrados.'
} else {
    Write-Host "NINT desinstalado. La clave y los datos siguen en $Data"
}
Read-Host 'Pulsa Intro para cerrar'
