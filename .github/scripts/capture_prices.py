"""
Captura precios del Ministerio de Energía y añade snapshot a data/historico_precios.json
Corre en GitHub Actions cada 5 minutos.
"""
import json
import os
import sys
import time
import urllib.request
from datetime import datetime, timezone

HISTORICO_PATH = 'data/historico_precios.json'
# Snapshot por estación (último precio visto, para poder detectar cambios) y eventos de
# cambio de precio por estación — esto corre en GitHub Actions cada 5 min (ver capture_prices.yml), así que a
# diferencia del histórico local del navegador NO depende de que nadie tenga la app abierta.
STATION_SNAPSHOT_PATH = 'data/estaciones_snapshot.json'
STATION_EVENTS_PATH   = 'data/estaciones_eventos.json'
STATION_EVENTS_MAX_AGE_DAYS = 60
# BUG FIX (2026-12-04: el Ministerio movió el servicio — sedeaplicaciones.minetur.gob.es
# devolvía 503 desde hace días; probado en vivo que energia.serviciosmin.gob.es sí responde,
# mismo path y formato — ver también el mismo fix en MINISTRY dentro de index.html).
API_URL = 'https://energia.serviciosmin.gob.es/ServiciosRESTCarburantes/PreciosCarburantes/EstacionesTerrestres/'

# Mismas marcas que BPP_GROUPS en la app
BRANDS = {
    'ballenoil':     {'brands': ['BALLENOIL'],               'exact': False},
    'plenergy':      {'brands': ['PLENERGY'],                 'exact': False},
    'petroprix':     {'brands': ['PETROPRIX'],                'exact': False},
    'carrefour':     {'brands': ['CARREFOUR'],                'exact': False},
    'carrefour_club':{'brands': ['CARREFOUR'],                'exact': False},
    'alcampo':       {'brands': ['ALCAMPO'],                  'exact': False},
    'galp':          {'brands': ['GALP'],                     'exact': True },
    'galp_energia':  {'brands': ['GALP ENERGIA'],             'exact': True },
    'repsol':        {'brands': ['REPSOL', 'CAMPSA'],         'exact': False},
    'bp':            {'brands': ['BP'],                       'exact': False},
    'shell':         {'brands': ['SHELL'],                    'exact': True },
    'shell_express': {'brands': ['SHELL EXPRESS'],            'exact': True },
    'moeve':         {'brands': ['MOEVE', 'CEPSA'],           'exact': False},
}


def match_brand(cfg, rotulo):
    r = rotulo.strip().upper()
    if cfg['exact']:
        return any(b == r for b in cfg['brands'])
    return any(b in r or r in b for b in cfg['brands'])


def parse_price(s):
    if not s or not s.strip():
        return None
    try:
        return float(s.strip().replace(',', '.'))
    except ValueError:
        return None


def avg(values):
    v = [x for x in values if x is not None]
    return round(sum(v) / len(v), 4) if v else None


def fetch_ministry():
    # 2026-12-11: desde GitHub Actions la API no responde (bloqueo de red confirmado con
    # curl, 3 reintentos de 90s sin éxito). Ahora un único intento corto: si falla, main()
    # pasa al Excel del Geoportal (fetch_geoportal) en vez de gastar minutos esperando.
    req = urllib.request.Request(
        API_URL,
        headers={
            'Accept': 'application/json',
            'User-Agent': 'Mozilla/5.0 ballenoil-strategy/1.0'
        }
    )
    with urllib.request.urlopen(req, timeout=45) as resp:
        raw = resp.read().decode('utf-8')
    return json.loads(raw)


# ── Fuente alternativa: Excel del Geoportal ──────────────────────────────────────────────
# Mismos precios que la API (lo publica el mismo Ministerio, se regenera 1 vez por hora),
# pero SIN el IDEESS. El IDEESS se recupera cruzando cada fila con la tabla de referencia
# (STATION_REF_PATH), que se reescribe sola cada vez que la API sí responde. Orden de
# desempate probado el 2026-12-11 contra la API: coordenadas → CP+dirección → margen →
# rótulo = 11.543/11.543 emparejadas, 0 IDEESS repetidos.
GEOPORTAL_XLS_URL = 'https://geoportalgasolineras.es/geoportal/resources/files/preciosEESS_es.xls'
STATION_REF_PATH  = 'data/estaciones_referencia.json'
AVISO_REFERENCIA_PATH = 'aviso_referencia.txt'   # no se sube al repo: solo lo lee el workflow
AVISO_SIN_EMPAREJAR   = 50


def _norm(s):
    return ' '.join(str(s or '').upper().split())


