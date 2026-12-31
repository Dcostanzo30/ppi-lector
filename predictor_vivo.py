"""Predictor por activo, en vivo (31/12/2026, pedido de Domingo). Un modelo por activo, todos a la vez, dentro del lector.

- A la mañana baja los modelos que se entrenaron la noche anterior (ppi--datos, estudios/proyeccion/modelos/modelos.json.gz).
- Preapertura (10:00 a 10:30): proyecta la apertura de cada activo desde su precio teórico o, si no lo hay, desde el cierre anterior.
- Rueda: cada 30 segundos recalcula todos los activos a 5, 15, 30, 60, 90, 120, 180 y 240 minutos y al cierre, con bandas de 99% y 80%.
  Además mira cada 10 segundos: si un precio se escapó de su banda de 80% a 5 minutos, ese activo se recalcula en el momento.
- Publica por el aviso en vivo (tema "cinta", evento "p") y cada 5 minutos guarda una fila por activo en la tabla ops con el ticker
  "W:P:TICKER" (la mesa no la carga y se borra sola al día siguiente). Con esas filas retoma si el lector se reinicia.
Corre en su propio hilo: ante cualquier error no proyecta y sigue; nunca frena al lector. Se apaga con PREDICTOR=no."""
import gzip, json, math, os, time
from datetime import datetime
import numpy as np
import requests
import predictor_nucleo as N

RUTA = "estudios/proyeccion/modelos/modelos.json.gz"
PRE, CADA, MIRA, GUARDA = 36000, 30, 10, 300          # preapertura desde las 10:00; segundos entre recálculos, miradas y guardados
TIPOS = {"ACCIONES", "BONOS", "LETRAS", "CEDEARS"}
_M, _es, _desde = {}, N.Estado(60), [0.0]             # modelos, estado de la cinta, y desde qué hora publica (tras un reinicio)
_ultima, _banda, _env = {}, {}, {}


def _seg(d=None):
    d = d or datetime.now(); return d.hour * 3600 + d.minute * 60 + d.second + d.microsecond / 1e6


def cargar(datos=None):
    """Baja (o recibe) los modelos y deja todo listo como matrices."""
    if datos is None:
        r = requests.get(f"https://api.github.com/repos/Dcostanzo30/ppi--datos/contents/{RUTA}", timeout=90,
                         headers={"Authorization": f"Bearer {os.environ.get('DATOS_TOKEN', '')}", "Accept": "application/vnd.github.raw"})
        r.raise_for_status(); datos = json.loads(gzip.decompress(r.content))
    _M.clear(); _M.update(datos)
    for g in _M["grupos"].values():
        for k in ("mx", "sx", "mc", "sc"): g[k] = np.array(g[k])
    for a in _M["activos"].values():
        a["perfil"] = np.interp(np.arange(N.MIN + 1), np.arange(0, N.MIN + 1, 10), a["perfil"]); a["cierre"] = float("nan") if a["cierre"] is None else a["cierre"]
        for m in a["m"].values(): m["p"], m["q"] = np.array(m["p"]), np.array(m["q"])
    print(f"predictor: {len(_M['activos'])} modelos, entrenados con ruedas hasta {_M['hasta']}", flush=True)


def mensaje(m, tk, tipo, seg=None):
    """Se llama con cada mensaje de la cinta. Rápido: solo guarda el último libro y cuenta operaciones."""
    a = _M.get("activos")
    if not a or tk not in a or tipo not in TIPOS or m.get("Settlement", "A-24HS") != "A-24HS": return
    _es.mensaje(tk, m, _seg() if seg is None else seg)


def _precio(ref, x): return math.exp((ref + x) / 1e4)


def apertura(tk):
    """Proyección antes de abrir: apertura, una hora después y cierre."""
    a = _M["activos"][tk]; teo = _es.teorica(tk); base = "teorica" if teo else "cierre"
    ref = math.log(teo) * 1e4 if teo else a["cierre"]
    if ref != ref: return None
    q = a["ap"].get(base); return (ref, -1, {h: [ref + x * a["vd"] for x in v] for h, v in q.items()}) if q else None


