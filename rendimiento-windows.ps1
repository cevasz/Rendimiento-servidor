<#
  Diagnóstico de rendimiento para el PC Windows que hace de servidor.
  No instala nada: usa CIM/WMI (nombres no dependen del idioma de Windows).

  Uso (PowerShell):
    powershell -ExecutionPolicy Bypass -File rendimiento-windows.ps1            # mide 60 s
    powershell -ExecutionPolicy Bypass -File rendimiento-windows.ps1 -Segundos 120 -Salida C:\reporte.html
#>
param(
  [int]$Segundos = 60,
  [string]$Salida = ""
)
$ErrorActionPreference = 'SilentlyContinue'
$ProgressPreference = 'SilentlyContinue'
$ci = [Globalization.CultureInfo]::GetCultureInfo('es-CO')
function N($v, $d = 0) { ([double]$v).ToString("N$d", $ci) }
function B($b) {
  $u = 'B','KB','MB','GB','TB'; $i = 0; $v = [double]$b
  while ([math]::Abs($v) -ge 1024 -and $i -lt 4) { $v /= 1024; $i++ }
  "$(N $v 1) $($u[$i])"
}
function E($s) { [System.Net.WebUtility]::HtmlEncode([string]$s) }

# ------------------------------------------------------------ equipo
$os   = Get-CimInstance Win32_OperatingSystem
$cs   = Get-CimInstance Win32_ComputerSystem
$cpu  = @(Get-CimInstance Win32_Processor)
$bios = Get-CimInstance Win32_BIOS
if (-not $os -or -not $cpu) {
  Write-Host 'No se pudo leer WMI: sin esos datos el reporte saldría en ceros. Revise el servicio Winmgmt.' -ForegroundColor Red
  exit 1
}
$ramTotal = [double]$os.TotalVisibleMemorySize * 1024
$hilos = ($cpu | Measure-Object NumberOfLogicalProcessors -Sum).Sum
$nucleos = ($cpu | Measure-Object NumberOfCores -Sum).Sum
$encendido = (Get-Date) - $os.LastBootUpTime
$ips = @(Get-NetIPAddress -AddressFamily IPv4 | Where-Object { $_.IPAddress -notlike '127.*' -and $_.IPAddress -notlike '169.254.*' } | Select-Object -ExpandProperty IPAddress)

# ------------------------------------------------------------ muestreo
Write-Host "Midiendo $Segundos s..."
$serie = New-Object System.Collections.ArrayList
$procAcum = @{}
$n = 0
for ($k = 0; $k -lt $Segundos; $k++) {
  $p   = Get-CimInstance Win32_PerfFormattedData_PerfOS_Processor -Filter "Name='_Total'"
  $m   = Get-CimInstance Win32_OperatingSystem
  $dk  = Get-CimInstance Win32_PerfFormattedData_PerfDisk_PhysicalDisk -Filter "Name='_Total'"
  $net = @(Get-CimInstance Win32_PerfFormattedData_Tcpip_NetworkInterface)
  $mem = Get-CimInstance Win32_PerfFormattedData_PerfOS_Memory
  $usada = $ramTotal - [double]$m.FreePhysicalMemory * 1024
  [void]$serie.Add([pscustomobject]@{
    cpu   = [double]$p.PercentProcessorTime
    ram   = 100 * $usada / $ramTotal
    ramB  = $usada
    disco = [math]::Min(100, [double]$dk.PercentDiskTime)
    lect  = [double]$dk.DiskReadBytesPersec
    escr  = [double]$dk.DiskWriteBytesPersec
    cola  = [double]$dk.CurrentDiskQueueLength
    rx    = [double](($net | Measure-Object BytesReceivedPersec -Sum).Sum)
    tx    = [double](($net | Measure-Object BytesSentPersec -Sum).Sum)
    pagS  = [double]$mem.PagesInputPersec
  })
  if ($k % 5 -eq 0) {
    $n++
    Get-CimInstance Win32_PerfFormattedData_PerfProc_Process | Where-Object { $_.Name -notin '_Total','Idle' } | ForEach-Object {
      $nom = ($_.Name -replace '#\d+$','')
      if (-not $procAcum.ContainsKey($nom)) { $procAcum[$nom] = @{ cpu = 0.0; ram = 0.0 } }
      $procAcum[$nom].cpu += [double]$_.PercentProcessorTime
      $procAcum[$nom].ram += [double]$_.WorkingSetPrivate
    }
  }
  Start-Sleep -Milliseconds 700
}
foreach ($k in @($procAcum.Keys)) { $procAcum[$k].cpu /= $n; $procAcum[$k].ram /= $n }

