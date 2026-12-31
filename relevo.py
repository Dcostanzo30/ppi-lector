"""Relevo en tiempo real: cada operación que llega al lector se manda a Supabase (tabla ops + aviso al instante).
Si faltan SUPABASE_URL o SUPABASE_SECRET no hace nada. Nunca frena al lector: si Supabase falla, sigue grabando igual."""
import csv, json, os, queue, threading, time
from datetime import datetime, timedelta
import requests
from pantalla import parsear, num, mejor
try:
    import proyeccion_vivo   # proyección E1 en vivo para la mesa (07/12/2026); si falla, el relevo sigue igual
except Exception:
    proyeccion_vivo = None
try:
    import predictor_vivo    # predictor por activo (31/12/2026); si falla, el relevo sigue igual
except Exception as e:
    predictor_vivo = None
    print("relevo: sin predictor por activo:", str(e)[:100], flush=True)

URL = os.environ.get("SUPABASE_URL", "").strip().rstrip("/")
CLAVE = os.environ.get("SUPABASE_SECRET", "").strip()
ACTIVO = bool(URL and CLAVE)
_cola = queue.Queue()
_puntas, _libro, _vistas = {}, {}, set()
_n = {"enviadas": 0, "errores": 0}
# Solo las acciones del panel líder van a la mesa (aunque el lector escuche más instrumentos)
PANEL = {t.strip() for t in os.environ.get("TICKERS", "").split(",") if t.strip()}
# Especies extra para la mesa (bonos en D y CEDEARs de seguimiento): van con todas sus operaciones y su libro, igual que el panel.
# 16/11: se suman BBARD y los soberanos en MEP de la tabla precio / valor residual (carteras de práctica).
MESA_EXTRA = {t.strip() for t in os.environ.get("MESA_EXTRA", "AE38D,AE38C,AL41D,AL41C,GD38D,GD38C,VIST,VISTD,VISTC,BBARD,AL29D,AL29C,GD29D,GD29C,AL35D,AL35C,GD35D,GD35C,GD41D,GD41C,GD46D,GD46C,AL29,GD29,AL35,GD35,AE38,GD38,AL41,GD41,GD46,TXARD,BMA.D").split(",") if t.strip()}
# Franja del dólar: no se mandan las operaciones de AL30/GD30 (son decenas de miles), solo cada 30 s el valor implícito
# calculado con los medios del libro. Claves (ticker, tipo) para no confundir GGAL local con el ADR (ACCIONES-USA).
DOLAR = {("AL30", "BONOS"), ("AL30D", "BONOS"), ("AL30C", "BONOS"), ("GD30", "BONOS"), ("GD30D", "BONOS"), ("GD30C", "BONOS"),
         ("GGAL", "ACCIONES-USA"), ("GGAL", "ACCIONES")}
_medios = {}   # (ticker, tipo) -> (medio del libro, hora)
# Panel de títulos públicos (19/11): de AL30 y GD30 en sus tres monedas no van las operaciones sino un resumen cada 10 s
# (último precio, variación, máximo y mínimo del día, volumen acumulado) como una fila del mismo ticker con nominales 0,
# y su libro de 5 puntas como el resto.
RESUMEN = {"AL30", "AL30D", "AL30C", "GD30", "GD30D", "GD30C"}
_ult, _ult_cambio = {}, set()
# Resto de lo que escucha el lector (30/12/2026, cuenta de rotación): lo que no va completo a la mesa va resumido, para poder
# comprarlo y venderlo en papel. Cada 20 s, por el aviso en vivo "x", los libros y últimos precios que cambiaron (cada 3 min,
# todos, si la cinta está viva); cada 60 s, una sola fila por especie y día en la tabla ops ("X:TICKER") con el último precio.
# Va en su propio hilo: si falla, no demora ni la grabación ni la mesa. Se apaga con RESTO=no. No incluye cable (C) ni el ADR.
def _padron():
    try:
        with open(os.environ.get("UNIVERSO", "universo.csv"), encoding="utf-8") as fh:
            return {(f["ticker"], f["tipo"]) for f in csv.DictReader(fh) if f["anillo"] in ("nucleo", "2")
                    and f["plazo"] == "A-24HS" and f["moneda"] in ("ARS", "MEP") and f["tipo"] != "ACCIONES-USA"}
    except Exception as e:
        print("relevo: sin padrón para el resto:", str(e)[:80], flush=True)
        return set()


