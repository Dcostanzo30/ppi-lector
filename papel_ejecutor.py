"""Órdenes de práctica con precio (paper trading, sin dinero real): no manda NADA al mercado.

Corre en un hilo del relevo mientras el lector graba. Cada 5 s lee de Supabase las órdenes con precio de la cuenta de rotación
(tabla papel_ordenes) y anota en papel_ops lo que se habría ejecutado. La orden tiene un solo precio y espera ahí (Domingo, 30/12/2026):
cuando el mercado llega, se ejecuta la cantidad que el mercado absorbe a ese precio; si no alcanza, queda parcial y sigue esperando.
  - Al ponerla: toma del libro la contraparte que ya haya a ese precio o mejor, renglón por renglón.
  - Después, esperando, se ejecuta siempre a su precio, con dos fuentes: la contraparte que aparece en el libro, y las operaciones de la
    cinta en las que el mercado vino a buscar ese precio (compras agresivas para una venta, ventas agresivas para una compra).
  - Fila: si la operación fue justo a su precio, primero se ejecuta lo que ya estaba delante en el libro; si lo pasó, la orden iba primero.
  - Varias órdenes del mismo activo se reparten la misma cantidad del mercado, primero la de mejor precio: nada se cuenta dos veces.
Lo ejecutado se deduce siempre de papel_ops (grupo de la orden): si en el relevo de turnos hay dos procesos a la vez, la clave única
(grupo, n) deja entrar a uno solo, y el otro descuenta lo que ya usó el primero."""
import csv, json, os, queue, time
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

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
        self.activos = set()            # especies con órdenes vivas: solo de esas se guardan operaciones
        self.nuevas = queue.Queue()     # operaciones de la cinta que llegan desde el lector
        self.eventos = {}               # especie -> [[fecha, precio, nominales que quedan, lado], ...] sin procesar
        self.usado = {}                 # (especie, lado, precio) -> nominales ya tomados de ese renglón mientras siga en el libro
        self.cola = {}                  # orden -> nominales que tiene delante a su mismo precio
        self.vistas, self.leidas = set(), set()

    def operacion(self, tk, fecha, precio, nom, lado):
        """La llama el lector con cada operación (rápida: solo encola)."""
        if tk in self.activos and precio and nom:
            self.nuevas.put((tk, fecha, precio, nom, lado))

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
        while not self.nuevas.empty():
            tk, *ev = self.nuevas.get(); self.eventos.setdefault(tk, []).append(ev)
        if not DESDE <= ahora.strftime("%H:%M") < HASTA:
            self.eventos.clear()
            return 0
        ords = self.leer("papel_ordenes?select=*&cancelada=is.null&order=id")
        ords = [o for o in ords if not o.get("cancelada") and (not o["vence"] or o["vence"] >= hoy) and o["especie"] in self.pad]
        if not ords:
            self.activos = set(); self.eventos.clear()
            return 0
        ops = self.leer("papel_ops?select=grupo,n,creado,cuenta,cartera,tipo,especie,cantidad,usd,ars,detalle&order=id")
        self.descontar_ajenas(ops)
        vivas = []
        for o in ords:
            mias = [x for x in ops if x["grupo"] == o["grupo"]]
            falta = int(float(o["cantidad"]) - sum(float(x["cantidad"]) for x in mias if x["tipo"] in ("COMPRA", "VENTA")))
            if falta > 0:
                vivas.append((o, falta, len(mias)))
        self.activos = {o["especie"] for o, _, _ in vivas}
        for k in list(self.usado):       # el renglón se fue del libro: si vuelve, es cantidad nueva
            lb = self.fresco(k[0])
            if lb and k[2] not in {p for p, _ in lb["offers" if k[1] == "COMPRA" else "bids"]}:
                del self.usado[k]
        # prioridad del mercado: primero el mejor precio, después la más vieja
        vivas.sort(key=lambda v: (-float(v[0]["limite"]) if v[0]["lado"] == "COMPRA" else float(v[0]["limite"]), v[0]["id"]))
        hechas = 0
        for o, falta, n in vivas:
            filas = self.ejecutar(o, falta, ops, ahora)
            self.vistas.add(o["id"])
            if not filas:
                continue
            for i, f in enumerate(filas):
                f.update(grupo=o["grupo"], n=n + i)
            r = self.s.post(f"{self.url}/rest/v1/papel_ops", data=json.dumps(filas), headers=self.cab({"Prefer": "return=minimal"}), timeout=10)
            if r.status_code == 409:     # el otro turno ya la anotó: en la próxima vuelta se descuenta lo suyo
                continue
            if r.status_code >= 300:
                raise RuntimeError(f"anotar {r.status_code} {r.text[:120]}")
            self.leidas |= {(f["grupo"], f["n"]) for f in filas}
            self.gastar(o["especie"], o["lado"], filas[-1]["detalle"])
            ops += filas; hechas += 1
        self.eventos.clear()
        return hechas

    def gastar(self, tk, lado, det):
        for p, k in det.get("tomado") or []:
            self.usado[(tk, lado, p)] = self.usado.get((tk, lado, p), 0) + k
        for f, p, k in det.get("cinta") or []:
            for ev in self.eventos.get(tk, []):
                if ev[0] == f and ev[1] == p and ev[2] >= k:
                    ev[2] -= k
                    break

    def descontar_ajenas(self, ops):
        """Lo que anotó otro proceso hace menos de 20 minutos usó cantidades que acá también se ven: se descuentan."""
        for x in ops:
            k = (x["grupo"], x["n"])
            if k in self.leidas:
                continue
            self.leidas.add(k)
            d = x.get("detalle") or {}
            if "orden" in d and x.get("creado") and (datetime.now(timezone.utc) - datetime.fromisoformat(x["creado"].replace("Z", "+00:00"))).total_seconds() < 1200:
                self.gastar(x["especie"], x["tipo"], d)

    def cruce(self, o, falta, lb, ahora):
        """Qué se ejecuta ahora: (renglones [precio, cantidad] de la ejecución, lo tomado del libro, lo tomado de la cinta)."""
        tk, compra, lim, oid = o["especie"], o["lado"] == "COMPRA", float(o["limite"]), o["id"]
        det, tomado, cinta = [], [], []
        if oid not in self.vistas:       # recién puesta (o primera vuelta del día): toma el libro a los precios que hay
            creada = datetime.fromisoformat(str(o["creado"]).replace("Z", "+00:00")).astimezone(ZoneInfo("America/Argentina/Buenos_Aires"))
            if creada.strftime("%Y-%m-%d") == ahora.strftime("%Y-%m-%d") and (ahora - creada.replace(tzinfo=None)).total_seconds() > 60:
                self.vistas.add(oid)
        nueva = oid not in self.vistas
        for p, k in lb["offers" if compra else "bids"]:
            if not p or not k or (p > lim + 1e-9 if compra else p < lim - 1e-9):
                continue
            t = min(falta, int(k - self.usado.get((tk, o["lado"], p), 0)))
            if t > 0:
                tomado.append([p, t]); falta -= t
                if nueva:
                    det.append([p, t])
                elif det:
                    det[0][1] += t
                else:
                    det.append([lim, t])
        delante = next((k for p, k in lb["bids" if compra else "offers"] if p and k and abs(p - lim) < 1e-9), None)
        if delante is not None:          # la fila solo se acorta: si cancelan los de adelante, la orden avanza
            self.cola[oid] = min(self.cola.get(oid, delante), delante)
        if nueva:
            return det, tomado, cinta
        for f, p, k, lado in self.eventos.get(tk, []):
            if falta <= 0:
                break
            paso = p < lim - 1e-9 if compra else p > lim + 1e-9
            justo = abs(p - lim) < 1e-9
            if lado != ("V" if compra else "C") and not (lado == "M" and paso):
                continue
            if paso:
                self.cola[oid] = 0; t = k
            elif justo:
                c = self.cola.get(oid, 0); t = max(0, k - c); self.cola[oid] = max(0, c - k)
            else:
                continue
            t = min(falta, int(t))
            if t > 0:
                cinta.append([f, p, t]); falta -= t
                if det:
                    det[0][1] += t
                else:
                    det.append([lim, t])
        return det, tomado, cinta

    def ejecutar(self, o, falta, ops, ahora):
        tk, compra = o["especie"], o["lado"] == "COMPRA"
        tipo, mon = self.pad[tk]; cada = 100 if tipo in ("BONOS", "LETRAS", "ON") else 1; tasa = TASA.get(tipo, 0.00726)
        lb = self.fresco(tk)
        if not lb:
            return None
        cta = [x for x in ops if x["cuenta"] == "ROTACION"]
        usd, ars = round(sum(float(x["usd"]) for x in cta), 2), round(sum(float(x["ars"]) for x in cta), 2)
        if not compra and o["cuenta"] == "ROTACION":
            tengo = sum(float(x["cantidad"]) * (1 if x["tipo"] == "COMPRA" else -1) for x in cta
                        if x["cartera"] == o["cartera"] and x["especie"] == tk and x["tipo"] in ("COMPRA", "VENTA"))
            falta = min(falta, int(tengo))
        if falta <= 0:
            return None
        det, tomado, cinta = self.cruce(o, falta, lb, ahora)
        p = barrer(det, cada, tasa, compra, cant=sum(k for _, k in det)) if det else None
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
            return None                  # sin efectivo: sigue pendiente
        if compra and mon == "ARS" and neto > ars + 0.005:
            v = barrer(a["bids"], 100, 0.006, False, neto=neto - ars)
            c = v and not v["corto"] and barrer(d["offers"], 100, 0.006, True, cant=v["cant"])
            if not c or c["corto"] or c["monto"] + c["costo"] > usd + 0.005:
                return None
            filas.append(dict(base, tipo="CAMBIO", usd=-round(c["monto"] + c["costo"], 2), ars=round(v["monto"] - v["costo"], 2),
                              detalle={"vn": v["cant"], "AL30": v["det"], "AL30D": c["det"]}))
        filas.append(dict(base, tipo=o["lado"], especie=tk, cantidad=p["cant"], precio=p["precio"], moneda=mon, costo=p["costo"],
                          detalle={"libro": p["det"], "tomado": tomado, "cinta": cinta, "orden": o["id"], "limite": float(o["limite"])},
                          **{"ars" if mon == "ARS" else "usd": -neto if compra else neto}))
        return filas


def correr(ej):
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
