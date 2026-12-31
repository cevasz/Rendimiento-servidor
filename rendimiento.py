#!/usr/bin/env python3
"""Monitor de rendimiento para el equipo que hace de servidor (Linux).

Sin dependencias: lee /proc y /sys, y `docker stats` si Docker está disponible.

Uso:
  python3 rendimiento.py                    # muestrea 60 s y escribe un reporte HTML
  python3 rendimiento.py -s 120 -o rep.html # duración y archivo de salida
  python3 rendimiento.py --servir 8090      # tablero en vivo, solo en este equipo
  python3 rendimiento.py --servir 8090 --red  # visible para toda la red, sin contraseña
"""
import argparse, glob, html, json, os, platform, re, socket, subprocess, threading, time
from collections import deque
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# ---------------------------------------------------------------- lectura
def leer(path, default=''):
    try:
        with open(path) as f: return f.read().strip()
    except OSError: return default

def cpu_tiempos():
    out = {}
    for l in leer('/proc/stat').splitlines():
        if l.startswith('cpu'):
            p = l.split(); v = list(map(int, p[1:9]))
            idle = v[3] + v[4]
            out[p[0]] = (sum(v), idle)
    return out

def meminfo():
    m = {}
    for l in leer('/proc/meminfo').splitlines():
        k, v = l.split(':', 1); m[k] = int(v.split()[0]) * 1024
    return m

def presion():
    out = {}
    for r in ('cpu', 'memory', 'io'):
        t = leer(f'/proc/pressure/{r}')
        for l in t.splitlines():
            if l.startswith('some'):
                out[r] = float(dict(x.split('=') for x in l.split()[1:])['avg10'])
    return out

def discos():
    out = {}
    for l in leer('/proc/diskstats').splitlines():
        p = l.split()
        n = p[2]
        if n.startswith(('loop', 'ram', 'zram', 'dm-')) or (n[-1].isdigit() and not re.fullmatch(r'nvme\d+n\d+|mmcblk\d+', n)):
            continue
        out[n] = (int(p[5]) * 512, int(p[9]) * 512, int(p[12]))  # bytes leídos, escritos, ms ocupado
    return out

def red():
    out = {}
    for l in leer('/proc/net/dev').splitlines()[2:]:
        n, d = l.split(':', 1); n = n.strip(); d = d.split()
        if n == 'lo' or n.startswith(('docker', 'veth', 'br-', 'virbr')): continue
        out[n] = (int(d[0]), int(d[8]))
    return out

def temperaturas():
    out = []
    for h in glob.glob('/sys/class/hwmon/hwmon*'):
        nombre = leer(f'{h}/name')
        for t in glob.glob(f'{h}/temp*_input'):
            v = leer(t)
            if not v: continue
            et = leer(t.replace('_input', '_label')) or nombre
            out.append((f'{nombre}: {et}' if et != nombre else nombre, int(v) / 1000))
    return sorted(out, key=lambda x: -x[1])

def energia():
    bat = {}
    for b in glob.glob('/sys/class/power_supply/BAT*'):
        bat = {'carga': int(leer(f'{b}/capacity', '0') or 0), 'estado': leer(f'{b}/status')}
    ac = any(leer(f'{a}/online') == '1' for a in glob.glob('/sys/class/power_supply/A*'))
    return bat, ac

def frecuencia():
    fs = [int(leer(f) or 0) for f in glob.glob('/sys/devices/system/cpu/cpu*/cpufreq/scaling_cur_freq')]
    return (sum(fs) / len(fs) / 1000) if fs else 0

def procesos():
    out = {}
    pagina = os.sysconf('SC_PAGE_SIZE')
    for d in glob.glob('/proc/[0-9]*'):
        try:
            st = leer(f'{d}/stat')
            if not st: continue
            nombre = st[st.index('(') + 1:st.rindex(')')]
            campos = st[st.rindex(')') + 2:].split()
            ticks = int(campos[11]) + int(campos[12])
            rss = int(leer(f'{d}/statm', '0 0').split()[1]) * pagina
            out[int(d[6:])] = (nombre, ticks, rss)
        except (ValueError, IndexError): pass
    return out

def docker_stats():
    try:
        r = subprocess.run(['docker', 'stats', '--no-stream', '--format', '{{json .}}'],
                           capture_output=True, text=True, timeout=20)
        return [json.loads(l) for l in r.stdout.splitlines() if l.strip()]
    except Exception:
        return None