RESTO = _padron() if os.environ.get("RESTO", "si") == "si" else set()
RESTO = {(t, c) for t, c in RESTO if t not in PANEL | MESA_EXTRA | RESUMEN}
# Mesa ampliada (30/12/2026): de las acciones, los bonos, las letras y los CEDEAR de mesa.json van además todas las operaciones,
# cada 5 s, con el ticker "W:TICKER" en la tabla ops (la mesa las lee solo si se abre esa especie). Se guarda solo la rueda en curso.
def _cedears_mesa():
    try:
        with open("mesa.json", encoding="utf-8") as fh:
            return set(json.load(fh)["cedears"])
    except Exception:
        return set()


_CM = _cedears_mesa()
ANCHO = {t for t, c in RESTO if c in ("ACCIONES", "BONOS", "LETRAS") or (c == "CEDEARS" and t in _CM)}
_xl, _xp, _xlc, _xpc, _xf, _xviva = {}, {}, set(), set(), set(), [0.0]
_xcola, _xvistas = queue.Queue(maxsize=200000), set()


def _resto(m, tk):
    _xviva[0] = time.time()
    if m.get("Trade") in (True, "true", "True"):
        p = num(m.get("Price"))
        if p:
            fecha, acum = str(m.get("Date", "")), num(m.get("VolumeTotalAmount"))
            _xp[tk] = {"p": p, "var": num(m.get("VarDay")), "fecha": fecha, "acum": acum}
            _xpc.add(tk); _xf.add(tk)
            _a_papel(tk, fecha, p, num(m.get("VolumeAmount")) or 0.0)
            if tk in ANCHO:
                nom = num(m.get("VolumeAmount")) or 0.0
                clave = f"W|{tk}|{fecha}|{p}|{nom}|{acum}"
                if clave in _xvistas:
                    return
                _xvistas.add(clave)
                try:
                    ts = datetime.fromisoformat(fecha).replace(tzinfo=None)
                except ValueError:
                    ts = datetime.now()
                lb = _xl.get(tk) or {}
                bc, bv = (lb.get("bids") or [[None]])[0][0], (lb.get("offers") or [[None]])[0][0]
                _xcola.put_nowait({"clave": clave, "fecha": ts.strftime("%Y-%m-%d"), "ts": ts.isoformat(timespec="milliseconds"), "tk": "W:" + tk,
                                   "precio": p, "nom": nom, "monto": num(m.get("VolumeCurrency")) or 0.0, "acum": acum,
                                   "lado": "C" if bv and p >= bv else "V" if bc and p <= bc else "M",
                                   "var": num(m.get("VarDay")), "maxd": num(m.get("MaxDay")), "mind": num(m.get("MinDay"))})
    else:
        _xl[tk] = {l: [[num(n.get("Price")), num(n.get("Quantity"))] for n in (m.get(k) or [])[:5] if isinstance(n, dict)]
                   for l, k in (("bids", "Bids"), ("offers", "Offers"))}
        _xlc.add(tk); _lt[tk] = time.time()


_papel = None   # órdenes de práctica (papel_ejecutor.py)


def _a_papel(tk, fecha, p, nom):
    """Avisa cada operación a las órdenes de práctica, con quién vino a buscar el precio (C compra, V venta). Nunca frena al lector."""
    if _papel is None or tk not in _papel.activos:
        return
    try:
        lb = _xl.get(tk) or _libro.get(tk) or {}
        bc, bv = (lb.get("bids") or [[None]])[0][0], (lb.get("offers") or [[None]])[0][0]
        _papel.operacion(tk, fecha, p, nom, "C" if bv and p >= bv else "V" if bc and p <= bc else "M")
    except Exception:
        pass


_lt = {}      # ticker -> hora en que llegó su último libro


def _libro_con_hora(tk):
    lb = _xl.get(tk) or _libro.get(tk)
    return (lb, _lt[tk]) if lb and tk in _lt else None


def _tomar(c):
    """Vacía el conjunto de cambios sin perder los que entran mientras tanto."""
    t = list(c)
    for x in t:
        c.discard(x)
    return t


