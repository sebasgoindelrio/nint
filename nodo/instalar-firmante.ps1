# Firmante automatico del comite NINT para Windows 10/11. Una linea en PowerShell:
#   [Net.ServicePointManager]::SecurityProtocol='Tls12'; irm https://SERVIDOR-NINT/instalar-firmante.ps1 | iex
# Crea una clave de firma propia (se queda en este equipo; sin contrasena para poder firmar sola) y cada
# 10 minutos baja las epocas propuestas, las recalcula por su cuenta y solo firma si coinciden.
# Al terminar muestra la CLAVE PUBLICA: hay que mandarsela al coordinador del comite para que entre en el comite.
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
$Url = if ($env:NINT_URL) { $env:NINT_URL } else { '__URL__' }
$Dir = Join-Path $env:LOCALAPPDATA 'NINT-firmante'
function Paso($t) { Write-Host "`n$t" -ForegroundColor Cyan }
function Falla($t) { Write-Host "`nNo se pudo instalar: $t" -ForegroundColor Red; throw $t }
function Refrescar-Path { $env:Path = [Environment]::GetEnvironmentVariable('Path', 'Machine') + ';' + [Environment]::GetEnvironmentVariable('Path', 'User') }

Paso '1/4 Python'
function Buscar-Python {
    foreach ($c in @(@('py', '-3'), @('python'))) {
        try {
            $v = & $c[0] $c[1..9] -c 'import sys; print(sys.version_info >= (3,10) and sys.executable or "")' 2>$null
            if ($LASTEXITCODE -eq 0 -and $v -and (Test-Path $v.Trim())) { return $v.Trim() }
        } catch {}
    }
    return $null
}
$PyBase = Buscar-Python
if (-not $PyBase) {
    if (-not (Get-Command winget -ErrorAction SilentlyContinue)) { Falla 'falta Python 3.10+ y no hay winget; instala Python desde python.org y vuelve a lanzar' }
    winget install -e --id Python.Python.3.12 --scope user --silent --accept-package-agreements --accept-source-agreements | Out-Null
    Refrescar-Path
    $PyBase = Buscar-Python
    if (-not $PyBase) { $PyBase = Join-Path $env:LOCALAPPDATA 'Programs\Python\Python312\python.exe' }
    if (-not (Test-Path $PyBase)) { Falla 'Python no quedo instalado' }
}

Paso '2/4 Programa del firmante'
New-Item -ItemType Directory -Force -Path $Dir | Out-Null
$Ficheros = 'nint_epoca.py', 'nint_sorteo.py', 'nint_emision.py', 'nint_escalada.py', 'nint_tesoreria.py', 'nint_clientes.py', 'nint_generador.py', 'nint_generador_ia.py', 'nint_nodo.py', 'nint_policy_v2.py', 'nint_firmante.py', 'nint_firmante_red.py', 'modelos.json', 'red.json', 'nodos-inicio.json'
foreach ($f in $Ficheros + 'SHA256SUMS') { Invoke-WebRequest -UseBasicParsing -Uri "$Url/archivos/$f" -OutFile (Join-Path $Dir "$f.nuevo") }
$Sumas = @{}
foreach ($l in Get-Content (Join-Path $Dir 'SHA256SUMS.nuevo')) { $p = $l -split '\s+'; if ($p.Count -ge 2) { $Sumas[$p[1]] = $p[0] } }
foreach ($f in $Ficheros) {
    if ($Sumas[$f] -ne (Get-FileHash -Algorithm SHA256 (Join-Path $Dir "$f.nuevo")).Hash.ToLower()) { Falla "un fichero descargado no coincide con su huella: $f" }
}
foreach ($f in $Ficheros + 'SHA256SUMS') { Move-Item -Force (Join-Path $Dir "$f.nuevo") (Join-Path $Dir $f) }
if (-not (Test-Path (Join-Path $Dir 'nodos.json'))) { Copy-Item (Join-Path $Dir 'nodos-inicio.json') (Join-Path $Dir 'nodos.json') }
$Py = Join-Path $Dir 'venv\Scripts\python.exe'
if (-not (Test-Path $Py)) { & $PyBase -m venv (Join-Path $Dir 'venv'); if ($LASTEXITCODE -ne 0) { Falla 'no se pudo crear el entorno de Python' } }
& $Py -m pip install -q --disable-pip-version-check --only-binary=:all: 'cryptography>=42,<52' certifi 'chiavdf==1.2.3'
if ($LASTEXITCODE -ne 0) { Falla 'no se pudieron instalar las bibliotecas (cryptography, chiavdf)' }

Paso '3/4 Clave de firma'
if (-not (Test-Path (Join-Path $Dir 'clave.pem'))) {
    & $Py -c "import sys; sys.path.insert(0, sys.argv[1]); from nint_nodo import crear_clave; from pathlib import Path; crear_clave(Path(sys.argv[1]) / 'clave.pem')" $Dir | Out-Null
}
$Pub = (& $Py -c "import sys; sys.path.insert(0, sys.argv[1]); import nint_epoca as E; from pathlib import Path; print(E.publica_hex(E.cargar_clave(Path(sys.argv[1]) / 'clave.pem')))" $Dir).Trim()

Paso '4/4 Firma automatica cada 10 minutos'
if (-not $env:NINT_SIN_PROGRAMAR) {
    $args1 = "`"$(Join-Path $Dir 'nint_firmante_red.py')`" --dir `"$Dir`" --url $Url --log `"$(Join-Path $Dir 'firmante.log')`""
    $accion = New-ScheduledTaskAction -Execute (Join-Path $Dir 'venv\Scripts\pythonw.exe') -Argument $args1 -WorkingDirectory $Dir
    $cuando = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) -RepetitionInterval (New-TimeSpan -Minutes 10)
    $ajustes = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable -MultipleInstances IgnoreNew -Priority 7 -ExecutionTimeLimit (New-TimeSpan -Minutes 30)
    Register-ScheduledTask -TaskName 'NINT firmante' -Action $accion -Trigger $cuando -Settings $ajustes -Description 'Firmante automatico del comite NINT' -Force | Out-Null
}

Write-Host "`nListo. Firmante instalado." -ForegroundColor Green
Write-Host "  CLAVE PUBLICA DE FIRMA (mandasela al coordinador del comite): $Pub"
Write-Host '  Hasta que esa clave entre en el comite, el firmante comprueba las epocas pero sus firmas no cuentan.'
Write-Host "  Registro: $Dir\firmante.log    Parar: Unregister-ScheduledTask -TaskName 'NINT firmante'"