function Prom($c) { ($serie | Measure-Object $c -Average).Average }
function Max($c)  { ($serie | Measure-Object $c -Maximum).Maximum }
$cpuProm = Prom cpu; $cpuMax = Max cpu
$ramProm = Prom ram; $ramMax = Max ram
$discoProm = Prom disco; $discoMax = Max disco
$pagProm = Prom pagS

# ------------------------------------------------------------ estado
$pf = @(Get-CimInstance Win32_PageFileUsage)
$pfUso = ($pf | Measure-Object CurrentUsage -Sum).Sum * 1MB
$pfTot = ($pf | Measure-Object AllocatedBaseSize -Sum).Sum * 1MB
$volumenes = @(Get-CimInstance Win32_LogicalDisk -Filter "DriveType=3")
$fisicos = @(Get-PhysicalDisk | Select-Object FriendlyName, MediaType, HealthStatus, OperationalStatus, Size, BusType)
$bat = Get-CimInstance Win32_Battery
$temps = @()
Get-CimInstance -Namespace root/wmi -ClassName MSAcpi_ThermalZoneTemperature | ForEach-Object {
  $temps += [pscustomobject]@{ n = ($_.InstanceName -replace '.*\\',''); c = [math]::Round($_.CurrentTemperature / 10 - 273.15, 0) }
}
$tempMax = ($temps | Measure-Object c -Maximum).Maximum
$plan = (powercfg /getactivescheme) -replace '.*\((.*)\).*','$1'
$desde = (Get-Date).AddDays(-1)
$eventos = @(Get-WinEvent -FilterHashtable @{ LogName = 'System'; Level = 1, 2; StartTime = $desde } -MaxEvents 500)
$evTop = $eventos | Group-Object ProviderName | Sort-Object Count -Descending | Select-Object -First 6
$apagados = @(Get-WinEvent -FilterHashtable @{ LogName = 'System'; Id = 41, 6008; StartTime = (Get-Date).AddDays(-30) })
$serviciosCaidos = @(Get-CimInstance Win32_Service -Filter "StartMode='Auto' AND State<>'Running'" |
  Where-Object { $_.Name -notmatch '^(gupdate|edgeupdate|MapsBroker|sppsvc|RemoteRegistry|TrustedInstaller|wuauserv|BITS|CDPSvc|WbioSrvc|GoogleUpdater.*|Intel.*|tiledatamodelsvc|ShellHWDetection|DoSvc|UsoSvc|WaaSMedicSvc|clr_optimization.*|sedsvc)$' })
$inicio = @(Get-CimInstance Win32_StartupCommand | Select-Object Name, Location)
$sql = @(Get-Service -Name 'MSSQL*','SQLAgent*','MSSQLServerOLAPService' | Select-Object Name, Status, StartType)
$sshd = Get-Service sshd
$defender = Get-MpComputerStatus
$hotfix = Get-HotFix | Sort-Object InstalledOn -Descending | Select-Object -First 1