def _aviso_x(s, payload):
    r = s.post(f"{URL}/realtime/v1/api/broadcast", timeout=10, headers=_cab(),
               data=json.dumps({"messages": [{"topic": "cinta", "event": "x", "payload": payload}]}))
    if r.status_code >= 300:
        raise RuntimeError(f"aviso {r.status_code} {r.text[:120]}")


def _guardar_x(s, filas, modo):
    r = s.post(f"{URL}/rest/v1/ops?on_conflict=clave", data=json.dumps(filas), timeout=10,
               headers=_cab({"Prefer": f"resolution={modo}-duplicates,return=minimal"}))
    if r.status_code >= 300:
        raise RuntimeError(f"tabla {r.status_code} {r.text[:120]}")


def _borrar_ancho_viejo(s):
    """Saca de la tabla las operaciones "W:" de ruedas anteriores (la cinta original queda en GitHub y Hugging Face)."""
    hoy = datetime.now().date()
    for d in range(1, 8):
        r = s.delete(f"{URL}/rest/v1/ops?fecha=eq.{hoy - timedelta(days=d)}&tk=like.W:*", timeout=60, headers=_cab({"Prefer": "return=minimal"}))
        if r.status_code >= 300:
            raise RuntimeError(f"borrado {r.status_code} {r.text[:120]}")


def _enviar_resto():
    s = requests.Session(); t_todo = t_fila = t_lib = 0.0; errores = 0; pend = []
    try:
        _borrar_ancho_viejo(s)
    except Exception as e:
        print("relevo resto: no se pudo borrar lo viejo:", str(e)[:120], flush=True)
    while True:
        time.sleep(5)
        ahora = time.time()
        try:
            while pend or not _xcola.empty():             # operaciones de la mesa ampliada, cada 5 s
                while not _xcola.empty() and len(pend) < 400:
                    pend.append(_xcola.get())
                _guardar_x(s, pend, "ignore"); _aviso_x(s, {"ops": pend}); pend = []
            if ahora - t_lib < 20 or ahora - _xviva[0] > 120:   # sin mensajes nuevos no se reenvían libros: la mesa ve que quedaron viejos
                continue
            t_lib = ahora
            todo = ahora - t_todo >= 180
            lib, pre = _tomar(_xlc), _tomar(_xpc)
            if todo:
                lib, pre, t_todo = list(_xl), list(_xp), ahora
            for i in range(0, max(len(lib), len(pre)), 80):
                _aviso_x(s, {"libro": {t: _xl[t] for t in lib[i:i + 80]}, "p": {t: [_xp[t][k] for k in ("p", "var", "acum")] for t in pre[i:i + 80]}})
            if ahora - t_fila >= 60 and _xf:
                t_fila = ahora; tks = _tomar(_xf); filas = []
                for t in tks:
                    u = _xp[t]
                    try:
                        ts = datetime.fromisoformat(u["fecha"]).replace(tzinfo=None)
                    except ValueError:
                        ts = datetime.now()
                    filas.append({"clave": f"X|{t}|{ts:%Y-%m-%d}", "fecha": f"{ts:%Y-%m-%d}", "ts": ts.isoformat(timespec="milliseconds"),
                                  "tk": "X:" + t, "precio": u["p"], "nom": 0, "monto": 0, "acum": u["acum"], "lado": "M", "var": u["var"]})
                try:
                    _guardar_x(s, filas, "merge")
                except Exception:
                    _xf.update(tks); raise
        except Exception as e:
            errores += 1; t_todo = 0.0
            if errores in (1, 10, 100) or errores % 1000 == 0:
                print(f"{datetime.now():%H:%M:%S} relevo resto: error {errores}: {str(e)[:150]}", flush=True)
            time.sleep(5)


# Preapertura: hasta la primera operación de cada especie de la mesa, cada 20 s se guarda su libro (si cambió) como una
# fila del ticker sintético "PRE:TICKER" en la tabla ops. Campos: precio = apertura teórica si el libro está cruzado
# (si no, el medio); nom = cantidad que se ejecutaría a ese precio; acum / var = profundidad de 5 niveles compra / venta;
# mind / maxd = mejor compra / mejor venta; lado = "X" libro cruzado, "P" sin cruzar.
_pre, _pre_cambio, _abrio = {}, set(), set()