def info_equipo():
    modelo = next((l.split(':', 1)[1].strip() for l in leer('/proc/cpuinfo').splitlines() if l.startswith('model name')), platform.processor())
    so = next((l.split('=', 1)[1].strip('"') for l in leer('/etc/os-release').splitlines() if l.startswith('PRETTY_NAME')), platform.system())
    up = float(leer('/proc/uptime', '0').split()[0])
    return {'host': socket.gethostname(), 'cpu': modelo, 'nucleos': os.cpu_count(), 'so': so,
            'kernel': platform.release(), 'encendido_h': up / 3600,
            'ram': meminfo().get('MemTotal', 0), 'ips': ips()}

def ips():
    try:
        r = subprocess.run(['hostname', '-I'], capture_output=True, text=True, timeout=5)
        return r.stdout.split()
    except Exception:
        return []

# ---------------------------------------------------------------- muestreo
class Muestreador:
    def __init__(self, maximo=600):
        self.serie = deque(maxlen=maximo)
        self.prev = None
        self.proc_ram = {}
        self.lock = threading.Lock()

    def tomar(self):
        ahora = time.time()
        c, d, n, p = cpu_tiempos(), discos(), red(), procesos()
        if self.prev:
            t0, c0, d0, n0, p0 = self.prev
            dt = ahora - t0
            def pct(k):
                tot, idle = c[k][0] - c0[k][0], c[k][1] - c0[k][1]
                return 100 * (1 - idle / tot) if tot else 0
            nucleos = [pct(k) for k in sorted(c) if k != 'cpu']
            m = meminfo()
            usada = m['MemTotal'] - m['MemAvailable']
            swap = m['SwapTotal'] - m['SwapFree']
            disco_l = sum(d[k][0] - d0[k][0] for k in d if k in d0) / dt
            disco_e = sum(d[k][1] - d0[k][1] for k in d if k in d0) / dt
            ocup = max([(d[k][2] - d0[k][2]) / (dt * 10) for k in d if k in d0] or [0])
            rx = sum(n[k][0] - n0[k][0] for k in n if k in n0) / dt
            tx = sum(n[k][1] - n0[k][1] for k in n if k in n0) / dt
            hz = os.sysconf('SC_CLK_TCK')
            with self.lock:
                proc_cpu, self.proc_ram = {}, {}
                for pid, (nom, ticks, rss) in p.items():
                    if pid in p0 and ticks > p0[pid][1]:
                        proc_cpu[nom] = proc_cpu.get(nom, 0) + (ticks - p0[pid][1]) / hz
                    self.proc_ram[nom] = self.proc_ram.get(nom, 0) + rss
                temps = temperaturas()
                self.serie.append({
                    't': ahora, 'dt': dt, 'proc_cpu': proc_cpu, 'cpu': pct('cpu'), 'nucleos': nucleos,
                    'ram': 100 * usada / m['MemTotal'], 'ram_b': usada,
                    'swap': 100 * swap / m['SwapTotal'] if m['SwapTotal'] else 0, 'swap_b': swap,
                    'disco_l': disco_l, 'disco_e': disco_e, 'disco_ocup': min(ocup, 100),
                    'rx': rx, 'tx': tx, 'carga': os.getloadavg(), 'presion': presion(),
                    'temp': temps[0][1] if temps else None, 'mhz': frecuencia(),
                })
        self.prev = (ahora, c, d, n, p)

# ---------------------------------------------------------------- análisis
def fmt_b(b):
    for u in ('B', 'KB', 'MB', 'GB', 'TB'):
        if abs(b) < 1024: return f'{b:,.1f} {u}'.replace(',', 'X').replace('.', ',').replace('X', '.')
        b /= 1024
    return f'{b:.1f} PB'

def num(x, d=1):
    return f'{x:,.{d}f}'.replace(',', 'X').replace('.', ',').replace('X', '.')