# ------------------------------------------------------------ diagnóstico
$reco = New-Object System.Collections.ArrayList
function Add-Reco($nivel, $t) { [void]$reco.Add([pscustomobject]@{ n = $nivel; t = $t }) }
if ($ramProm -gt 85) { Add-Reco 'alta' "La RAM está casi llena ($(N $ramProm) % en promedio). Windows usa el archivo de paginación y todo se vuelve lento: cierre programas o amplíe la memoria." }
elseif ($ramProm -gt 70) { Add-Reco 'media' "La RAM está bastante ocupada ($(N $ramProm) % en promedio)." }
if ($pagProm -gt 50) { Add-Reco 'alta' "Windows está leyendo memoria desde el disco con frecuencia ($(N $pagProm) páginas/s): síntoma de RAM insuficiente." }
if ($cpuProm -gt 75) { Add-Reco 'alta' "El procesador trabaja casi al máximo ($(N $cpuProm) % en promedio)." }
elseif ($cpuMax -gt 90) { Add-Reco 'baja' "Hay picos de procesador de $(N $cpuMax) %; son normales si son cortos." }
if ($discoProm -gt 60) { Add-Reco 'alta' "El disco está ocupado $(N $discoProm) % del tiempo en promedio: es el cuello de botella. Si es un disco mecánico (HDD), cambiarlo por SSD es la mejora más grande posible." }
elseif ($discoMax -gt 95) { Add-Reco 'media' "El disco llega al 100 % de ocupación en algunos momentos." }
foreach ($v in $volumenes) {
  $p = 100 * (1 - $v.FreeSpace / $v.Size)
  if ($p -gt 90) { Add-Reco 'alta' "La unidad $($v.DeviceID) está $(N $p) % llena; Windows necesita espacio libre para funcionar bien." }
  elseif ($p -gt 80) { Add-Reco 'media' "La unidad $($v.DeviceID) está $(N $p) % llena." }
}
foreach ($d in $fisicos) { if ($d.HealthStatus -and $d.HealthStatus -ne 'Healthy') { Add-Reco 'alta' "El disco $($d.FriendlyName) reporta salud '$($d.HealthStatus)': haga copia de seguridad cuanto antes." } }
$sysDisk = Get-Partition -DriveLetter ($env:SystemDrive.TrimEnd(':')) | Get-Disk | Get-PhysicalDisk
if ($sysDisk.MediaType -eq 'HDD') { Add-Reco 'media' "Windows está instalado en un disco mecánico (HDD). Para un servidor, un SSD mejora mucho los tiempos de respuesta." }
elseif ($fisicos | Where-Object { $_.MediaType -eq 'HDD' }) { Add-Reco 'baja' "Hay un disco mecánico (HDD) además del SSD del sistema: guarde en el SSD las bases de datos y programas del servidor y deje el HDD para archivos y copias." }
if ($tempMax -ge 90) { Add-Reco 'alta' "Temperatura alta ($tempMax °C). Revise ventilación y polvo." } elseif ($tempMax -ge 80) { Add-Reco 'media' "Temperatura elevada ($tempMax °C)." }
if ($bat -and $bat.BatteryStatus -eq 1) { Add-Reco 'alta' "El equipo está funcionando con batería ($($bat.EstimatedChargeRemaining) %). Un servidor debe estar conectado a la corriente." }
if ($apagados.Count -gt 0) { Add-Reco 'media' "Hubo $($apagados.Count) apagados inesperados en los últimos 30 días (cortes de luz o bloqueos). Considere una UPS." }
$evRec = @($eventos | Where-Object { $_.TimeCreated -gt (Get-Date).AddHours(-2) })
if ($eventos.Count -ge 50) {
  $fuente = ($evTop | Select-Object -First 1).Name
  if ($evRec.Count -lt 5) { Add-Reco 'baja' "Hubo muchos errores del sistema en las últimas 24 h (principalmente '$fuente'), pero en las últimas 2 horas ya no se repiten: el problema parece resuelto." }
  else { Add-Reco 'alta' "Se están registrando muchos errores del sistema ($($evRec.Count) en las últimas 2 h, principalmente '$fuente')." }
}
if ($serviciosCaidos.Count -gt 0) { Add-Reco 'media' "Servicios automáticos detenidos: $((($serviciosCaidos | Select-Object -First 6).DisplayName) -join ', ')." }
if ($plan -match 'ahorro|saver|equilibrado|balanced') { Add-Reco 'baja' "Plan de energía: '$plan'. Para servidor conviene 'Alto rendimiento' y desactivar la suspensión." }
if ($encendido.TotalDays -gt 30) { Add-Reco 'baja' "Lleva $(N $encendido.TotalDays) días sin reiniciar; un reinicio periódico libera memoria y aplica actualizaciones." }
if ($defender -and -not $defender.RealTimeProtectionEnabled) { Add-Reco 'media' "La protección en tiempo real de Windows Defender está desactivada." }
if ($inicio.Count -gt 12) { Add-Reco 'baja' "Hay $($inicio.Count) programas que arrancan con Windows; quitar los innecesarios libera RAM." }
if ($reco.Count -eq 0) { Add-Reco 'ok' 'No se detectaron problemas durante la medición.' }