def apertura_teorica(bids, offers):
    """Precio que maximiza lo ejecutable con los 5 niveles visibles de cada lado (empate: menor desbalance, luego más cerca del medio)."""
    if not bids or not offers or bids[0][0] < offers[0][0]:
        return None, 0.0
    precios = sorted({p for p, _ in bids + offers if p})
    medio = (bids[0][0] + offers[0][0]) / 2
    mejor_ = None
    for p in precios:
        dem = sum(q for b, q in bids if b >= p); ofe = sum(q for a, q in offers if a <= p)
        clave = (min(dem, ofe), -abs(dem - ofe), -abs(p - medio))
        if mejor_ is None or clave > mejor_[0]: mejor_ = (clave, p)
    return mejor_[1], mejor_[0][0]


def _cab(extra=None):
    h = {"apikey": CLAVE, "Content-Type": "application/json"}
    if CLAVE.startswith("eyJ"):
        h["Authorization"] = "Bearer " + CLAVE
    h.update(extra or {})
    return h


def recibir(crudo):
    """Se llama con cada mensaje crudo de PPI. Rápido: solo clasifica y encola."""
    if not ACTIVO:
        return
    try:
        m = parsear(str(crudo))
        if not isinstance(m, dict):
            return
        tk = str(m.get("Ticker", "?"))
        tipo = str(m.get("Type", "ACCIONES")).upper()
        if predictor_vivo:
            try:
                predictor_vivo.mensaje(m, tk, tipo)
            except Exception:
                pass
        if (tk, tipo) in DOLAR and m.get("Trade") not in (True, "true", "True"):
            bc, bv = mejor(m.get("Bids")), mejor(m.get("Offers"))
            if bc and bv and bc < bv:
                _medios[(tk, tipo)] = ((bc + bv) / 2, time.time())
        if tipo == "BONOS" and tk in RESUMEN:
            if m.get("Trade") in (True, "true", "True"):
                p = num(m.get("Price"))
                if p:
                    _ult[tk] = {"p": p, "var": num(m.get("VarDay")), "maxd": num(m.get("MaxDay")), "mind": num(m.get("MinDay")),
                                "acum": num(m.get("VolumeTotalAmount")), "fecha": str(m.get("Date", ""))}
                    _ult_cambio.add(tk)
                    _a_papel(tk, str(m.get("Date", "")), p, num(m.get("VolumeAmount")) or 0.0)
            else:
                _libro[tk] = {"bids": [[num(n.get("Price")), num(n.get("Quantity"))] for n in (m.get("Bids") or [])[:5] if isinstance(n, dict)],
                              "offers": [[num(n.get("Price")), num(n.get("Quantity"))] for n in (m.get("Offers") or [])[:5] if isinstance(n, dict)]}
                _lt[tk] = time.time()
            return
        if (tk, tipo) in RESTO:
            _resto(m, tk)
            return
        if tipo == "ACCIONES":
            if PANEL and tk not in PANEL and tk not in MESA_EXTRA:
                return
        elif tipo in ("BONOS", "CEDEARS"):
            if tk not in MESA_EXTRA:
                return
        else:
            return
        if m.get("Trade") not in (True, "true", "True"):
            if proyeccion_vivo and tipo == "ACCIONES":
                proyeccion_vivo.libro(tk, m)
            bc, bv = mejor(m.get("Bids")), mejor(m.get("Offers"))
            _puntas[tk] = (bc, bv)
            _libro[tk] = {"bids": [[num(n.get("Price")), num(n.get("Quantity"))] for n in (m.get("Bids") or [])[:5] if isinstance(n, dict)],
                          "offers": [[num(n.get("Price")), num(n.get("Quantity"))] for n in (m.get("Offers") or [])[:5] if isinstance(n, dict)]}
            _lt[tk] = time.time()
            if tk not in _abrio:
                _pre[tk] = _libro[tk]; _pre_cambio.add(tk)
            return
        fecha = str(m.get("Date", ""))
        p, nom = num(m.get("Price")), num(m.get("VolumeAmount")) or 0.0
        acum = num(m.get("VolumeTotalAmount"))
        clave = f"{tk}|{fecha}|{p}|{nom}|{acum}"
        if clave in _vistas:
            return
        _vistas.add(clave)
        if proyeccion_vivo and tipo == "ACCIONES":
            proyeccion_vivo.operacion(tk, fecha, num(m.get("VolumeCurrency")) or 0.0, nom)
        if p:
            _abrio.add(tk)
            _a_papel(tk, fecha, p, nom)
        try:
            ts = datetime.fromisoformat(fecha).replace(tzinfo=None)
        except ValueError:
            ts = datetime.now()
        bc, bv = _puntas.get(tk, (None, None))
        lado = "C" if bv and p and p >= bv else "V" if bc and p and p <= bc else "M"
        _cola.put({"clave": clave, "fecha": ts.strftime("%Y-%m-%d"), "ts": ts.isoformat(timespec="milliseconds"), "tk": tk,
                   "precio": p, "nom": nom, "monto": num(m.get("VolumeCurrency")) or 0.0, "acum": acum, "lado": lado,
                   "var": num(m.get("VarDay")), "maxd": num(m.get("MaxDay")), "mind": num(m.get("MinDay"))})
    except Exception:
        pass