def recomendaciones(res):
    r = []
    if res['swap_max'] > 40:
        r.append(('alta', f"Se está usando mucha memoria de intercambio (swap hasta {num(res['swap_max'],0)} %). "
                  "La RAM se queda corta: el sistema mueve memoria al disco y todo se vuelve más lento. "
                  "Cierre programas que no use (navegador, editores) o considere ampliar la RAM."))
    if res['ram_prom'] > 85:
        r.append(('alta', f"La RAM está casi llena ({num(res['ram_prom'],0)} % en promedio)."))
    elif res['ram_prom'] > 70:
        r.append(('media', f"La RAM está bastante ocupada ({num(res['ram_prom'],0)} % en promedio)."))
    if res['psi'].get('memory', 0) > 5:
        r.append(('alta', f"Hay procesos esperando por memoria ({num(res['psi']['memory'])} % del tiempo)."))
    if res['psi'].get('io', 0) > 10:
        r.append(('media', f"Hay espera por disco ({num(res['psi']['io'])} % del tiempo)."))
    if res['cpu_prom'] > 75:
        r.append(('alta', f"El procesador trabaja casi al máximo ({num(res['cpu_prom'],0)} % en promedio)."))
    elif res['cpu_max'] > 90:
        r.append(('baja', f"Hay picos de procesador de {num(res['cpu_max'],0)} %, normales si son cortos."))
    if res['temp_max'] and res['temp_max'] >= 90:
        r.append(('alta', f"Temperatura alta ({num(res['temp_max'],0)} °C). Revise ventilación; un portátil cerrado o sobre tela se calienta."))
    elif res['temp_max'] and res['temp_max'] >= 80:
        r.append(('media', f"Temperatura elevada ({num(res['temp_max'],0)} °C)."))
    bat, ac = res['energia']
    if bat and not ac:
        r.append(('alta', f"El equipo está funcionando con batería ({bat.get('carga')} %). Como servidor debe estar conectado a la corriente."))
    if res['disco_raiz'] > 85:
        r.append(('media', f"El disco está {num(res['disco_raiz'],0)} % lleno."))
    if not r:
        r.append(('ok', 'No se detectaron problemas durante la medición.'))
    return r

def resumir(serie, proc_ram, info):
    s = list(serie)
    prom = lambda k: sum(x[k] for x in s) / len(s)
    mx = lambda k: max(x[k] for x in s)
    temps = [x['temp'] for x in s if x['temp'] is not None]
    st = os.statvfs('/')
    raiz = 100 * (1 - st.f_bavail / st.f_blocks)
    discos_uso = []
    vistos = set()
    for l in leer('/proc/mounts').splitlines():
        dev, mnt, fs = l.split()[:3]
        if not dev.startswith('/dev/') or dev in vistos: continue
        vistos.add(dev)
        try:
            v = os.statvfs(mnt)
            tot = v.f_blocks * v.f_frsize; libre = v.f_bavail * v.f_frsize
            discos_uso.append((mnt, dev, tot, tot - libre, 100 * (1 - libre / tot) if tot else 0))
        except OSError: pass
    dur = s[-1]['t'] - s[0]['t'] if len(s) > 1 else 1
    medido, acum = sum(x['dt'] for x in s), {}  # lo mismo que cubre la ventana: en vivo es solo lo último
    for x in s:
        for n, v in x['proc_cpu'].items(): acum[n] = acum.get(n, 0) + v
    top_cpu = sorted(((n, v / medido * 100) for n, v in acum.items()), key=lambda x: -x[1])[:10]
    top_ram = sorted(proc_ram.items(), key=lambda x: -x[1])[:10]
    res = {
        'info': info, 'n': len(s), 'dur': dur, 'desde': s[0]['t'], 'hasta': s[-1]['t'],
        'cpu_prom': prom('cpu'), 'cpu_max': mx('cpu'), 'ram_prom': prom('ram'), 'ram_max': mx('ram'),
        'ram_b': s[-1]['ram_b'], 'swap_max': mx('swap'), 'swap_b': s[-1]['swap_b'],
        'temp_max': max(temps) if temps else None, 'temp_prom': sum(temps) / len(temps) if temps else None,
        'disco_l': prom('disco_l'), 'disco_e': prom('disco_e'), 'disco_ocup': mx('disco_ocup'),
        'rx': prom('rx'), 'tx': prom('tx'), 'carga': s[-1]['carga'], 'psi': s[-1]['presion'],
        'nucleos': [sum(x['nucleos'][i] for x in s) / len(s) for i in range(len(s[-1]['nucleos']))],
        'mhz': prom('mhz'), 'discos': discos_uso, 'disco_raiz': raiz,
        'top_cpu': top_cpu, 'top_ram': top_ram, 'temps': temperaturas(), 'energia': energia(),
        'serie': s,
    }
    res['reco'] = recomendaciones(res)
    return res