# ------------------------------------------------------------ HTML
function Graf($c, $color, $max, $fmt) {
  $vals = @($serie | ForEach-Object { $_.$c })
  if ($vals.Count -lt 2) { return '' }
  $top = if ($max) { $max } else { [math]::Max((($vals | Measure-Object -Maximum).Maximum) * 1.15, 1) }
  $w = 600; $h = 70
  $pts = for ($i = 0; $i -lt $vals.Count; $i++) {
    '{0},{1}' -f ([math]::Round($i * $w / ($vals.Count - 1), 1)).ToString([Globalization.CultureInfo]::InvariantCulture), ([math]::Round($h - ($vals[$i] / $top) * $h, 1)).ToString([Globalization.CultureInfo]::InvariantCulture)
  }
  $pts = $pts -join ' '
  $mx = ($vals | Measure-Object -Maximum).Maximum
  "<svg viewBox='0 0 $w $h' preserveAspectRatio='none' class='graf'><polygon points='0,$h $pts $w,$h' fill='$color' fill-opacity='.14'/><polyline points='$pts' fill='none' stroke='$color' stroke-width='2' vector-effect='non-scaling-stroke'/></svg><div class='eje'><span>máx. $(& $fmt $mx)</span><span>final $(& $fmt $vals[-1])</span></div>"
}
function Nivel($v, $med, $alto) { if ($v -ge $alto) { 'mal' } elseif ($v -ge $med) { 'reg' } else { 'bien' } }
function Barra($p) { "<div class='barra $(Nivel $p 75 90)'><i style='width:$([math]::Round([math]::Min(100,$p),1).ToString([Globalization.CultureInfo]::InvariantCulture))%'></i></div>" }
$pct = { param($v) "$(N $v) %" }
$bps = { param($v) "$(B $v)/s" }