def _dolar():
    """Cada 30 s: MEP y CCL implícitos (AL30 y GD30, con medios del libro de hace menos de 2 minutos) y el ADR de GGAL en US$.
    Se guardan como operaciones de tickers sintéticos ($MEP, $CCL, $MEPGD, $CCLGD, $ADR) con monto 0."""
    ahora, ts = time.time(), datetime.now()
    def md(k):
        v = _medios.get(k)
        return v[0] if v and ahora - v[1] < 120 else None
    out = {}
    for nom, a, b in (("$MEP", "AL30", "AL30D"), ("$CCL", "AL30", "AL30C"), ("$MEPGD", "GD30", "GD30D"), ("$CCLGD", "GD30", "GD30C")):
        pa, pb = md((a, "BONOS")), md((b, "BONOS"))
        if pa and pb: out[nom] = round(pa / pb, 2)
    adr = md(("GGAL", "ACCIONES-USA"))
    if adr: out["$ADR"] = round(adr, 3)
    for tk, v in out.items():
        _cola.put({"clave": f"{tk}|{ts:%Y-%m-%dT%H:%M:%S}", "fecha": ts.strftime("%Y-%m-%d"), "ts": ts.isoformat(timespec="milliseconds"),
                   "tk": tk, "precio": v, "nom": 0.0, "monto": 0.0, "acum": None, "lado": "M", "var": None, "maxd": None, "mind": None})


def _resumen():
    """Cada 10 s: una fila por especie de RESUMEN que operó desde la vuelta anterior."""
    ahora = datetime.now()
    for tk in list(_ult_cambio):
        _ult_cambio.discard(tk)
        u = _ult[tk]
        try:
            ts = datetime.fromisoformat(u["fecha"]).replace(tzinfo=None)
        except ValueError:
            ts = ahora
        _cola.put({"clave": f"{tk}|R|{ts.isoformat(timespec='seconds')}|{u['p']}", "fecha": ts.strftime("%Y-%m-%d"),
                   "ts": ts.isoformat(timespec="milliseconds"), "tk": tk, "precio": u["p"], "nom": 0.0, "monto": 0.0,
                   "acum": u["acum"], "lado": "M", "var": u["var"], "maxd": u["maxd"], "mind": u["mind"]})


def _preapertura():
    """Libros de preapertura que cambiaron, de especies que todavía no operaron (hasta las 11:30 como máximo)."""
    ahora = datetime.now()
    if ahora.hour * 60 + ahora.minute > 11 * 60 + 30: return
    for tk in list(_pre_cambio - _abrio):
        _pre_cambio.discard(tk)
        lb = _pre.get(tk) or {}
        bids = [x for x in lb.get("bids", []) if x[0] and x[1]]; offers = [x for x in lb.get("offers", []) if x[0] and x[1]]
        if not bids and not offers: continue
        teo, ejec = apertura_teorica(bids, offers)
        b1 = bids[0][0] if bids else None; a1 = offers[0][0] if offers else None
        precio = teo if teo else ((b1 + a1) / 2 if b1 and a1 else (b1 or a1))
        _cola.put({"clave": f"PRE:{tk}|{ahora:%Y-%m-%dT%H:%M:%S}", "fecha": ahora.strftime("%Y-%m-%d"), "ts": ahora.isoformat(timespec="milliseconds"),
                   "tk": f"PRE:{tk}", "precio": precio, "nom": float(ejec), "monto": 0.0, "acum": float(sum(q for _, q in bids)),
                   "lado": "X" if teo else "P", "var": float(sum(q for _, q in offers)), "maxd": a1, "mind": b1})


