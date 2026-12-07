"""Proyección E1 en vivo para la mesa (pedido de Domingo, 07/12/2026).

Durante la rueda cuenta, por especie del panel líder, los cambios del precio medio entre hojas válidas consecutivas, con la
misma definición que el bibliorato (punto 8.3): hora del evento entre 10:30 y 17:00, 5 niveles por lado, libro no cruzado;
una hoja inválida se saltea sin reiniciar el medio previo. Cada minuto aplica la plantilla E1 armada la noche anterior en
ppi--datos (estudios/microestructura/predictores/proyeccion_e1/plantilla_proxima.csv: los cocientes resto/visto de las 8
ruedas previas en cada minuto) y publica, por especie, una fila "E1:TICKER" en la tabla ops de Supabase:
  nom = movimientos vistos · precio = resto proyectado (mediana) · mind / maxd = banda mínimo–máximo · acum = total proyectado.
Si el lector se reinicia, retoma la cuenta desde la última fila publicada hoy. Nunca frena al lector: ante cualquier error,
no proyecta y sigue.
"""
import csv, io, os, time
from datetime import datetime
import requests

PANEL_E1 = ["ALUA", "BBAR", "BMA", "BYMA", "CEPU", "CRES", "ECOG", "EDN", "GGAL", "LOMA", "METR", "PAMP", "SUPV", "TGNO4",
            "TGSU2", "TRAN", "TXAR", "VALO", "YPFD"]
RUTA = "estudios/microestructura/predictores/proyeccion_e1/plantilla_proxima.csv"
_plant, _cuenta, _medio, _info = {}, {}, {}, {"base": "s/d", "estado": "sin plantilla"}


def _seg(fecha):
    try:
        d = datetime.fromisoformat(str(fecha).replace("Z", "+00:00"))
        return d.hour * 3600 + d.minute * 60 + d.second + d.microsecond / 1e6
    except ValueError:
        return None


def cargar_plantilla():
    tok = os.environ.get("DATOS_TOKEN", "")
    if not tok:
        _info["estado"] = "sin DATOS_TOKEN"; return
    try:
        r = requests.get(f"https://api.github.com/repos/Dcostanzo30/ppi--datos/contents/{RUTA}", timeout=30,
                         headers={"Authorization": f"Bearer {tok}", "Accept": "application/vnd.github.raw"})
        r.raise_for_status()
        for f in csv.DictReader(io.StringIO(r.text)):
            if f["min"] in ("s/d", "") or f["med"] in ("s/d", ""): continue
            _plant[(f["especie"], f["minuto"])] = (float(f["min"]), float(f["med"]), float(f["max"]))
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
                         params={"select": "tk,nom,ts", "fecha": f"eq.{hoy}", "tk": "like.E1:*", "order": "ts.desc", "limit": "2000"})
        r.raise_for_status()
        for f in r.json():
            tk = f["tk"][3:]
            if tk not in _cuenta and f.get("nom") is not None: _cuenta[tk] = int(f["nom"])
        if _cuenta: print(f"proyección E1: retomo la cuenta de {len(_cuenta)} especies", flush=True)
    except Exception as e:
        print(f"proyección E1: no pude retomar la cuenta ({str(e)[:80]})", flush=True)


def libro(tk, m):
    """Se llama con cada hoja (mensaje de libro, no operación) de una acción. Rápido: solo compara el medio."""
    if not _plant or tk not in PANEL_E1: return
    try:
        s = _seg(m.get("Date"))
        if s is None or not (37800 <= s <= 61200): return
        b = sorted(m.get("Bids") or [], key=lambda q: q.get("Position", 0)); a = sorted(m.get("Offers") or [], key=lambda q: q.get("Position", 0))
        if len(b) != 5 or len(a) != 5: return
        pb, pa = float(b[0]["Price"]), float(a[0]["Price"])
        if pb >= pa: return
        medio = (pb + pa) / 2
        if tk in _medio and medio != _medio[tk]: _cuenta[tk] = _cuenta.get(tk, 0) + 1
        elif tk not in _medio: _cuenta.setdefault(tk, 0)
        _medio[tk] = medio
    except Exception:
        pass


def filas(ahora=None):
    """Una fila por especie con la proyección del minuto (para la tabla ops)."""
    if not _plant: return []
    ahora = ahora or datetime.now()
    mm = ahora.hour * 60 + ahora.minute
    if not (631 <= mm <= 1019): return []
    clave_min = f"{mm // 60:02d}:{mm % 60:02d}"
    out = []
    for tk in PANEL_E1:
        visto = _cuenta.get(tk, 0); q = _plant.get((tk, clave_min))
        if not q or visto <= 0: continue
        mn, md, mx = (visto * x for x in q)
        out.append({"clave": f"E1:{tk}|{ahora:%Y-%m-%dT%H:%M}", "fecha": ahora.strftime("%Y-%m-%d"),
                    "ts": ahora.isoformat(timespec="milliseconds"), "tk": f"E1:{tk}", "precio": round(md, 1), "nom": float(visto),
                    "monto": 0.0, "acum": round(visto + md, 1), "lado": "M", "var": None, "maxd": round(mx, 1), "mind": round(mn, 1)})
    return out