$ac = -not ($bat -and $bat.BatteryStatus -eq 1)
$kpis = @(
  @('Procesador', "$(N $cpuProm) %", "pico $(N $cpuMax) % · $nucleos núcleos / $hilos hilos", (Nivel $cpuProm 50 80)),
  @('Memoria RAM', "$(N $ramProm) %", "$(B $serie[-1].ramB) de $(B $ramTotal)", (Nivel $ramProm 70 88)),
  @('Disco ocupado', "$(N $discoProm) %", "pico $(N $discoMax) %", (Nivel $discoProm 40 70)),
  @('Paginación', "$(N $pagProm 1)/s", "archivo: $(B $pfUso) de $(B $pfTot)", (Nivel $pagProm 20 50)),
  @('Temperatura', $(if ($tempMax) { "$tempMax °C" } else { '—' }), $(if ($tempMax) { 'zona térmica ACPI' } else { 'no disponible en este equipo' }), (Nivel ([double]$tempMax) 80 90)),
  @('Energía', $(if ($ac) { 'Corriente' } else { 'Batería' }), $(if ($bat) { "batería $($bat.EstimatedChargeRemaining) %" } else { 'sin batería' }), $(if ($ac) { 'bien' } else { 'mal' }))
)
$kHtml = ($kpis | ForEach-Object { "<div class='kpi $($_[3])'><span>$(E $_[0])</span><b>$(E $_[1])</b><small>$(E $_[2])</small></div>" }) -join ''
$rHtml = ($reco | ForEach-Object { "<li class='r-$($_.n)'>$(E $_.t)</li>" }) -join ''
$topCpu = ($procAcum.GetEnumerator() | Sort-Object { $_.Value.cpu } -Descending | Select-Object -First 10 | ForEach-Object { "<tr><td>$(E $_.Key)</td><td class='n'>$(N ($_.Value.cpu / $hilos) 1) %</td></tr>" }) -join ''
$topRam = ($procAcum.GetEnumerator() | Sort-Object { $_.Value.ram } -Descending | Select-Object -First 10 | ForEach-Object { "<tr><td>$(E $_.Key)</td><td class='n'>$(B $_.Value.ram)</td></tr>" }) -join ''
$vHtml = ($volumenes | ForEach-Object { $p = 100 * (1 - $_.FreeSpace / $_.Size); "<tr><td>$($_.DeviceID) $(E $_.VolumeName)</td><td>$(Barra $p)</td><td class='n'>$(B ($_.Size - $_.FreeSpace)) / $(B $_.Size)</td></tr>" }) -join ''
$fHtml = ($fisicos | ForEach-Object { "<tr><td>$(E $_.FriendlyName)</td><td>$(E $_.MediaType) · $(E $_.BusType)</td><td class='n'>$(E $_.HealthStatus)</td></tr>" }) -join ''
$eHtml = if ($evTop) { ($evTop | ForEach-Object { "<tr><td>$(E $_.Name)</td><td class='n'>$($_.Count)</td></tr>" }) -join '' } else { "<tr><td>Sin errores</td><td></td></tr>" }
$sHtml = (@($sql) + @($sshd) | Where-Object { $_ } | ForEach-Object { "<tr><td>$(E $_.Name)</td><td class='n'>$(E $_.Status)</td></tr>" }) -join ''
$cHtml = if ($serviciosCaidos) { ($serviciosCaidos | Select-Object -First 10 | ForEach-Object { "<tr><td>$(E $_.DisplayName)</td><td class='n'>$(E $_.State)</td></tr>" }) -join '' } else { "<tr><td>Ninguno</td><td></td></tr>" }
$iHtml = ($inicio | Select-Object -First 15 | ForEach-Object { "<tr><td>$(E $_.Name)</td></tr>" }) -join ''
$fecha = (Get-Date).ToString('dd/MM/yyyy HH:mm', $ci)
$cpuNombre = ($cpu[0].Name -replace '\s+', ' ').Trim()