def _enviar():
    s = requests.Session()
    ultimo_dolar = ultimo_pre = ultimo_res = ultimo_e1 = 0.0
    while True:
        time.sleep(1.5)
        if proyeccion_vivo:
            try:
                for f in proyeccion_vivo.avisos():   # operaciones grandes: al instante
                    _cola.put(f)
                if time.time() - ultimo_e1 >= proyeccion_vivo.PERIODO:
                    ultimo_e1 = time.time()
                    for f in proyeccion_vivo.filas():
                        _cola.put(f)
            except Exception:
                pass
        if time.time() - ultimo_dolar >= 30:
            ultimo_dolar = time.time()
            try:
                _dolar()
            except Exception:
                pass
        if time.time() - ultimo_res >= 10:
            ultimo_res = time.time()
            try:
                _resumen()
            except Exception:
                pass
        if time.time() - ultimo_pre >= 20:
            ultimo_pre = time.time()
            try:
                _preapertura()
            except Exception:
                pass
        lote = []
        while not _cola.empty() and len(lote) < 400:
            lote.append(_cola.get())
        libro = dict(_libro)
        if not lote and not libro:
            continue
        try:
            if lote:
                r = s.post(f"{URL}/rest/v1/ops?on_conflict=clave", data=json.dumps(lote), timeout=10,
                           headers=_cab({"Prefer": "resolution=ignore-duplicates,return=minimal"}))
                if r.status_code >= 300:
                    raise RuntimeError(f"tabla {r.status_code} {r.text[:120]}")
            r = s.post(f"{URL}/realtime/v1/api/broadcast", timeout=10, headers=_cab(),
                       data=json.dumps({"messages": [{"topic": "cinta", "event": "ops", "payload": {"ops": lote, "libro": libro}}]}))
            if r.status_code >= 300:
                raise RuntimeError(f"aviso {r.status_code} {r.text[:120]}")
            _n["enviadas"] += len(lote)
            if _n["enviadas"] and (_n["enviadas"] < 500 or _n["enviadas"] % 5000 < len(lote)):
                print(f"{datetime.now():%H:%M:%S} relevo: {_n['enviadas']} operaciones enviadas a Supabase", flush=True)
        except Exception as e:
            _n["errores"] += 1
            for x in lote:            # no se pierden: vuelven a la cola
                _cola.put(x)
            if _n["errores"] in (1, 10, 100) or _n["errores"] % 1000 == 0:
                print(f"{datetime.now():%H:%M:%S} relevo: error {_n['errores']}: {str(e)[:150]}", flush=True)
            time.sleep(5)


if ACTIVO:
    if proyeccion_vivo:
        try:
            proyeccion_vivo.cargar_plantilla(); proyeccion_vivo.retomar(URL, _cab())
        except Exception as e:
            print(f"relevo: proyección E1 apagada ({str(e)[:80]})", flush=True)
    threading.Thread(target=_enviar, daemon=True).start()
    if RESTO:
        threading.Thread(target=_enviar_resto, daemon=True).start()
    if predictor_vivo:      # un modelo por activo, todos a la vez, en su propio hilo
        threading.Thread(target=predictor_vivo.correr, args=(URL, _cab), daemon=True).start()
    try:      # órdenes de práctica con precio (papel_ejecutor.py): solo lee los libros; no manda nada al mercado
        import papel_ejecutor
        _papel = papel_ejecutor.Ejecutor(URL, _cab, requests.Session(), _libro_con_hora)
        threading.Thread(target=papel_ejecutor.correr, args=(_papel,), daemon=True).start()
    except Exception as e:
        print("órdenes de práctica: no se pudo cargar:", str(e)[:100], flush=True)
    print("relevo: activo (Supabase)", flush=True)
else:
    print("relevo: apagado (faltan SUPABASE_URL o SUPABASE_SECRET)", flush=True)
# FIN relevo.py