# ---------------------------------------------------------------- HTML
def grafica(serie, clave, color, maximo=None, alto=70, formato=lambda v: num(v, 0) + ' %'):
    vals = [x[clave] for x in serie]
    if len(vals) < 2: return ''
    top = maximo or max(max(vals) * 1.15, 1)
    w = 600
    pts = ' '.join(f'{i * w / (len(vals) - 1):.1f},{alto - (v / top) * alto:.1f}' for i, v in enumerate(vals))
    area = f'0,{alto} {pts} {w},{alto}'
    return (f'<svg viewBox="0 0 {w} {alto}" preserveAspectRatio="none" class="graf" role="img" '
            f'aria-label="{clave}: último {formato(vals[-1])}, máximo {formato(max(vals))}">'
            f'<polygon points="{area}" fill="{color}" fill-opacity=".14"/>'
            f'<polyline points="{pts}" fill="none" stroke="{color}" stroke-width="2" vector-effect="non-scaling-stroke"/></svg>'
            f'<div class="eje"><span>máx. {formato(max(vals))}</span><span>actual {formato(vals[-1])}</span></div>')

def nivel(v, med, alto):
    return 'mal' if v >= alto else 'reg' if v >= med else 'bien'

def barra(pct, cls=''):
    return f'<div class="barra {cls}"><i style="width:{max(0, min(100, pct)):.1f}%"></i></div>'