def _coord_key(lat, lng):
    try:
        return (round(float(str(lat).replace(',', '.')), 5), round(float(str(lng).replace(',', '.')), 5))
    except ValueError:
        return None


def save_station_ref(lista):
    """Guarda IDEESS + datos de localización de todas las estaciones (desde la API)."""
    rows = [[s.get('IDEESS'), s.get('Latitud'), s.get('Longitud (WGS84)'), s.get('C.P.'),
             s.get('Dirección'), s.get('Margen'), s.get('Rótulo')] for s in lista if s.get('IDEESS')]
    os.makedirs('data', exist_ok=True)
    with open(STATION_REF_PATH, 'w', encoding='utf-8') as f:
        json.dump({'v': 1, 'campos': ['IDEESS', 'Latitud', 'Longitud', 'CP', 'Direccion', 'Margen', 'Rotulo'],
                   'estaciones': rows}, f, ensure_ascii=False, separators=(',', ':'))


def _match_ideess(rows_xls):
    """Asigna IDEESS a cada fila del Excel usando la tabla de referencia."""
    if not os.path.exists(STATION_REF_PATH):
        print(f'AVISO: no existe {STATION_REF_PATH} — sin IDEESS no hay eventos por estación', file=sys.stderr)
        return
    with open(STATION_REF_PATH, 'r', encoding='utf-8') as f:
        ref = json.load(f)['estaciones']
    por_coord, por_dir = {}, {}
    for r in ref:
        k = _coord_key(r[1], r[2])
        if k:
            por_coord.setdefault(k, []).append(r)
        por_dir.setdefault((_norm(r[3]), _norm(r[4])), []).append(r)

    usados, sin_match = set(), 0
    for s in rows_xls:
        cands = por_coord.get(_coord_key(s['Latitud'], s['Longitud (WGS84)'])) or \
                por_dir.get((_norm(s['C.P.']), _norm(s['Dirección']))) or []
        # Desempates sucesivos: solo se aplica un filtro si deja al menos 1 candidata
        for idx, val in ((3, s['C.P.']), (4, s['Dirección']), (5, s['Margen']), (6, s['Rótulo'])):
            if len(cands) <= 1:
                break
            filtradas = [c for c in cands if _norm(c[idx]) == _norm(val)]
            if filtradas:
                cands = filtradas
        cands = [c for c in cands if c[0] not in usados]
        if len(cands) == 1:
            s['IDEESS'] = cands[0][0]
            usados.add(cands[0][0])
        else:
            sin_match += 1
    print(f'  IDEESS recuperado: {len(rows_xls) - sin_match}/{len(rows_xls)} (sin emparejar: {sin_match})')
    # Aviso para el workflow (abre una incidencia en GitHub): muchas filas sin IDEESS = han
    # abierto/cambiado gasolineras y hay que regenerar la tabla (--solo-referencia).
    if sin_match > AVISO_SIN_EMPAREJAR:
        with open(AVISO_REFERENCIA_PATH, 'w', encoding='utf-8') as f:
            f.write(f'{sin_match} gasolineras del Excel sin IDEESS (de {len(rows_xls)})')
    elif os.path.exists(AVISO_REFERENCIA_PATH):
        os.remove(AVISO_REFERENCIA_PATH)


