"""Órdenes de práctica con precio (paper trading, sin dinero real): no manda NADA al mercado.

Corre en un hilo del relevo mientras el lector graba. Cada 5 s lee de Supabase las órdenes con precio de la cuenta de rotación
(tabla papel_ordenes) y, si en el libro hay contraparte a ese precio o mejor, anota la operación en papel_ops, renglón por renglón.
Lo que falta sigue pendiente. Lo ejecutado se deduce siempre de papel_ops (grupo de la orden): si en el relevo de turnos hay dos
procesos a la vez, la clave única (grupo, n) deja entrar a uno solo y no se duplica nada."""
import csv, json, os, time
from datetime import datetime

DESDE, HASTA = "10:30", "18:00"
TASA = {"BONOS": 0.006, "ON": 0.006, "LETRAS": 0.002}


def padron():
    with open(os.environ.get("UNIVERSO", "universo.csv"), encoding="utf-8") as fh:
        return {f["ticker"]: (f["tipo"], "USD" if f["moneda"] == "MEP" else "ARS") for f in csv.DictReader(fh)
                if f["anillo"] in ("nucleo", "2") and f["plazo"] == "A-24HS" and f["moneda"] in ("ARS", "MEP") and f["tipo"] != "ACCIONES-USA"}


def barrer(ren, cada, tasa, compra, cant=None, neto=None, lim=None):
    """Recorre los renglones [precio, cantidad]. cant: nominales pedidos; neto: venta que deja ese neto. Devuelve None si no hay nada."""
    det, q, monto, corto = [], 0, 0.0, True
    for p, k in ren:
        if not p or not k or p <= 0 or k <= 0 or (lim is not None and (p > lim + 1e-9 if compra else p < lim - 1e-9)):
            continue
        falta = cant - q if cant is not None else -int(-((neto / (1 - tasa) - monto) * cada / p) // 1)
        t = min(int(k), max(0, falta))
        if t > 0:
            det.append([p, t]); q += t; monto += t * p / cada
        if t >= falta:
            corto = False
            break
    if not q:
        return None
    return {"cant": q, "monto": round(monto, 2), "precio": round(monto * cada / q, 6), "costo": round(monto * tasa, 2), "det": det, "corto": corto}


class Ejecutor:
    def __init__(self, url, cab, sesion, libro):
        """libro(tk) -> ({"bids": [...], "offers": [...]}, hora en que llegó) o None."""
        self.url, self.cab, self.s, self.libro, self.pad = url, cab, sesion, libro, padron()
        self.usado = {}     # (orden, precio) -> nominales ya tomados de ese renglón mientras siga en el libro

    def leer(self, ruta):
        filas = []
        while True:
            r = self.s.get(f"{self.url}/rest/v1/{ruta}&limit=1000&offset={len(filas)}", headers=self.cab(), timeout=10)
            if r.status_code >= 300:
                raise RuntimeError(f"{r.status_code} {r.text[:120]}")
            x = r.json(); filas += x
            if len(x) < 1000:
                return filas

    def fresco(self, tk):
        x = self.libro(tk)
        return x[0] if x and time.time() - x[1] < 600 else None

    def vuelta(self, ahora=None):
        ahora = ahora or datetime.now(); hoy = ahora.strftime("%Y-%m-%d")
        if not DESDE <= ahora.strftime("%H:%M") < HASTA:
            return 0
        ords = self.leer("papel_ordenes?select=*&cancelada=is.null&order=id")
        ords = [o for o in ords if not o.get("cancelada") and (not o["vence"] or o["vence"] >= hoy) and o["especie"] in self.pad]
        if not ords:
            return 0
        ops = self.leer("papel_ops?select=grupo,cuenta,cartera,tipo,especie,cantidad,usd,ars&order=id")
        hechas = 0
        for o in ords:
            mias = [x for x in ops if x["grupo"] == o["grupo"]]
            falta = int(float(o["cantidad"]) - sum(float(x["cantidad"]) for x in mias if x["tipo"] in ("COMPRA", "VENTA")))
            if falta <= 0:
                continue
            filas = self.ejecutar(o, falta, ops)
            if not filas:
                continue
            for i, f in enumerate(filas):
                f.update(grupo=o["grupo"], n=len(mias) + i)
            r = self.s.post(f"{self.url}/rest/v1/papel_ops", data=json.dumps(filas), headers=self.cab({"Prefer": "return=minimal"}), timeout=10)
            if r.status_code == 409:        # el otro turno ya la anotó: se vuelve a leer en la próxima vuelta
                return hechas
            if r.status_code >= 300:
                raise RuntimeError(f"anotar {r.status_code} {r.text[:120]}")
            for p, k in filas[-1]["detalle"]["libro"]:
                self.usado[(o["id"], p)] = self.usado.get((o["id"], p), 0) + k
            ops += filas; hechas += 1
        return hechas

    def ejecutar(self, o, falta, ops):
        tk, compra = o["especie"], o["lado"] == "COMPRA"
        tipo, mon = self.pad[tk]; cada = 100 if tipo in ("BONOS", "LETRAS", "ON") else 1; tasa = TASA.get(tipo, 0.00726)
        lb = self.fresco(tk)
        if not lb:
            return None
        ren = lb["offers" if compra else "bids"]
        hay = {p for p, _ in ren}
        for k in [k for k in self.usado if k[0] == o["id"] and k[1] not in hay]:
            del self.usado[k]                # el renglón se fue: si vuelve, es oferta nueva
        ren = [[p, (k or 0) - self.usado.get((o["id"], p), 0)] for p, k in ren]
        cta = [x for x in ops if x["cuenta"] == "ROTACION"]
        usd, ars = round(sum(float(x["usd"]) for x in cta), 2), round(sum(float(x["ars"]) for x in cta), 2)
        if not compra and o["cuenta"] == "ROTACION":
            tengo = sum(float(x["cantidad"]) * (1 if x["tipo"] == "COMPRA" else -1) for x in cta
                        if x["cartera"] == o["cartera"] and x["especie"] == tk and x["tipo"] in ("COMPRA", "VENTA"))
            falta = min(falta, int(tengo))
        if falta <= 0:
            return None
        p = barrer(ren, cada, tasa, compra, cant=falta, lim=float(o["limite"]))
        if not p:
            return None
        a, d = self.fresco("AL30"), self.fresco("AL30D")
        mep = None
        if a and d and a["bids"] and a["offers"] and d["bids"] and d["offers"]:
            mep = round((a["bids"][0][0] + a["offers"][0][0]) / (d["bids"][0][0] + d["offers"][0][0]), 2)
        if mon == "ARS" and not mep:
            return None
        base = {"cuenta": o["cuenta"], "cartera": o["cartera"], "especie": None, "cantidad": None, "precio": None, "moneda": None, "costo": 0,
                "usd": 0, "ars": 0, "mep": mep, "detalle": None}
        filas = []
        neto = round(p["monto"] + p["costo"], 2) if compra else round(p["monto"] - p["costo"], 2)
        if compra and mon == "USD" and neto > usd + 0.005:
            return None                      # sin efectivo: sigue pendiente
        if compra and mon == "ARS" and neto > ars + 0.005:
            v = barrer(a["bids"], 100, 0.006, False, neto=neto - ars)
            c = v and not v["corto"] and barrer(d["offers"], 100, 0.006, True, cant=v["cant"])
            if not c or c["corto"] or c["monto"] + c["costo"] > usd + 0.005:
                return None
            filas.append(dict(base, tipo="CAMBIO", usd=-round(c["monto"] + c["costo"], 2), ars=round(v["monto"] - v["costo"], 2),
                              detalle={"vn": v["cant"], "AL30": v["det"], "AL30D": c["det"]}))
        filas.append(dict(base, tipo=o["lado"], especie=tk, cantidad=p["cant"], precio=p["precio"], moneda=mon, costo=p["costo"],
                          detalle={"libro": p["det"], "orden": o["id"], "limite": float(o["limite"])},
                          **{"ars" if mon == "ARS" else "usd": -neto if compra else neto}))
        return filas


def correr(url, cab, sesion, libro):
    try:
        ej = Ejecutor(url, cab, sesion, libro)
    except Exception as e:
        print("órdenes de práctica: apagado:", str(e)[:120], flush=True)
        return
    errores = 0
    while True:
        time.sleep(5)
        try:
            n = ej.vuelta()
            if n:
                print(f"{datetime.now():%H:%M:%S} órdenes de práctica: {n} ejecutadas", flush=True)
        except Exception as e:
            errores += 1
            if errores in (1, 10, 100) or errores % 1000 == 0:
                print(f"{datetime.now():%H:%M:%S} órdenes de práctica: error {errores}: {str(e)[:150]}", flush=True)
            time.sleep(25)          # por ejemplo, si las tablas todavía no están creadas