def html_reporte(res, docker, en_vivo=False):
    i = res['info']
    e = html.escape
    bat, ac = res['energia']
    desde = datetime.fromtimestamp(res['desde']).strftime('%d/%m/%Y %H:%M:%S')
    hasta = datetime.fromtimestamp(res['hasta']).strftime('%H:%M:%S')
    kpis = [
        ('Procesador', f"{num(res['cpu_prom'],0)} %", f"pico {num(res['cpu_max'],0)} % · {num(res['mhz']/1000,2)} GHz", nivel(res['cpu_prom'], 50, 80)),
        ('Memoria RAM', f"{num(res['ram_prom'],0)} %", f"{fmt_b(res['ram_b'])} de {fmt_b(i['ram'])}", nivel(res['ram_prom'], 70, 88)),
        ('Swap', f"{num(res['swap_max'],0)} %", f"{fmt_b(res['swap_b'])} en disco", nivel(res['swap_max'], 25, 50)),
        ('Temperatura', f"{num(res['temp_max'],0)} °C" if res['temp_max'] else '—', 'máxima medida', nivel(res['temp_max'] or 0, 80, 90)),
        ('Carga', ' / '.join(num(x, 1) for x in res['carga']), f"1, 5 y 15 min · {i['nucleos']} hilos", nivel(res['carga'][1] / i['nucleos'] * 100, 70, 100)),
        ('Energía', 'Corriente' if ac or not bat else 'Batería', f"batería {bat.get('carga','—')} % · {bat.get('estado','')}" if bat else 'sin batería', 'bien' if ac or not bat else 'reg'),
    ]
    k_html = ''.join(f'<div class="kpi {c}"><span>{e(t)}</span><b>{e(v)}</b><small>{e(sub)}</small></div>' for t, v, sub, c in kpis)
    reco = ''.join(f'<li class="r-{c}">{e(t)}</li>' for c, t in res['reco'])
    nuc = ''.join(f'<div class="nuc"><span>{n}</span>{barra(v, nivel(v,60,85))}<em>{num(v,0)}%</em></div>' for n, v in enumerate(res['nucleos']))
    tcpu = ''.join(f'<tr><td>{e(n)}</td><td class="n">{num(v,1)} %</td></tr>' for n, v in res['top_cpu'])
    tram = ''.join(f'<tr><td>{e(n)}</td><td class="n">{fmt_b(v)}</td></tr>' for n, v in res['top_ram'])
    dsk = ''.join(f'<tr><td>{e(m)}</td><td>{barra(p, nivel(p,75,90))}</td><td class="n">{fmt_b(u)} / {fmt_b(t)}</td></tr>' for m, d, t, u, p in res['discos'])
    tmp = ''.join(f'<tr><td>{e(n)}</td><td class="n">{num(v,0)} °C</td></tr>' for n, v in res['temps'][:8])
    if docker is None:
        dk = '<p class="nota">Docker no está disponible para este usuario.</p>'
    elif not docker:
        dk = '<p class="nota">No hay contenedores en ejecución.</p>'
    else:
        dk = '<table><tr><th>Contenedor</th><th class="n">CPU</th><th class="n">Memoria</th></tr>' + ''.join(
            f"<tr><td>{e(c.get('Name',''))}</td><td class='n'>{e(c.get('CPUPerc',''))}</td><td class='n'>{e(c.get('MemUsage',''))}</td></tr>" for c in docker) + '</table>'
    s = res['serie']
    refresco = '<meta http-equiv="refresh" content="5">' if en_vivo else ''
    titulo = 'En vivo' if en_vivo else 'Reporte'
    return f'''<!doctype html><html lang="es"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">{refresco}
<title>Rendimiento {e(i['host'])}</title>
<style>
:root{{--bg:#f4f6f5;--card:#fff;--ink:#14302b;--mut:#5d716c;--line:#dde5e0;--ok:#1d7f5c;--reg:#b7791f;--mal:#b8352a;--acc:#2f6f9c}}
@media (prefers-color-scheme:dark){{:root{{--bg:#0f1513;--card:#1a211f;--ink:#e6ede9;--mut:#93a39e;--line:#2b3532;--ok:#3fb68a;--reg:#d9a13a;--mal:#e05a4c;--acc:#6fa8d6}}}}
*{{box-sizing:border-box}}body{{margin:0;background:var(--bg);color:var(--ink);font:15px/1.45 system-ui,"Noto Sans",sans-serif}}
main{{max-width:1100px;margin:0 auto;padding:16px}}
h1{{font-size:22px;margin:4px 0}}h2{{font-size:15px;margin:0 0 10px;color:var(--mut);text-transform:uppercase;letter-spacing:.06em}}
.sub{{color:var(--mut);font-size:13px}}
.grid{{display:grid;gap:12px;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));margin:14px 0}}
.kpi,.card{{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:12px 14px}}
.kpi span{{font-size:12px;color:var(--mut)}}.kpi b{{display:block;font-size:24px;font-variant-numeric:tabular-nums}}.kpi small{{color:var(--mut);font-size:12px}}
.kpi{{border-left:5px solid var(--ok)}}.kpi.reg{{border-left-color:var(--reg)}}.kpi.mal{{border-left-color:var(--mal)}}
.cards{{display:grid;gap:12px;grid-template-columns:repeat(auto-fit,minmax(min(100%,330px),1fr))}}
.graf{{width:100%;height:70px;display:block}}.eje{{display:flex;justify-content:space-between;font-size:12px;color:var(--mut);margin:2px 0 12px}}
.barra{{height:8px;background:var(--line);border-radius:4px;overflow:hidden;min-width:60px}}.barra i{{display:block;height:100%;background:var(--ok)}}
.barra.reg i{{background:var(--reg)}}.barra.mal i{{background:var(--mal)}}
.nuc{{display:grid;grid-template-columns:22px 1fr 40px;gap:6px;align-items:center;font-size:12px;color:var(--mut)}}.nuc em{{font-style:normal;text-align:right}}
table{{width:100%;border-collapse:collapse;font-size:13px}}td,th{{padding:5px 4px;border-bottom:1px solid var(--line);text-align:left}}th{{color:var(--mut);font-weight:600}}
.n{{text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap}}
ul.reco{{margin:0;padding-left:20px}}ul.reco li{{margin:6px 0}}.r-alta::marker{{color:var(--mal)}}.r-media::marker{{color:var(--reg)}}.r-ok::marker,.r-baja::marker{{color:var(--ok)}}
.r-alta{{font-weight:600}}.nota{{color:var(--mut);font-size:13px}}
</style></head><body><main>
<h1>Rendimiento del servidor · {e(i['host'])}</h1>
<div class="sub">{titulo}: {desde} – {hasta} ({num(res['dur'],0)} s, {res['n']} muestras) · {e(i['cpu'])} · {e(i['so'])} · kernel {e(i['kernel'])} · encendido hace {num(i['encendido_h'],1)} h · IP {e(', '.join(i['ips'][:2]))}</div>
<div class="grid">{k_html}</div>
<div class="card" style="margin-bottom:12px"><h2>Diagnóstico</h2><ul class="reco">{reco}</ul></div>
<div class="cards">
<div class="card"><h2>Procesador</h2>{grafica(s,'cpu','var(--acc)',100)}<div style="display:grid;gap:4px">{nuc}</div></div>
<div class="card"><h2>Memoria</h2><div class="sub">RAM</div>{grafica(s,'ram','var(--reg)',100)}<div class="sub">Swap</div>{grafica(s,'swap','var(--mal)',100)}</div>
<div class="card"><h2>Disco</h2><div class="sub">Tiempo ocupado del disco</div>{grafica(s,'disco_ocup','var(--acc)',100)}
<div class="sub">Lectura {fmt_b(res['disco_l'])}/s · escritura {fmt_b(res['disco_e'])}/s (promedio)</div><table style="margin-top:8px">{dsk}</table></div>
<div class="card"><h2>Red</h2><div class="sub">Recibido</div>{grafica(s,'rx','var(--ok)',None,formato=lambda v: fmt_b(v)+'/s')}<div class="sub">Enviado</div>{grafica(s,'tx','var(--acc)',None,formato=lambda v: fmt_b(v)+'/s')}</div>
<div class="card"><h2>Procesos que más CPU usan</h2><table>{tcpu}</table><p class="nota">% de un núcleo durante la medición, agrupado por programa.</p></div>
<div class="card"><h2>Procesos que más RAM usan</h2><table>{tram}</table></div>
<div class="card"><h2>Contenedores Docker</h2>{dk}</div>
<div class="card"><h2>Temperaturas</h2><table>{tmp}</table><p class="nota">Presión (espera) último 10 s: CPU {num(res['psi'].get('cpu',0))} % · memoria {num(res['psi'].get('memory',0))} % · disco {num(res['psi'].get('io',0))} %</p></div>
</div></main></body></html>'''

