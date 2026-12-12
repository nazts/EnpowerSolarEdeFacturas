<#
.SYNOPSIS
    Expone el panel Enpower Solar (puerto 8000) a la red local o VPN.
.DESCRIPTION
    Configura el reenvio de puertos (portproxy), abre el firewall de Windows
    y deja el servicio iphlpsvc en automatico para que sobreviva reinicios.

    Ejecutar EN EL SERVIDOR, no en las laptops.
    Requiere PowerShell como Administrador.
.NOTES
    Servidor : 172.22.158.102
    Puerto   : 8000
#>

#Requires -RunAsAdministrator

$ErrorActionPreference = 'Stop'

$Puerto        = 8000
$IpServidor    = '172.22.158.102'
$NombreRegla   = "Enpower $Puerto"

function Write-Paso  { param($Texto) Write-Host "`n>> $Texto" -ForegroundColor Cyan }
function Write-Ok    { param($Texto) Write-Host "   [OK] $Texto" -ForegroundColor Green }
function Write-Aviso { param($Texto) Write-Host "   [!] $Texto" -ForegroundColor Yellow }
function Write-Fallo { param($Texto) Write-Host "   [X] $Texto" -ForegroundColor Red }

Write-Host "================================================" -ForegroundColor White
Write-Host "  Enpower Solar - Exponer panel a la red" -ForegroundColor White
Write-Host "================================================" -ForegroundColor White
Write-Host "  Servidor : $IpServidor"
Write-Host "  Puerto   : $Puerto"

# ---------------------------------------------------------------------------
# 0. Comprobar que somos administrador
# ---------------------------------------------------------------------------
$esAdmin = ([Security.Principal.WindowsPrincipal] `
    [Security.Principal.WindowsIdentity]::GetCurrent()
).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)

if (-not $esAdmin) {
    Write-Fallo "Este script necesita PowerShell como Administrador."
    Write-Host "   Cierra y vuelve a abrirlo con: clic derecho > Ejecutar como administrador"
    Read-Host "`nEnter para salir"
    exit 1
}

# ---------------------------------------------------------------------------
# 1. Servicio iphlpsvc (necesario para el portproxy)
# ---------------------------------------------------------------------------
Write-Paso "Servicio iphlpsvc (necesario para el portproxy)"
try {
    $svc = Get-Service -Name iphlpsvc -ErrorAction Stop
    if ($svc.Status -ne 'Running') {
        Start-Service -Name iphlpsvc -ErrorAction Stop
        Write-Ok "Servicio iniciado"
    } else {
        Write-Ok "Ya estaba corriendo"
    }
    Set-Service -Name iphlpsvc -StartupType Automatic -ErrorAction Stop
    Write-Ok "Arranque automatico configurado (sobrevive reinicios)"
} catch {
    Write-Fallo "No se pudo configurar iphlpsvc: $($_.Exception.Message)"
}

# ---------------------------------------------------------------------------
# 2. Regla de portproxy
# ---------------------------------------------------------------------------
Write-Paso "Regla de reenvio de puertos (portproxy)"

# Borrar una regla previa con el mismo puerto, si existe
$existentes = netsh interface portproxy show v4tov4 |
    Select-String -Pattern "^\s*\S+\s+$Puerto\s"
if ($existentes) {
    Write-Aviso "Habia una regla previa en el puerto $Puerto - se reemplaza"
    netsh interface portproxy delete v4tov4 listenport=$Puerto listenaddress=0.0.0.0 | Out-Null
}

$salida = netsh interface portproxy add v4tov4 `
    listenport=$Puerto listenaddress=0.0.0.0 `
    connectport=$Puerto connectaddress=$IpServidor 2>&1

if ($LASTEXITCODE -eq 0) {
    Write-Ok "Regla creada: 0.0.0.0:$Puerto -> ${IpServidor}:$Puerto"
} else {
    Write-Fallo "No se pudo crear la regla: $salida"
}

# ---------------------------------------------------------------------------
# 3. Regla de firewall
# ---------------------------------------------------------------------------
Write-Paso "Regla de firewall (TCP $Puerto)"

