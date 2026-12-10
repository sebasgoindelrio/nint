# Instalador de un nodo NINT para Windows 10/11. Se lanza con una linea en PowerShell:
#   [Net.ServicePointManager]::SecurityProtocol='Tls12'; irm https://SERVIDOR-NINT/instalar.ps1 | iex
# (HTTPS con certificado de Let's Encrypt para la IP del buzon)
# Que hace: instala Python y Ollama si faltan (con winget), baja el modelo fijado por la red, crea una
# clave propia del nodo (no sale de este equipo), pide el alta y deja el nodo trabajando cada 20
# minutos en segundo plano, sin ventanas y con prioridad baja. No pide contrasenas ni datos personales.
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$Url = if ($env:NINT_URL) { $env:NINT_URL } else { '__URL__' }
$Modelo = 'qwen2.5:1.5b-instruct'
$Dir = Join-Path $env:LOCALAPPDATA 'NINT-nodo'

function Paso($t) { Write-Host "`n$t" -ForegroundColor Cyan }
function Falla($t) { Write-Host "`nNo se pudo instalar: $t" -ForegroundColor Red; throw $t }
function Refrescar-Path { $env:Path = [Environment]::GetEnvironmentVariable('Path', 'Machine') + ';' + [Environment]::GetEnvironmentVariable('Path', 'User') }