# ---------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('-s', '--segundos', type=int, default=60, help='duración de la medición (por defecto 60)')
    ap.add_argument('-o', '--salida', help='archivo HTML de salida')
    ap.add_argument('--servir', type=int, metavar='PUERTO', help='tablero en vivo en ese puerto')
    ap.add_argument('--red', action='store_true', help='con --servir: acepta conexiones de otros equipos (no pide contraseña)')
    a = ap.parse_args()
    info = info_equipo()
    m = Muestreador()

    if a.servir:
        def bucle():
            while True:
                m.tomar(); time.sleep(1)
        threading.Thread(target=bucle, daemon=True).start()
        cache = {'docker': None, 't': 0}
        class H(BaseHTTPRequestHandler):
            def do_GET(self):
                # Evita que una web ajena lea el tablero mediante DNS rebinding.
                if not a.red and self.headers.get('Host', '').rsplit(':', 1)[0] not in ('localhost', '127.0.0.1'):
                    self.send_error(403); return
                if self.path not in ('/', '/index.html'):
                    self.send_error(404); return
                if time.time() - cache['t'] > 15:
                    cache['docker'] = docker_stats(); cache['t'] = time.time()
                with m.lock:
                    if len(m.serie) < 2:
                        cuerpo = '<meta http-equiv="refresh" content="2"><p>Midiendo…</p>'
                    else:
                        cuerpo = html_reporte(resumir(list(m.serie)[-300:], m.proc_ram, info), cache['docker'], True)
                b = cuerpo.encode()
                self.send_response(200); self.send_header('Content-Type', 'text/html; charset=utf-8')
                self.send_header('Content-Length', str(len(b))); self.end_headers(); self.wfile.write(b)
            def log_message(self, *x): pass
        en_red = f"  (en la red: {', '.join(f'http://{ip}:{a.servir}' for ip in info['ips'][:2])})" if a.red else ''
        print(f"Tablero en vivo: http://localhost:{a.servir}{en_red}")
        ThreadingHTTPServer(('0.0.0.0' if a.red else '127.0.0.1', a.servir), H).serve_forever()
        return

    print(f'Midiendo {a.segundos} s…', flush=True)
    for k in range(a.segundos + 1):
        m.tomar()
        if k < a.segundos: time.sleep(1)
    res = resumir(m.serie, m.proc_ram, info)
    salida = a.salida or f"rendimiento-{datetime.now():%Y%m%d-%H%M}.html"
    with open(salida, 'w', encoding='utf-8') as f:
        f.write(html_reporte(res, docker_stats()))
    print(f'Reporte: {os.path.abspath(salida)}')
    for c, t in res['reco']:
        print(f'  [{c}] {t}')

if __name__ == '__main__':
    main()
