# Instala el nodo NINT de la app de Windows (Windows 10/11, 64 bits). Lo lanza "Instalar NINT.cmd".
# Todo va dentro de la app: Python propio y el código del nodo. El motor del modelo (Ollama) se baja
# de su web oficial, fijado por sha256, y solo se guarda la parte que usa el procesador (sin CUDA).
# No pide contraseñas, ni permisos de administrador, ni datos personales.
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$Origen = Split-Path -Parent $MyInvocation.MyCommand.Path
$Data = Join-Path $env:LOCALAPPDATA 'NINT'
$App = Join-Path $Data 'app'
$Url = (Get-Content -Raw (Join-Path $Origen 'url')).Trim()
$OllamaV = '__OLLAMA_V__'; $OllamaSha = '__OLLAMA_SHA__'
function Paso($t) { Write-Host "`n$t" -ForegroundColor Cyan }
function Falla($t) { Write-Host "`nNo se pudo instalar: $t" -ForegroundColor Red; Read-Host 'Pulsa Intro para cerrar'; exit 1 }

Paso '1/5 Copiando la app'
New-Item -ItemType Directory -Force -Path $App, (Join-Path $Data 'datos'), (Join-Path $Data 'codigo') | Out-Null
Get-ScheduledTask -TaskName 'NINT nodo' -ErrorAction SilentlyContinue | Stop-ScheduledTask -ErrorAction SilentlyContinue
Copy-Item -Recurse -Force (Join-Path $Origen '*') $App
if (-not (Test-Path (Join-Path $Data 'codigo\SHA256SUMS'))) { Copy-Item -Force (Join-Path $App 'nodo\*') (Join-Path $Data 'codigo') }
Set-Content -Encoding ascii -NoNewline -Path (Join-Path $Data 'url') -Value $Url
$Py = Join-Path $App 'python\python.exe'
$C = Join-Path $Data 'codigo'

Paso '2/5 Motor del modelo (Ollama, solo la primera vez: unos 1,6 GB de descarga)'
$Ollama = Join-Path $App 'motor\ollama.exe'
if (-not (Test-Path $Ollama)) {
    $zip = Join-Path $env:TEMP "ollama-$OllamaV.zip"
    & curl.exe -fL --retry 3 -o $zip "https://github.com/ollama/ollama/releases/download/$OllamaV/ollama-windows-amd64.zip"
    if ($LASTEXITCODE -ne 0) { Falla 'no se pudo bajar el motor' }
    if ((Get-FileHash -Algorithm SHA256 $zip).Hash.ToLower() -ne $OllamaSha) { Remove-Item $zip; Falla 'el motor descargado no tiene la huella fijada' }
    & $Py -c @"
import sys, zipfile, pathlib
z = zipfile.ZipFile(sys.argv[1]); dest = pathlib.Path(sys.argv[2]).resolve()
for n in z.namelist():
    low = n.lower()
    if any(x in low for x in ('cuda', 'rocm', 'vulkan', 'mlx')) or n.endswith('/'):
        continue   # solo la parte para el procesador
    p = (dest / n).resolve()
    if not str(p).startswith(str(dest)):
        raise SystemExit('ruta peligrosa en el paquete')
    p.parent.mkdir(parents=True, exist_ok=True); p.write_bytes(z.read(n))
"@ $zip (Join-Path $App 'motor')
    if ($LASTEXITCODE -ne 0) { Falla 'no se pudo descomprimir el motor' }
    Remove-Item $zip
}

Paso '3/5 Clave del nodo (no sale de este equipo) y alta en la red'
$Conf = Join-Path $Data 'nodo.json'
if (-not (Test-Path $Conf)) {
    & $Py -c "import json,sys; json.dump({'nodo': 'nuevo', 'dir': 'datos', 'casos': 'codigo/casos.json', 'modelos': 'codigo/modelos.json', 'por_ciclo': 2, 'verificar_por_ciclo': 4, 'umbral': 1.2, 'pares_archivo': 'pares.json', 'ollama': 'http://127.0.0.1:11435'}, open(sys.argv[1], 'w'), indent=1)" $Conf
}
$Pub = (& $Py (Join-Path $C 'nint_nodo.py') --config $Conf clave).Trim()
if (-not $Pub) { Falla 'no se pudo crear la clave del nodo' }
& $Py -c "import json,sys; p,k=sys.argv[1],sys.argv[2]; c=json.load(open(p)); c['nodo']=k[:16]; open(p,'w').write(json.dumps(c,indent=1))" $Conf $Pub
if (-not $env:NINT_SIN_ALTA) { & $Py (Join-Path $C 'nint_enlace.py') --config $Conf --url $Url alta | Out-Null }

Paso '4/5 Trabajo en segundo plano cada 20 minutos (prioridad baja, sin ventanas)'
$accion = New-ScheduledTaskAction -Execute (Join-Path $App 'python\pythonw.exe') -Argument "`"$(Join-Path $App 'ciclo_app.py')`"" -WorkingDirectory $Data
$cuando = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) -RepetitionInterval (New-TimeSpan -Minutes 20)
$ajustes = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable -MultipleInstances IgnoreNew -Priority 7 -ExecutionTimeLimit (New-TimeSpan -Hours 2)
Register-ScheduledTask -TaskName 'NINT nodo' -Action $accion -Trigger $cuando -Settings $ajustes -Description 'Nodo de la red NINT (cada 20 minutos, prioridad baja)' -Force | Out-Null

Paso '5/5 Desinstalador en Configuración > Aplicaciones'
$k = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\NINT'
New-Item -Force -Path $k | Out-Null
Set-ItemProperty -Path $k -Name DisplayName -Value 'NINT (nodo)'
Set-ItemProperty -Path $k -Name Publisher -Value 'NINT'
Set-ItemProperty -Path $k -Name DisplayVersion -Value (Get-Content -Raw (Join-Path $App 'version')).Trim()
Set-ItemProperty -Path $k -Name InstallLocation -Value $App
Set-ItemProperty -Path $k -Name UninstallString -Value "powershell.exe -NoProfile -ExecutionPolicy Bypass -File `"$(Join-Path $App 'desinstalar.ps1')`""
Set-ItemProperty -Path $k -Name NoModify -Value 1 -Type DWord
Set-ItemProperty -Path $k -Name NoRepair -Value 1 -Type DWord

Write-Host "`nListo. Tu nodo NINT está instalado y trabaja solo." -ForegroundColor Green
Write-Host "  Clave pública del nodo: $Pub"
Write-Host '  El alta entra en la red en unos 20 a 40 minutos. La primera vez baja el modelo (unos 1 GB).'
Write-Host '  Para quitarlo: Configuración > Aplicaciones > NINT (nodo) > Desinstalar.'
Read-Host 'Pulsa Intro para cerrar'
