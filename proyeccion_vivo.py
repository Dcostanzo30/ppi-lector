"""Proyección E1 en vivo para la mesa (pedido de Domingo, 07/12/2026).

Durante la rueda cuenta, por especie del panel líder, dos cosas con la misma definición que el bibliorato:
  - movimientos del precio medio del libro: cambios del medio entre hojas válidas consecutivas (punto 8.3): hora del evento
    entre 10:30 y 18:00 (antes 17:00), 5 niveles por lado, libro no cruzado; una hoja inválida se saltea sin reiniciar el medio previo;
  - operaciones: registros de operación con el mismo timestamp de evento cuentan una vez (como bloques.py y la cadencia);
  - monto negociado en pesos y cantidad negociada en acciones (suma de las operaciones de la rueda).
Además marca las operaciones grandes: una operación (registros con el mismo timestamp de evento) cuyo importe supera el
percentil 99 de las operaciones de la especie en las 20 ruedas previas (grandes_proxima.csv), y publica las franjas de 15'
del día en las que las operaciones grandes suelen ser más frecuentes que el promedio. Cada minuto aplica la plantilla E1 armada la noche anterior en
ppi--datos (estudios/microestructura/predictores/proyeccion_e1/plantilla_proxima.csv: los cocientes resto/visto de las 8
ruedas previas en cada minuto, una plantilla por medida) y publica, por especie, una fila en la tabla ops de Supabase:
"E1:TICKER" movimientos del medio, "E1O:TICKER" operaciones, "E1M:TICKER" monto en pesos, "E1C:TICKER" cantidad, con
  nom = vistos · precio = resto proyectado (mediana) · mind / maxd = banda mínimo–máximo · acum = total proyectado,
cada 5 minutos. "BLQ:TICKER" en el momento de cada operación grande (nom = grandes en el día, precio = umbral, acum = importe
de la operación) y, una vez al arrancar, "ZONA:HH:MM" por franja (precio = frecuencia de grandes / promedio del día).
Si el lector se reinicia, retoma la cuenta desde la última fila publicada hoy. Nunca frena al lector: ante cualquier error,
no proyecta y sigue.
"""
import csv, gzip, io, os, time
from datetime import datetime
import requests

PANEL_E1 = ["ALUA", "BBAR", "BMA", "BYMA", "CEPU", "CRES", "ECOG", "EDN", "GGAL", "LOMA", "METR", "PAMP", "SUPV", "TGNO4",
            "TGSU2", "TRAN", "TXAR", "VALO", "YPFD"]
DIR = "estudios/microestructura/predictores/proyeccion_e1"
PERIODO = 300   # segundos entre publicaciones de la proyección
FIN_SEG = 64800   # 18:00: desde el 2/11/2026 BYMA opera hasta las 18:00 (pedido de Domingo 18/12/2026; antes 61200 = 17:00)
_plant, _medio, _info = {}, {}, {"base": "s/d", "estado": "sin plantilla"}
_cuenta = {"medio": {}, "ops": {}, "monto": {}, "cantidad": {}}
_ts_ops = {}   # ticker -> {timestamp de evento: importe acumulado de esa operación}
PREFIJO = {"medio": "E1:", "ops": "E1O:", "monto": "E1M:", "cantidad": "E1C:"}
_umbral, _zonas, _grandes, _cola_blq = {}, [], {}, []


def _seg(fecha):
    try:
        d = datetime.fromisoformat(str(fecha).replace("Z", "+00:00"))
        return d.hour * 3600 + d.minute * 60 + d.second + d.microsecond / 1e6
    except ValueError:
        return None


def _bajar(nombre, tok):
    r = requests.get(f"https://api.github.com/repos/Dcostanzo30/ppi--datos/contents/{DIR}/{nombre}", timeout=60,
                     headers={"Authorization": f"Bearer {tok}", "Accept": "application/vnd.github.raw"})
    r.raise_for_status()
    return gzip.decompress(r.content).decode() if nombre.endswith(".gz") else r.text


def cargar_plantilla():
    tok = os.environ.get("DATOS_TOKEN", "")
    if not tok:
        _info["estado"] = "sin DATOS_TOKEN"; return
    try:
        for f in csv.DictReader(io.StringIO(_bajar("grandes_proxima.csv", tok))):
            if f["valor"] in ("s/d", ""): continue
            if f["tipo"] == "umbral": _umbral[f["clave"]] = float(f["valor"])
            elif f["tipo"] == "franja": _zonas.append((f["clave"], float(f["valor"]), int(f["n_grandes"])))
    except Exception as e:
        print(f"proyección E1: sin operaciones grandes ({str(e)[:80]})", flush=True)
    try:
        for f in csv.DictReader(io.StringIO(_bajar("plantilla_proxima.csv.gz", tok))):
            if f["min"] in ("s/d", "") or f["med"] in ("s/d", ""): continue
            _plant[(f.get("medida", "medio"), f["especie"], f["minuto"])] = (float(f["min"]), float(f["med"]), float(f["max"]))
            _info["base"] = f"{f['base_desde']} a {f['base_hasta']}"
        _info["estado"] = "activa" if _plant else "plantilla vacía"
    except Exception as e:
        _info["estado"] = f"no se pudo bajar la plantilla: {str(e)[:80]}"
    print(f"proyección E1: {_info['estado']} (base {_info['base']}, {len(_plant)} minutos-especie)", flush=True)