def fetch_geoportal():
    """Descarga el Excel del Geoportal y lo devuelve con la MISMA forma que la API
    ({'ListaEESSPrecio': [...]} con las mismas claves), para que el resto no cambie."""
    import xlrd  # solo hace falta en este camino (se instala en el workflow)
    req = urllib.request.Request(GEOPORTAL_XLS_URL, headers={'User-Agent': 'Mozilla/5.0 ballenoil-strategy/1.0'})
    # 2026-12-17/18: desde las máquinas de GitHub la descarga empezó a fallar a ratos (desde aquí
    # va bien en 2-3 s). Se reintenta dentro del mismo proceso antes de dar la vuelta por fallida,
    # y cada fallo queda como aviso visible en Actions (::warning::), con su motivo exacto.
    contenido, ultimo_error = None, None
    for intento, pausa in enumerate((0, 20, 45), 1):
        if pausa:
            time.sleep(pausa)
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:   # 3×60 + pausas < 'timeout 300' del workflow
                contenido = resp.read()
            if contenido[:4] != b'\xd0\xcf\x11\xe0':   # firma de un .xls de verdad
                raise RuntimeError(f'no es un Excel: {len(contenido)} bytes, empieza por {contenido[:60]!r}')
            break
        except Exception as e:  # noqa: BLE001
            ultimo_error, contenido = e, None
            print(f'::warning::Geoportal, intento {intento}/3: {type(e).__name__}: {str(e)[:250]}')
    if contenido is None:
        raise RuntimeError(f'descarga fallida tras 3 intentos: {type(ultimo_error).__name__}: {ultimo_error}')
    sh = xlrd.open_workbook(file_contents=contenido).sheet_by_index(0)
    # La cabecera no está en la fila 0 (antes hay "Fecha:", "Descripción:", "Siglas:")
    fila_cab = next(r for r in range(min(15, sh.nrows)) if str(sh.cell_value(r, 0)).strip() == 'Provincia')
    col = {str(sh.cell_value(fila_cab, c)).strip(): c for c in range(sh.ncols)}
    equiv = {  # clave de la API ← columna del Excel
        'Provincia': 'Provincia', 'Municipio': 'Municipio', 'Localidad': 'Localidad',
        'C.P.': 'Código postal', 'Dirección': 'Dirección', 'Margen': 'Margen',
        'Latitud': 'Latitud', 'Longitud (WGS84)': 'Longitud', 'Rótulo': 'Rótulo', 'Horario': 'Horario',
        'Precio Gasolina 95 E5': 'Precio gasolina 95 E5', 'Precio Gasolina 98 E5': 'Precio gasolina 98 E5',
        'Precio Gasoleo A': 'Precio gasóleo A', 'Precio Gasoleo Premium': 'Precio gasóleo Premium',
        'Toma de datos': 'Toma de datos',
    }
    faltan = [v for v in equiv.values() if v not in col]
    if faltan:
        raise RuntimeError(f'El Excel ha cambiado de formato, faltan columnas: {faltan}')
    lista = [{k: str(sh.cell_value(r, col[v])).strip() for k, v in equiv.items()}
             for r in range(fila_cab + 1, sh.nrows)]
    lista = [s for s in lista if s['Latitud']]
    _match_ideess(lista)
    return {'ListaEESSPrecio': lista}


def load_historico():
    if not os.path.exists(HISTORICO_PATH):
        return []
    with open(HISTORICO_PATH, 'r', encoding='utf-8') as f:
        data = json.load(f)
    return data.get('snapshots', [])


def save_historico(snapshots):
    os.makedirs('data', exist_ok=True)
    with open(HISTORICO_PATH, 'w', encoding='utf-8') as f:
        json.dump({'v': 1, 'snapshots': snapshots}, f, ensure_ascii=False, separators=(',', ':'))


def load_station_snapshot():
    if not os.path.exists(STATION_SNAPSHOT_PATH):
        return {}
    with open(STATION_SNAPSHOT_PATH, 'r', encoding='utf-8') as f:
        return json.load(f)


def save_station_snapshot(snap):
    os.makedirs('data', exist_ok=True)
    with open(STATION_SNAPSHOT_PATH, 'w', encoding='utf-8') as f:
        json.dump(snap, f, ensure_ascii=False, separators=(',', ':'))


def load_station_events():
    if not os.path.exists(STATION_EVENTS_PATH):
        return []
    with open(STATION_EVENTS_PATH, 'r', encoding='utf-8') as f:
        return json.load(f).get('events', [])


def save_station_events(events):
    os.makedirs('data', exist_ok=True)
    with open(STATION_EVENTS_PATH, 'w', encoding='utf-8') as f:
        json.dump({'v': 1, 'events': events}, f, ensure_ascii=False, separators=(',', ':'))


def _toma_ts(s, ts):
    """'Toma de datos' del Excel ('10/12/2026 16:44', hora de Madrid) → epoch ms = momento en
    que la estación comunicó el precio, es decir, cuándo cambió DE VERDAD (no cuándo lo vio
    el cron). None si falta o es incoherente (futura o de hace más de 60 días)."""
    txt = (s.get('Toma de datos') or '').strip()
    if not txt:
        return None
    try:
        dt = datetime.strptime(txt, '%d/%m/%Y %H:%M')
        try:
            from zoneinfo import ZoneInfo
            dt = dt.replace(tzinfo=ZoneInfo('Europe/Madrid'))
        except Exception:
            dt = dt.replace(tzinfo=timezone.utc)  # sin base de zonas: desfase de 1-2 h, aceptable
        t = int(dt.timestamp() * 1000)
    except ValueError:
        return None
    return t if ts - STATION_EVENTS_MAX_AGE_DAYS * 86400000 < t <= ts else None