$css = @'
:root{--bg:#f4f6f5;--card:#fff;--ink:#14302b;--mut:#5d716c;--line:#dde5e0;--ok:#1d7f5c;--reg:#b7791f;--mal:#b8352a;--acc:#2f6f9c}
@media (prefers-color-scheme:dark){:root{--bg:#0f1513;--card:#1a211f;--ink:#e6ede9;--mut:#93a39e;--line:#2b3532;--ok:#3fb68a;--reg:#d9a13a;--mal:#e05a4c;--acc:#6fa8d6}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.45 system-ui,"Segoe UI",sans-serif}
main{max-width:1100px;margin:0 auto;padding:16px}h1{font-size:22px;margin:4px 0}
h2{font-size:14px;margin:0 0 10px;color:var(--mut);text-transform:uppercase;letter-spacing:.06em}.sub{color:var(--mut);font-size:13px}
.grid{display:grid;gap:12px;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));margin:14px 0}
.kpi,.card{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:12px 14px}
.kpi span{font-size:12px;color:var(--mut)}.kpi b{display:block;font-size:24px;font-variant-numeric:tabular-nums}.kpi small{color:var(--mut);font-size:12px}
.kpi{border-left:5px solid var(--ok)}.kpi.reg{border-left-color:var(--reg)}.kpi.mal{border-left-color:var(--mal)}
.cards{display:grid;gap:12px;grid-template-columns:repeat(auto-fit,minmax(min(100%,330px),1fr))}
.graf{width:100%;height:70px;display:block}.eje{display:flex;justify-content:space-between;font-size:12px;color:var(--mut);margin:2px 0 12px}
.barra{height:8px;background:var(--line);border-radius:4px;overflow:hidden;min-width:60px}.barra i{display:block;height:100%;background:var(--ok)}
.barra.reg i{background:var(--reg)}.barra.mal i{background:var(--mal)}
table{width:100%;border-collapse:collapse;font-size:13px}td,th{padding:5px 4px;border-bottom:1px solid var(--line);text-align:left}
.n{text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap}
ul.reco{margin:0;padding-left:20px}ul.reco li{margin:6px 0}.r-alta{font-weight:600}.r-alta::marker{color:var(--mal)}.r-media::marker{color:var(--reg)}.r-ok::marker,.r-baja::marker{color:var(--ok)}
.nota{color:var(--mut);font-size:13px}
'@

$html = @"
<!doctype html><html lang="es"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Rendimiento $(E $env:COMPUTERNAME)</title><style>$css</style></head><body><main>
<h1>Diagnóstico del servidor · $(E $env:COMPUTERNAME)</h1>
<div class="sub">$fecha · medición de $Segundos s · $(E $cs.Manufacturer) $(E $cs.Model) · $(E $cpuNombre) · $(E $os.Caption) ($(E $os.OSArchitecture)) compilación $(E $os.BuildNumber) · encendido hace $(N $encendido.TotalHours 1) h · IP $(E ($ips -join ', '))</div>
<div class="grid">$kHtml</div>
<div class="card" style="margin-bottom:12px"><h2>Diagnóstico</h2><ul class="reco">$rHtml</ul></div>
<div class="cards">
<div class="card"><h2>Procesador</h2>$(Graf 'cpu' 'var(--acc)' 100 $pct)</div>
<div class="card"><h2>Memoria</h2>$(Graf 'ram' 'var(--reg)' 100 $pct)<div class="sub">Lecturas de memoria desde disco (páginas/s)</div>$(Graf 'pagS' 'var(--mal)' $null { param($v) N $v 0 })</div>
<div class="card"><h2>Disco</h2><div class="sub">Tiempo ocupado</div>$(Graf 'disco' 'var(--acc)' 100 $pct)<div class="sub">Lectura $(B (Prom lect))/s · escritura $(B (Prom escr))/s · cola media $(N (Prom cola) 1)</div><table style="margin-top:8px">$vHtml</table><table style="margin-top:8px">$fHtml</table></div>
<div class="card"><h2>Red</h2><div class="sub">Recibido</div>$(Graf 'rx' 'var(--ok)' $null $bps)<div class="sub">Enviado</div>$(Graf 'tx' 'var(--acc)' $null $bps)</div>
<div class="card"><h2>Procesos que más CPU usan</h2><table>$topCpu</table><p class="nota">% del procesador completo, promedio de la medición.</p></div>
<div class="card"><h2>Procesos que más RAM usan</h2><table>$topRam</table><p class="nota">Memoria privada, agrupada por programa.</p></div>
<div class="card"><h2>Servicios del servidor</h2><table>$sHtml</table><h2 style="margin-top:14px">Automáticos detenidos</h2><table>$cHtml</table></div>
<div class="card"><h2>Errores del sistema (24 h)</h2><table>$eHtml</table><p class="nota">$($eventos.Count) errores críticos/graves · $($apagados.Count) apagados inesperados en 30 días.</p></div>
<div class="card"><h2>Arrancan con Windows</h2><table>$iHtml</table><p class="nota">Plan de energía: $(E $plan) · Última actualización: $(E $hotfix.HotFixID) $(if ($hotfix.InstalledOn) { $hotfix.InstalledOn.ToString('dd/MM/yyyy') }) · Defender en tiempo real: $(if ($defender.RealTimeProtectionEnabled) { 'activo' } else { 'inactivo o desconocido' })</p></div>
</div></main></body></html>
"@

if (-not $Salida) { $Salida = Join-Path (Get-Location) ("rendimiento-{0}.html" -f (Get-Date -Format 'yyyyMMdd-HHmm')) }
[IO.File]::WriteAllText($Salida, $html, (New-Object Text.UTF8Encoding $false))
Write-Host "Reporte: $Salida"
$reco | ForEach-Object { Write-Host "  [$($_.n)] $($_.t)" }