def retomar(url, cab):
    """Cuenta de hoy desde la última fila E1 publicada (lector reiniciado o turno tarde)."""
    if not _plant or not url: return
    try:
        hoy = datetime.now().strftime("%Y-%m-%d")
        r = requests.get(f"{url}/rest/v1/ops", timeout=15, headers=cab,
                         params={"select": "tk,nom,ts", "fecha": f"eq.{hoy}", "tk": "like.E1*", "order": "ts.desc", "limit": "4000"})
        r.raise_for_status()
        por_pref = {v: k for k, v in PREFIJO.items()}
        for f in r.json():
            pre, tk = f["tk"].split(":", 1); medida = por_pref.get(pre + ":")
            if medida and tk not in _cuenta[medida] and f.get("nom") is not None: _cuenta[medida][tk] = float(f["nom"])
        r = requests.get(f"{url}/rest/v1/ops", timeout=15, headers=cab,
                         params={"select": "tk,nom,ts", "fecha": f"eq.{hoy}", "tk": "like.BLQ:*", "order": "ts.desc", "limit": "500"})
        if r.ok:
            for f in r.json():
                tk = f["tk"][4:]
                if tk not in _grandes and f.get("nom") is not None: _grandes[tk] = int(f["nom"])
        if any(_cuenta.values()): print(f"proyección E1: retomo la cuenta ({', '.join(f'{k} {len(v)}' for k, v in _cuenta.items())})", flush=True)
    except Exception as e:
        print(f"proyección E1: no pude retomar la cuenta ({str(e)[:80]})", flush=True)


def libro(tk, m):
    """Se llama con cada hoja (mensaje de libro, no operación) de una acción. Rápido: solo compara el medio."""
    if not _plant or tk not in PANEL_E1: return
    try:
        s = _seg(m.get("Date"))
        if s is None or not (37800 <= s <= FIN_SEG): return
        b = sorted(m.get("Bids") or [], key=lambda q: q.get("Position", 0)); a = sorted(m.get("Offers") or [], key=lambda q: q.get("Position", 0))
        if len(b) != 5 or len(a) != 5: return
        pb, pa = float(b[0]["Price"]), float(a[0]["Price"])
        if pb >= pa: return
        medio = (pb + pa) / 2
        c = _cuenta["medio"]
        if tk in _medio and medio != _medio[tk]: c[tk] = c.get(tk, 0) + 1
        elif tk not in _medio: c.setdefault(tk, 0)
        _medio[tk] = medio
    except Exception:
        pass


def operacion(tk, fecha, importe=0.0, cantidad=0.0):
    """Se llama con cada operación nueva (ya sin repetidas) de una acción. Cuenta una operación por timestamp de evento,
    suma monto y cantidad, y avisa si la operación (todos los registros de ese timestamp) pasa el umbral de grande."""
    if not _plant or tk not in PANEL_E1: return
    try:
        s = _seg(fecha)
        if s is None or not (37800 <= s <= FIN_SEG): return
        vistos = _ts_ops.setdefault(tk, {})
        if fecha not in vistos:
            vistos[fecha] = 0.0; _cuenta["ops"][tk] = _cuenta["ops"].get(tk, 0) + 1
        c = _cuenta
        c["monto"][tk] = c["monto"].get(tk, 0.0) + (importe or 0.0); c["cantidad"][tk] = c["cantidad"].get(tk, 0.0) + (cantidad or 0.0)
        antes = vistos[fecha]; vistos[fecha] = antes + (importe or 0.0)
        u = _umbral.get(tk)
        if u and antes < u <= vistos[fecha]:
            _grandes[tk] = _grandes.get(tk, 0) + 1
            ahora = datetime.now()
            _cola_blq.append({"clave": f"BLQ:{tk}|{fecha}", "fecha": ahora.strftime("%Y-%m-%d"), "ts": ahora.isoformat(timespec="milliseconds"),
                              "tk": f"BLQ:{tk}", "precio": round(u, 0), "nom": float(_grandes[tk]), "monto": round(vistos[fecha], 0),
                              "acum": round(vistos[fecha], 0), "lado": "M", "var": None, "maxd": None, "mind": round(s, 3)})
    except Exception:
        pass


def avisos():
    """Operaciones grandes nuevas (se publican al instante) y, la primera vez, las franjas del día."""
    out = _cola_blq[:]; del _cola_blq[:len(out)]
    if _zonas and not _info.get("zonas_enviadas"):
        _info["zonas_enviadas"] = True; hoy = datetime.now()
        for hhmm, rel, n in _zonas:
            out.append({"clave": f"ZONA:{hhmm}|{hoy:%Y-%m-%d}", "fecha": hoy.strftime("%Y-%m-%d"), "ts": hoy.isoformat(timespec="milliseconds"),
                        "tk": f"ZONA:{hhmm}", "precio": rel, "nom": float(n), "monto": 0.0, "acum": None, "lado": "M", "var": None,
                        "maxd": None, "mind": None})
    return out


def filas(ahora=None):
    """Una fila por especie con la proyección del minuto (para la tabla ops)."""
    if not _plant: return []
    ahora = ahora or datetime.now()
    mm = ahora.hour * 60 + ahora.minute
    if not (631 <= mm <= FIN_SEG // 60 - 1): return []
    clave_min = f"{mm // 60:02d}:{mm % 60:02d}"
    out = []
    for medida, pre in PREFIJO.items():
        for tk in PANEL_E1:
            visto = _cuenta[medida].get(tk, 0); q = _plant.get((medida, tk, clave_min))
            if not q or visto <= 0: continue
            mn, md, mx = (visto * x for x in q)
            out.append({"clave": f"{pre}{tk}|{ahora:%Y-%m-%dT%H:%M}", "fecha": ahora.strftime("%Y-%m-%d"),
                        "ts": ahora.isoformat(timespec="milliseconds"), "tk": f"{pre}{tk}", "precio": round(md, 1), "nom": round(float(visto), 1),
                        "monto": 0.0, "acum": round(visto + md, 1), "lado": "M", "var": None, "maxd": round(mx, 1), "mind": round(mn, 1)})
    return out