# Reparación de una sola vez: la ejecución del 2026-12-11 11:47 UTC (primera con el Excel,
# tras 10 días sin captura) apuntó sus 12.400 cambios con la hora del cron. Se les pone la
# 'Toma de datos' real. Idempotente: tras repararlos ya ningún evento tiene este pollTs.
_REPARAR_POLLTS = 1796989663541


# Archivo PERMANENTE de cambios de precio (estaciones_eventos.json solo guarda 60 días para
# que la app cargue rápido). Un CSV por mes, solo se AÑADEN filas (nunca se reescribe), en
# texto plano para que git guarde solo la diferencia en cada commit y el repo no se dispare.
# Vive en un repositorio PRIVADO aparte, que el workflow descarga en la carpeta ARCHIVO_REPO
# antes de ejecutar este script. Si esa carpeta no está (token caducado, repo no creado…) no
# se archiva nada en esta vuelta, pero la captura normal sigue funcionando.
ARCHIVO_REPO = os.environ.get('ARCHIVO_REPO', 'archivo')
ARCHIVO_DIR  = os.path.join(ARCHIVO_REPO, 'eventos')
ARCHIVO_CABECERA = 'fecha_hora_madrid,ts_ms,ideess,marca,combustible,precio_anterior,precio_nuevo\n'


def _fecha_madrid(ms):
    dt = datetime.fromtimestamp(ms / 1000, timezone.utc)
    try:
        from zoneinfo import ZoneInfo
        dt = dt.astimezone(ZoneInfo('Europe/Madrid'))
    except Exception:
        pass
    return dt


def archivar_eventos(eventos):
    por_mes = {}
    for e in eventos:
        dt = _fecha_madrid(e['pollTs'])
        marca = str(e.get('brand', '')).replace('"', "'")
        por_mes.setdefault(dt.strftime('%Y-%m'), []).append(
            f"{dt.strftime('%Y-%m-%d %H:%M')},{e['pollTs']},{e['stationId']},\"{marca}\","
            f"{e['fuel']},{e['oldPrice']},{e['newPrice']}\n")
    os.makedirs(ARCHIVO_DIR, exist_ok=True)
    for mes, filas in sorted(por_mes.items()):
        ruta = os.path.join(ARCHIVO_DIR, f'eventos_{mes}.csv')
        nuevo = not os.path.exists(ruta)
        with open(ruta, 'a', encoding='utf-8', newline='') as f:
            if nuevo:
                f.write(ARCHIVO_CABECERA)
            f.writelines(filas)


def detect_station_events(lista, ts):
    """Compara el precio de cada estación (de las marcas seguidas) contra el último
    snapshot conocido y genera un evento por cada cambio real de precio. La primera vez
    que se ve una estación solo se guarda su precio (sin generar un evento falso).
    La fecha del evento es la 'Toma de datos' de la estación cuando viene (Excel)."""
    prev_snapshot = load_station_snapshot()
    new_snapshot  = dict(prev_snapshot)
    toma_por_id = {s['IDEESS']: _toma_ts(s, ts) for s in lista if s.get('IDEESS')}
    events = []
    for s in lista:
        rotulo = s.get('Rótulo', '') or ''
        brand_id = next((bid for bid, cfg in BRANDS.items() if match_brand(cfg, rotulo)), None)
        if not brand_id:
            continue
        ideess = s.get('IDEESS')
        if not ideess:
            continue
        curr = {'ga': parse_price(s.get('Precio Gasoleo A')), 'g95': parse_price(s.get('Precio Gasolina 95 E5'))}
        prev = prev_snapshot.get(ideess)
        if prev:
            for fuel in ('ga', 'g95'):
                op, np = prev.get(fuel), curr.get(fuel)
                if op is not None and np is not None and abs(np - op) > 0.0005:
                    events.append({'pollTs': toma_por_id.get(ideess) or ts, 'stationId': ideess, 'brand': rotulo, 'fuel': fuel, 'oldPrice': op, 'newPrice': np})
        new_snapshot[ideess] = curr
    save_station_snapshot(new_snapshot)

    existing = load_station_events()
    reparados = 0
    for e in existing:
        if e['pollTs'] == _REPARAR_POLLTS:
            t = toma_por_id.get(e['stationId'])
            if t and t <= _REPARAR_POLLTS:  # si la estación ha vuelto a cambiar después, se deja
                e['pollTs'] = t
                reparados += 1
    if reparados:
        print(f'  {reparados} cambios del 2026-12-11 11:47 reubicados en su hora real (Toma de datos)')
    # Archivo permanente: la primera vez vuelca lo que ya hay (tras la reparación); después,
    # solo los eventos nuevos de cada ejecución. Así nada se pierde al caducar los 60 días.
    if not os.path.isdir(ARCHIVO_REPO):
        print(f'AVISO: no está el repositorio privado del archivo ({ARCHIVO_REPO}/) — esta vuelta no se archiva', file=sys.stderr)
    else:
        if not os.path.isdir(ARCHIVO_DIR):
            archivar_eventos(existing)
            print(f'  Archivo permanente creado con {len(existing)} cambios ya existentes')
        archivar_eventos(events)
        if events:
            print(f'  {len(events)} cambios añadidos al archivo permanente')

    cutoff = ts - STATION_EVENTS_MAX_AGE_DAYS * 24 * 3600 * 1000
    existing = [e for e in existing if e['pollTs'] >= cutoff]
    existing.extend(events)
    existing.sort(key=lambda e: e['pollTs'])  # con 'Toma de datos' los eventos nuevos pueden ser anteriores al último guardado
    save_station_events(existing)
    return events