[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
function Bajar($ruta, $destino) { Invoke-WebRequest -UseBasicParsing -Uri "$Url/$ruta" -OutFile $destino }

Paso '1/6 Python'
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
Write-Host "  $PyBase"

Paso '2/6 Ollama (el programa que ejecuta el modelo)'
function Buscar-Ollama {
    $c = Get-Command ollama -ErrorAction SilentlyContinue
    if ($c) { return $c.Source }
    $p = Join-Path $env:LOCALAPPDATA 'Programs\Ollama\ollama.exe'
    if (Test-Path $p) { return $p }
    return $null
}
$Ollama = Buscar-Ollama
if (-not $Ollama) {
    if (Get-Command winget -ErrorAction SilentlyContinue) {
        winget install -e --id Ollama.Ollama --silent --accept-package-agreements --accept-source-agreements | Out-Null
    } else {
        $exe = Join-Path $env:TEMP 'OllamaSetup.exe'
        Invoke-WebRequest -UseBasicParsing -Uri 'https://ollama.com/download/OllamaSetup.exe' -OutFile $exe
        Start-Process -Wait -FilePath $exe -ArgumentList '/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART'
    }
    Refrescar-Path
    $Ollama = Buscar-Ollama
    if (-not $Ollama) { Falla 'Ollama no quedo instalado' }
}
function Ollama-Vivo { try { Invoke-RestMethod -TimeoutSec 3 http://127.0.0.1:11434/api/version | Out-Null; $true } catch { $false } }
if (-not (Ollama-Vivo)) {
    $app = Join-Path (Split-Path $Ollama) 'ollama app.exe'
    if (Test-Path $app) { Start-Process $app } else { Start-Process -WindowStyle Hidden $Ollama 'serve' }
    for ($i = 0; $i -lt 30 -and -not (Ollama-Vivo); $i++) { Start-Sleep 2 }
}
if (-not (Ollama-Vivo)) { Falla 'Ollama no arranca; abrelo una vez a mano y vuelve a lanzar el instalador' }

Paso "3/6 Modelo $Modelo (unos 1 GB, solo la primera vez)"
& $Ollama pull $Modelo
if ($LASTEXITCODE -ne 0) { Falla 'no se pudo bajar el modelo' }

Paso '4/6 Programa del nodo'
New-Item -ItemType Directory -Force -Path (Join-Path $Dir 'datos') | Out-Null
$Ficheros = 'nint_nodo.py', 'nint_enlace.py', 'nint_escalada.py', 'nint_tesoreria.py', 'nint_generador.py', 'nint_generador_ia.py', 'nint_motor.py', 'nint_policy_v2.py', 'casos.json', 'modelos.json', 'ciclo_nodo.py'
foreach ($f in $Ficheros + 'SHA256SUMS') { Bajar "archivos/$f" (Join-Path $Dir "$f.nuevo") }
$Sumas = @{}
foreach ($l in Get-Content (Join-Path $Dir 'SHA256SUMS.nuevo')) { $p = $l -split '\s+'; if ($p.Count -ge 2) { $Sumas[$p[1]] = $p[0] } }
foreach ($f in $Ficheros) {
    $real = (Get-FileHash -Algorithm SHA256 (Join-Path $Dir "$f.nuevo")).Hash.ToLower()
    if ($Sumas[$f] -ne $real) { Falla "un fichero descargado no coincide con su huella: $f" }
}
foreach ($f in $Ficheros + 'SHA256SUMS') { Move-Item -Force (Join-Path $Dir "$f.nuevo") (Join-Path $Dir $f) }
Set-Content -Encoding ascii -NoNewline -Path (Join-Path $Dir 'url') -Value $Url
$Py = Join-Path $Dir 'venv\Scripts\python.exe'
if (-not (Test-Path $Py)) { & $PyBase -m venv (Join-Path $Dir 'venv'); if ($LASTEXITCODE -ne 0) { Falla 'no se pudo crear el entorno de Python' } }
& $Py -m pip install -q --disable-pip-version-check --only-binary=:all: 'cryptography>=42,<52' certifi
if ($LASTEXITCODE -ne 0) { Falla 'no se pudo instalar cryptography' }

Paso '5/6 Clave del nodo y alta en la red'
$Conf = Join-Path $Dir 'nodo.json'
if (-not (Test-Path $Conf)) {   # escrito por Python: Set-Content de PowerShell 5 anade BOM y json no lo acepta
    & $Py -c "import json,sys; json.dump({'nodo': 'nuevo', 'dir': 'datos', 'casos': 'casos.json', 'modelos': 'modelos.json', 'por_ciclo': 2, 'verificar_por_ciclo': 4, 'umbral': 1.2, 'pares_archivo': 'pares.json'}, open(sys.argv[1], 'w'), indent=1)" $Conf
}
$Pub = (& $Py (Join-Path $Dir 'nint_nodo.py') --config $Conf clave).Trim()
& $Py -c "import json,sys; p,k=sys.argv[1],sys.argv[2]; c=json.load(open(p)); c['nodo']=k[:16]; open(p,'w').write(json.dumps(c,indent=1))" $Conf $Pub
& $Py (Join-Path $Dir 'nint_enlace.py') --config $Conf --url $Url alta
if ($LASTEXITCODE -ne 0) { Write-Host '  (el alta se reintentara; el nodo ya puede trabajar)' }
# Referido: quien te invito recibe el 5% de lo que cobre tu nodo. Solo se puede decir ahora y no se cambia.
if (-not $env:NINT_SIN_PREGUNTAS) {
    for ($i = 0; $i -lt 3; $i++) {
        $Cod = (Read-Host '  Te invito alguien a NINT? Escribe su codigo de invitacion (8 letras) o pulsa Enter si nadie') -replace '[^A-Za-z0-9_-]', ''
        if (-not $Cod) { break }
        & $Py (Join-Path $Dir 'nint_enlace.py') --config $Conf --url $Url invitado --por $Cod
        if ($LASTEXITCODE -eq 0) { break }
        Write-Host '  Ese codigo no vale. Revisalo y vuelve a escribirlo (o Enter para seguir sin codigo).'
    }
}

Paso '6/6 Trabajo en segundo plano cada 20 minutos'
if (-not $env:NINT_SIN_PROGRAMAR) {
    $accion = New-ScheduledTaskAction -Execute (Join-Path $Dir 'venv\Scripts\pythonw.exe') -Argument "`"$(Join-Path $Dir 'ciclo_nodo.py')`"" -WorkingDirectory $Dir
    $cuando = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) -RepetitionInterval (New-TimeSpan -Minutes 20)
    $ajustes = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable -MultipleInstances IgnoreNew -Priority 7 -ExecutionTimeLimit (New-TimeSpan -Hours 1)
    Register-ScheduledTask -TaskName 'NINT nodo' -Action $accion -Trigger $cuando -Settings $ajustes -Description 'Nodo de la red NINT (cada 20 minutos, prioridad baja)' -Force | Out-Null
}
Set-Content -Encoding utf8 -Path (Join-Path $Dir 'desinstalar.ps1') -Value @"
Unregister-ScheduledTask -TaskName 'NINT nodo' -Confirm:`$false
Write-Host 'Nodo parado. La clave sigue en $Dir\datos\clave.pem (borrala tu si quieres).'
"@

Write-Host "`nListo. Tu nodo NINT esta instalado." -ForegroundColor Green
Write-Host "  Clave publica del nodo: $Pub"
Write-Host "  Estado del alta:        $(& $Py (Join-Path $Dir 'nint_enlace.py') --config $Conf --url $Url estado)"
Write-Host '  El alta entra sola en la proxima epoca (unos 20-40 minutos); desde entonces el trabajo del nodo cuenta.'
Write-Host "  Registro: $Dir\datos\ciclo.log    Parar: powershell -File `"$Dir\desinstalar.ps1`""