$reglaPrevia = Get-NetFirewallRule -DisplayName $NombreRegla -ErrorAction SilentlyContinue
if ($reglaPrevia) {
    Write-Aviso "La regla de firewall ya existe - se actualiza"
    Remove-NetFirewallRule -DisplayName $NombreRegla -ErrorAction SilentlyContinue
}

try {
    New-NetFirewallRule -DisplayName $NombreRegla `
        -Direction Inbound -Action Allow -Protocol TCP `
        -LocalPort $Puerto -Profile Any -ErrorAction Stop | Out-Null
    Write-Ok "Firewall abierto para TCP $Puerto (perfiles Dominio/Privado/Publico)"
} catch {
    # Respaldo con netsh si el cmdlet falla
    Write-Aviso "New-NetFirewallRule fallo, probando con netsh..."
    $salida = netsh advfirewall firewall add rule `
        name="$NombreRegla" dir=in action=allow protocol=TCP localport=$Puerto 2>&1
    if ($LASTEXITCODE -eq 0) {
        Write-Ok "Firewall abierto (via netsh)"
    } else {
        Write-Fallo "No se pudo abrir el firewall: $salida"
    }
}

# ---------------------------------------------------------------------------
# 4. Verificacion
# ---------------------------------------------------------------------------
Write-Paso "Verificacion"

Write-Host "`n   -- portproxy --" -ForegroundColor White
$proxy = netsh interface portproxy show v4tov4
$proxy | ForEach-Object { Write-Host "   $_" }

if ($proxy -match "0\.0\.0\.0\s+$Puerto") {
    Write-Ok "La regla de portproxy esta activa"
} else {
    Write-Fallo "No se ve la regla de portproxy"
}

Write-Host "`n   -- firewall --" -ForegroundColor White
$fw = netsh advfirewall firewall show rule name="$NombreRegla" 2>&1
if ($fw -match "Habilitada|Enabled") {
    Write-Ok "Regla de firewall presente"
} else {
    Write-Fallo "No se encontro la regla de firewall"
}

Write-Host "`n   -- servicio --" -ForegroundColor White
$svcFinal = Get-Service -Name iphlpsvc
Write-Host "   Estado: $($svcFinal.Status)   Inicio: $((Get-Service iphlpsvc).StartType)"

# ---------------------------------------------------------------------------
# 5. Comprobar que la app responde
# ---------------------------------------------------------------------------
Write-Paso "Comprobar que el panel responde en el puerto $Puerto"

$respondio = $false
try {
    $r = Invoke-WebRequest -Uri "http://127.0.0.1:$Puerto" -UseBasicParsing -TimeoutSec 8
    Write-Ok "El panel responde localmente (HTTP $($r.StatusCode))"
    $respondio = $true
} catch {
    Write-Aviso "No responde en 127.0.0.1:$Puerto"
    Write-Host "   Puede que uvicorn no este arrancado. Arranca el panel y vuelve a probar." -ForegroundColor Yellow
}

# ---------------------------------------------------------------------------
# Resumen
# ---------------------------------------------------------------------------
Write-Host "`n================================================" -ForegroundColor White
Write-Host "  Listo" -ForegroundColor White
Write-Host "================================================" -ForegroundColor White

Write-Host "`n  Desde cualquier PC de la red abre:" -ForegroundColor White
Write-Host "     http://${IpServidor}:$Puerto" -ForegroundColor Cyan

if (-not $respondio) {
    Write-Host "`n  Recuerda arrancar el panel antes de probar:" -ForegroundColor Yellow
    Write-Host "     .venv\Scripts\python.exe -m uvicorn app.dashboard:app --host 0.0.0.0 --port $Puerto" -ForegroundColor Gray
} else {
    Write-Host "`n  Si no carga desde otra PC, revisa que no haya otra VPN" -ForegroundColor Gray
    Write-Host "  o firewall de terceros (antivirus) bloqueando el puerto." -ForegroundColor Gray
}

Write-Host "`n  Para deshacer todo:" -ForegroundColor White
Write-Host "     netsh interface portproxy delete v4tov4 listenport=$Puerto listenaddress=0.0.0.0" -ForegroundColor Gray
Write-Host "     Remove-NetFirewallRule -DisplayName `"$NombreRegla`"" -ForegroundColor Gray

Write-Host ""
Read-Host "Enter para salir"