def proyectar(tk, seg):
    """Bandas del activo en este momento: {plazo: [piso 99, piso 80, centro, techo 80, techo 99]} en la escala del núcleo."""
    a = _M["activos"][tk]; f = _es.foto(tk, seg); t = min(int((seg - N.INI) // 60), a["fin"] - 5)
    if f is None or t < 1: return None
    g = _es.g.get(tk)
    g = np.full((len(N.CAMPOS), N.MIN + 1), np.nan) if g is None else g[:, :].copy()
    g[:, t] = f
    r = N.rasgos(g, t, a["vd"], a["cierre"], a["perfil"])
    if r is None: return None
    fase, r = r; out = {}
    for h in N.PLAZOS:
        hh = a["fin"] - t if h == 999 else h
        if t + hh > a["fin"]: continue
        G, m = _M["grupos"].get(f"{a['g']}|{fase}|{h}"), a["m"].get(f"{fase}|{h}")
        if G is None or m is None: continue
        x, c = N.vectores(fase, r, hh, t, a["perfil"]); p = m["p"]; n = len(x)
        s = math.exp(min(max(p[0] + float((((np.array(x) - G["mx"]) / G["sx"]).clip(-5, 5)) @ p[2:2 + n]), -3), 9))
        ce = float((((np.array(c) - G["mc"]) / G["sc"]).clip(-4, 4)) @ p[2 + n:]); q = m["q"]; k = m["k"]
        out[h] = [f[0] + N.operado(s * (ce + z), f[3], i) for i, z in enumerate((q[0] * k, q[1], q[2], q[3], q[4] * k))]
    return (f[0], fase, out, f[3]) if out else None


def _red(x): return float(f"{x:.6g}")


def _empacar(r):      # precio medio, fase, bandas y, con la rueda abierta, la distancia entre puntas en %
    return [_red(math.exp(r[0] / 1e4)), r[1], {str(h): [_red(math.exp(x / 1e4)) for x in v] for h, v in r[2].items()}] + ([round(r[3] / 100, 3)] if len(r) > 3 else [])


def ciclo(seg, todos):
    """Un paso: devuelve {activo: proyección} de los que hay que publicar ahora."""
    _es.avanzar(seg); out = {}
    for tk, a in _M["activos"].items():
        try:
            if seg < N.INI:
                r = apertura(tk) if todos else None
            elif seg >= N.INI + a["fin"] * 60: continue
            else:
                if not todos:
                    f, b = _es.foto(tk, seg), _banda.get(tk)
                    if f is None or b is None or b[0] <= f[0] <= b[1]: continue      # sigue dentro de su banda: no hace falta
                r = proyectar(tk, seg)
            if r:
                out[tk] = r; _ultima[tk] = r
                if 5 in r[2]: _banda[tk] = (r[2][5][1], r[2][5][3])
        except Exception as e:
            _err(tk, e)
    return out


_ne = [0]


def _err(tk, e):
    _ne[0] += 1
    if _ne[0] in (1, 10, 100, 1000): print(f"predictor: error {_ne[0]} en {tk}: {str(e)[:100]}", flush=True)


def _fila(tk, r, d):
    n = _es.nops.get(tk, 0); b = r[2].get(60) or r[2].get("60") or r[2].get(999) or list(r[2].values())[-1]; p = [_red(math.exp(x / 1e4)) for x in b]
    return {"clave": f"W:P:{tk}|{d:%Y-%m-%dT%H:%M}", "fecha": f"{d:%Y-%m-%d}", "ts": d.isoformat(timespec="milliseconds"), "tk": f"W:P:{tk}", "precio": math.exp(r[0] / 1e4),
            "nom": float(n), "monto": 0.0, "acum": p[3], "lado": "M", "var": p[1], "maxd": p[4], "mind": p[0]}


def retomar(url, cab):
    """Lector reiniciado o turno tarde: recupera precios y conteos del día desde lo ya guardado."""
    if _seg() < N.INI + 60: return
    d, F = datetime.now(), []
    while True:
        r = requests.get(f"{url}/rest/v1/ops", timeout=20, headers=dict(cab, Range=f"{len(F)}-{len(F) + 999}"),
                         params={"select": "tk,precio,nom,ts", "fecha": f"eq.{d:%Y-%m-%d}", "tk": "like.W:P:*", "order": "ts.asc,tk.asc"})
        r.raise_for_status(); x = r.json(); F += x
        if len(x) < 1000: break
    k = reponer(F)
    if k >= 0 and _seg() - (N.INI + k * 60) < 600:         # otro lector sigue publicando (posta de las 13:30): espera a tener los libros antes de publicar
        _desde[0] = _seg() + 120
    print(f"predictor: retomo {len(F)} proyecciones guardadas de hoy", flush=True)


def reponer(F):
    ult = -1
    for f in F:
        tk = f["tk"][4:]; h = f["ts"][11:19].split(":"); k = (int(h[0]) * 3600 + int(h[1]) * 60 + int(h[2]) - N.INI) // 60
        if tk not in _M["activos"] or not (0 <= k <= N.MIN) or not f["precio"]: continue
        a = _es.g.get(tk)
        if a is None: a = _es.g[tk] = np.full((len(N.CAMPOS), N.MIN + 1), np.nan)
        if np.isnan(a[0, k]): a[0, k], a[4, k] = math.log(f["precio"]) * 1e4, f["nom"] or 0
        _es.nops[tk] = max(_es.nops.get(tk, 0), f["nom"] or 0)
        ult = max(ult, k)
    return ult


def correr(url, cab):
    """Hilo del predictor. cab: función que arma los encabezados de Supabase."""
    if os.environ.get("PREDICTOR", "si") != "si": print("predictor: apagado", flush=True); return
    for i in range(4):
        try: cargar(); break
        except Exception as e: print(f"predictor: no pude bajar los modelos ({str(e)[:100]})", flush=True); time.sleep(60 * (i + 1))
    if not _M: return
    if _seg() > N.INI: _es.k = int((_seg() - N.INI) // 60) + 1      # arranca con la rueda empezada: lo anterior sale de lo guardado
    try: retomar(url, cab())
    except Exception as e: print(f"predictor: no pude retomar ({str(e)[:100]})", flush=True)
    s = requests.Session(); u = g = ka = 0.0; n = err = 0
    while True:
        time.sleep(max(.2, MIRA - time.time() % MIRA)); d = datetime.now(); seg = _seg(d)
        if seg < max(PRE, _desde[0]):
            if seg > PRE: _es.avanzar(seg)
            continue
        if seg > N.FIN + 60: print(f"predictor: fin de la rueda, {n} envíos, {err} fallas", flush=True); return
        try:
            todos = time.time() - u >= CADA - 1; out = ciclo(seg, todos)
            if todos: u = time.time()
            guardar = todos and seg >= N.INI and time.time() - g >= GUARDA - 5; completo = out
            # para no cargar la conexión: en cada recálculo se avisan los que cambiaron de precio, y todos cada 2 minutos
            out = {k: x for k, x in out.items() if _env.get(k, (None, 0))[0] != x[0] or time.time() - _env[k][1] >= 115}
            for k, x in out.items(): _env[k] = (x[0], time.time())
            if out:
                aviso = {"t": f"{d:%H:%M:%S}", "a": {k: _empacar(v) for k, v in out.items()}}
                if _M.get("alcance") and time.time() - ka >= 115: ka = time.time(); aviso["k"] = _M["alcance"]      # tabla de chances de llegar a un precio
                r = s.post(f"{url}/realtime/v1/api/broadcast", timeout=8, headers=cab(), data=json.dumps({"messages": [{"topic": "cinta", "event": "p", "payload": aviso}]}))
                n += 1; err += r.status_code >= 300
            if guardar and completo:
                g = time.time(); r = s.post(f"{url}/rest/v1/ops?on_conflict=clave", timeout=10, headers=dict(cab(), Prefer="resolution=ignore-duplicates,return=minimal"),
                                            data=json.dumps([_fila(k, v, d) for k, v in completo.items()])); err += r.status_code >= 300
        except Exception as e:
            err += 1
            if err in (1, 10, 100): print(f"predictor: falla {err}: {str(e)[:120]}", flush=True)
# FIN predictor_vivo.py
