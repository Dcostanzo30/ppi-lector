"""Dólar linked en el secundario de A3 Mercados (ex MAE), para completar el volumen de BYMA en la estimación de las
ventas del BCRA (cobertura.py). Acordado con Domingo el 13/12/2026. Solo consulta la API abierta de marketdata.mae.com.ar.

Uso:  python mae_dl.py RUTA_FUENTES [--probar]
  - Foto diaria: /mercado/datos/RF (todas las operaciones de renta fija del día), filtrada a dólar linked.
  - Historia: si la API la da por título (se prueba con --probar y se deja constancia en fuentes/MAE_DL_PROBE.md).
Salida: fuentes/dl_secundario_mae.csv (fecha, ticker, plazo, segmento, moneda, precio, cantidad, monto_pesos, vn_usd_m, fuente)
  En A3/MAE la cantidad ya es VN en US$ (precio por 1 VN); vn_usd_m = cantidad / 1e6.
"""
import json, re, sys, time
from datetime import date, timedelta
from pathlib import Path

import pandas as pd
import requests

API = "https://api.marketdata.mae.com.ar/api/mercado"
H = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) Chrome/120 Safari/537.36", "Accept": "application/json",
     "Origin": "https://marketdata.mae.com.ar", "Referer": "https://marketdata.mae.com.ar/"}
PATRON = re.compile(r"^(D\d{2}[A-Z]\d|TZV\d\d|TZVD\d|TMVE\d)$")


def get(ruta, params=None):
    for i in range(3):
        try:
            r = requests.get(f"{API}/{ruta}", params=params, headers=H, timeout=40)
            return r.status_code, r.text
        except Exception as e:
            err = repr(e)[:300]
            time.sleep(3)
    return 0, err


def filas_rf(lista, fecha, fuente):
    out = []
    for x in lista or []:
        tk = str(x.get("ticker", "")).split("/")[0].strip()
        if not PATRON.match(tk):
            continue
        precio = x.get("ultimo") or x.get("precioCierre")
        monto = x.get("monto")
        out.append(dict(fecha=fecha, ticker=tk, plazo=x.get("plazo") or x.get("codigoPlazo"), segmento=x.get("segmento"),
                        moneda=x.get("moneda"), precio=precio, cantidad=x.get("volumen") or x.get("cantidad"),
                        monto_pesos=monto, fuente=fuente))
    return out


def probar(fuentes):
    hoy = date.today()
    d0, d1 = (hoy - timedelta(days=30)).isoformat(), hoy.isoformat()
    pruebas = [
        ("datos/RF", None),
        ("resumen/RF", None),
        ("rentafija/titulosfecha", {"oTitulo": json.dumps({"fechaDesde": d0, "fechaHasta": d1})}),
        ("renta-fija/titulosfecha", {"oTitulo": json.dumps({"fechaDesde": d0, "fechaHasta": d1})}),
        ("titulo/titulosfecha", {"oTitulo": json.dumps({"fechaDesde": d0, "fechaHasta": d1, "tipo": "RF"})}),
        ("rentafija/valorescierre/volumentasas", {"oTitulo": json.dumps({"codTitulo": "D15E7", "plazo": "000", "segmento": "BT", "moneda": "$", "fechaDesde": d0, "fechaHasta": d1})}),
        ("rentafija/valorescierre/volumenprecios", {"oTitulo": json.dumps({"codTitulo": "D15E7", "plazo": "000", "segmento": "BT", "moneda": "$", "fechaDesde": d0, "fechaHasta": d1})}),
        ("titulo/historico", {"oTitulo": json.dumps({"codTitulo": "D15E7", "fechaDesde": d0, "fechaHasta": d1})}),
        ("titulo/historicorentafija", {"oTitulo": json.dumps({"fechaDesde": d0, "fechaHasta": d1})}),
        ("rentafija/historico", {"oTitulo": json.dumps({"codTitulo": "D15E7", "fechaDesde": d0, "fechaHasta": d1})}),
        ("titulo/valorescierre", {"oTitulo": json.dumps({"codTitulo": "D15E7", "tipoEmision": "TPN", "plazo": "000", "segmento": "BT", "moneda": "$", "fechaDesde": d0, "fechaHasta": d1})}),
        ("mapa", {"oTitulo": json.dumps({"segmento": "BT", "plazo": "000", "moneda": "$"})}),
    ]
    md = [f"# Prueba API A3/MAE para dólar linked — {hoy:%d/%m/%Y}", ""]
    for ruta, p in pruebas:
        st, tx = get(ruta, p)
        md += [f"- GET {ruta} {p or ''} -> {st} :: {tx[:600].replace(chr(10), ' ')}"]
        print(ruta, st, len(tx), flush=True)
    (fuentes / "MAE_DL_PROBE.md").write_text("\n".join(md) + "\n", encoding="utf-8")


def main():
    fuentes = Path(sys.argv[1] if len(sys.argv) > 1 else "fuentes")
    if "--probar" in sys.argv:
        probar(fuentes)
    ruta = fuentes / "dl_secundario_mae.csv"
    previo = pd.read_csv(ruta) if ruta.exists() else pd.DataFrame()
    st, tx = get("datos/RF")
    nuevas = []
    if st == 200:
        try:
            d = date.today()
            while d.weekday() >= 5:                   # fin de semana: la API muestra la última rueda
                d -= timedelta(days=1)
            nuevas = filas_rf(json.loads(tx), d.isoformat(), "MAE datos/RF")
        except Exception as e:
            print("datos/RF ilegible:", e)
    print(f"datos/RF: {st}, {len(nuevas)} filas de dólar linked")
    df = pd.concat([previo, pd.DataFrame(nuevas)], ignore_index=True)
    if df.empty:
        return
    for c in ("precio", "monto_pesos"):
        df[c] = pd.to_numeric(df[c], errors="coerce")
    # en A3/MAE la cantidad es valor nominal en US$ y el precio es por 1 VN (no por 100 como en BYMA)
    df["vn_usd_m"] = (pd.to_numeric(df.cantidad, errors="coerce") / 1e6).round(3)
    df = df.drop_duplicates(["fecha", "ticker", "plazo", "segmento", "moneda"], keep="last").sort_values(["fecha", "ticker"])
    df.to_csv(ruta, index=False)
    print(df[df.fecha == df.fecha.max()].to_string())


if __name__ == "__main__":
    main()