def main():
    # 2026-12-11: el cron usa SOLO el Excel del Geoportal — la API no responde desde GitHub
    # (probado: timeout siempre) y solo hacía perder 45 s por ejecución. La API se sigue
    # usando únicamente para regenerar la tabla de referencia a mano (--solo-referencia).
    print('Descargando precios del Ministerio (Excel Geoportal)…')
    fuente = 'Excel Geoportal'
    try:
        data = fetch_geoportal()
    except Exception as e:
        print(f'ERROR al descargar el Excel del Geoportal: {e}', file=sys.stderr)
        print(f'::warning::Excel del Geoportal no procesado: {type(e).__name__}: {str(e)[:300]}')
        sys.exit(1)

    lista = data.get('ListaEESSPrecio', [])
    if not lista:
        print('ERROR: respuesta vacía', file=sys.stderr)
        sys.exit(1)

    print(f'{len(lista)} gasolineras recibidas (fuente: {fuente})')
    if fuente == 'API':
        save_station_ref(lista)  # mantiene al día la tabla para emparejar el Excel

    # Calcular medias por marca
    brands_out = {}
    for brand_id, cfg in BRANDS.items():
        stations = [s for s in lista if match_brand(cfg, s.get('Rótulo', ''))]
        brands_out[brand_id] = {
            'ga':  avg([parse_price(s.get('Precio Gasoleo A'))     for s in stations]),
            'g95': avg([parse_price(s.get('Precio Gasolina 95 E5')) for s in stations]),
            'n':   len(stations)
        }

    now_utc = datetime.now(timezone.utc)
    today   = now_utc.strftime('%Y-%m-%d')
    ts      = int(now_utc.timestamp() * 1000)

    # La detección de eventos por estación corre SIEMPRE, en cada ejecución (cada 5 min) —
    # independiente del guard de abajo, que solo controla cada cuánto se guarda un nuevo
    # snapshot de MEDIAS por marca (eso sí puede seguir siendo menos frecuente sin perder
    # precisión, ya que la media apenas se mueve de una ejecución a la siguiente).
    station_events = detect_station_events(lista, ts)
    if station_events:
        print(f'  {len(station_events)} cambios de precio por estación detectados')

    snap = {'ts': ts, 'date': today, 'brands': brands_out}

    # Cargar existentes — guardar todos (varios snapshots por día)
    existing = load_historico()

    # Evitar duplicado si el último snapshot fue hace menos de 20 min
    if existing:
        last_ts = existing[-1]['ts']
        if (ts - last_ts) < 20 * 60 * 1000:
            print(f'Snapshot reciente ({(ts - last_ts)//60000} min) — omitido')
            return

    existing.append(snap)
    existing.sort(key=lambda s: s['ts'])

    save_historico(existing)

    ball = brands_out.get('ballenoil', {})
    print(f"✓ {today}  Ballenoil GA={ball.get('ga')}  G95={ball.get('g95')}  n={ball.get('n')}")
    print(f"  Total snapshots: {len(existing)}")


if __name__ == '__main__':
    if '--solo-referencia' in sys.argv:
        # Genera data/estaciones_referencia.json desde la API sin tocar nada más
        # (para crearla la primera vez desde un equipo que sí llega a la API).
        save_station_ref(fetch_ministry()['ListaEESSPrecio'])
        print(f'✓ {STATION_REF_PATH} generado')
    else:
        try:
            main()
        except SystemExit:
            raise
        except Exception as e:  # cualquier otro fallo (formato del Excel, emparejado…): visible en Actions
            print(f'::warning::Fallo procesando el Excel: {type(e).__name__}: {str(e)[:300]}')
            raise
