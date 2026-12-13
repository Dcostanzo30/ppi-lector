"""Dólar linked en el secundario de A3 Mercados (ex MAE), para completar el volumen de BYMA en la estimación de las
ventas del BCRA (cobertura.py). Acordado con Domingo el 13/12/2026. Solo consulta la API abierta de marketdata.mae.com.ar.

Uso:  python mae_dl.py RUTA_FUENTES [--probar]
  - Detalle diario por título: /mercado/titulo/historicorentafija/detalle?oTitulo={"fecha": ...}, filtrado a dólar
    linked. La primera vez trae desde DESDE (02/06/2025); después solo lo nuevo (y repite la última semana).
Salida: fuentes/dl_secundario_mae.csv (fecha, ticker, plazo, segmento, moneda, precio, vn, monto_pesos, vn_usd_m, fuente)
  En el detalle histórico de A3, "monto" es el valor nominal (US$) y "volumen" el monto en pesos; vn_usd_m = VN / 1e6.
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
    un = "2026-12-11"
    pruebas = [
        ("titulo/historicorentafija", {"oTitulo": json.dumps({"fechaDesde": un, "fechaHasta": un})}),
        ("titulo/historicorentafija", {"oTitulo": json.dumps({"fechaDesde": un, "fechaHasta": un, "pagina": 1, "cantidad": 500})}),
        ("titulo/historicorentafija", {"oTitulo": json.dumps({"fechaDesde": un, "fechaHasta": un}), "page": 1, "pageSize": 500}),
        ("titulo/historicorentafija/detalle", {"oTitulo": json.dumps({"fecha": un})}),
        ("titulo/historicorentafijadetalle", {"oTitulo": json.dumps({"fecha": un})}),
        ("titulo/historicorentafija", {"oTitulo": json.dumps({"fechaDesde": un, "fechaHasta": un, "codTitulo": "D15E7"})}),
        ("rentafija/titulosfecha", {"oTitulo": json.dumps({"fechaDesde": un, "fechaHasta": un})}),
        ("titulo/rentafija/titulosfecha", {"oTitulo": json.dumps({"fechaDesde": un, "fechaHasta": un})}),
        ("rentafija/historico/detalle", {"oTitulo": json.dumps({"fecha": un})}),
        ("titulo/historicorentafija/" + un, None),
    ]
    md = [f"# Prueba API A3/MAE para dólar linked — {hoy:%d/%m/%Y}", ""]
    for ruta, p in pruebas:
        st, tx = get(ruta, p)
        md += [f"- GET {ruta} {p or ''} -> {st} :: {tx[:2500].replace(chr(10), ' ')}"]
        print(ruta, st, len(tx), flush=True)
    (fuentes / "MAE_DL_PROBE.md").write_text("\n".join(md) + "\n", encoding="utf-8")


DESDE = date(2025, 6, 2)


MODO = {}


def detalle(fecha):
    """Detalle del día por título. La API pagina (skip/take, 10 por defecto): se prueba cómo pedir todo y se pagina."""
    variantes = [
        lambda sk: {"oTitulo": json.dumps({"fecha": fecha, "skip": sk, "take": 500})},
        lambda sk: {"oTitulo": json.dumps({"fecha": fecha}), "skip": sk, "take": 500},
        lambda sk: {"oTitulo": json.dumps({"fecha": fecha, "Skip": sk, "Take": 500})},
        lambda sk: {"oTitulo": json.dumps({"fecha": fecha, "pagina": sk // 500 + 1, "cantidad": 500})},
    ]
    orden = [MODO["v"]] if "v" in MODO else range(len(variantes))
    for i in orden:
        filas, sk, total = [], 0, None
        while True:
            st, tx = get("titulo/historicorentafija/detalle", variantes[i](sk))
            if st != 200:
                break
            j = json.loads(tx)
            data = j.get("data") if isinstance(j, dict) else j
            total = j.get("total") if isinstance(j, dict) else None
            if not data:
                break
            filas += data
            if total is None or len(filas) >= total or len(data) < 11:
                break
            sk += len(data)
        if filas and ("v" in MODO or len(filas) > 10 or (total is not None and len(filas) >= total)):
            if "v" not in MODO:
                MODO["v"] = i
                print(f"Variante de paginación elegida: {i} ({len(filas)} filas de {total} el {fecha})", flush=True)
            return filas
    return None


def main():
    fuentes = Path(sys.argv[1] if len(sys.argv) > 1 else "fuentes")
    if "--probar" in sys.argv:
        probar(fuentes)
    ruta = fuentes / "dl_secundario_mae.csv"
    previo = pd.read_csv(ruta) if ruta.exists() else pd.DataFrame(columns=["fecha"])
    tenidas = set(previo.fecha.astype(str))
    # días a pedir: hábiles desde DESDE que no están (los últimos 5 se piden de nuevo por si A3 completa)
    hoy, d, dias = date.today(), DESDE, []
    while d <= hoy:
        if d.weekday() < 5 and (d.isoformat() not in tenidas or (hoy - d).days <= 7):
            dias.append(d.isoformat())
        d += timedelta(days=1)
    vacios = set((fuentes / "dl_secundario_mae_sin_datos.txt").read_text().split()) if (fuentes / "dl_secundario_mae_sin_datos.txt").exists() else set()
    nuevas = []
    for f in dias:
        if f in vacios and (hoy - date.fromisoformat(f)).days > 7:
            continue
        data = detalle(f)
        if not data:
            vacios.add(f)
            continue
        for x in data:
            tk = str(x.get("ticker", "")).split("/")[0].strip()
            if not PATRON.match(tk):
                continue
            # en el detalle histórico de A3: "monto" = valor nominal y "volumen" = monto en pesos (al revés que en resumen)
            nuevas.append(dict(fecha=f, ticker=tk, plazo=x.get("codigoPlazo") or x.get("plazo"), segmento=x.get("codigoSegmento"),
                               moneda=x.get("moneda"), precio=x.get("precioCierre") or x.get("ultimo"),
                               vn=x.get("monto"), monto_pesos=x.get("volumen"), fuente="A3/MAE historicorentafija"))
        time.sleep(0.3)
    print(f"Días pedidos: {len(dias)}; filas de dólar linked nuevas: {len(nuevas)}")
    (fuentes / "dl_secundario_mae_sin_datos.txt").write_text("\n".join(sorted(vacios)) + "\n")
    df = pd.concat([previo, pd.DataFrame(nuevas)], ignore_index=True) if nuevas else previo
    if df.empty:
        return
    df["vn_usd_m"] = (pd.to_numeric(df.vn, errors="coerce") / 1e6).round(3)
    df = df.drop_duplicates(["fecha", "ticker", "plazo", "segmento", "moneda"], keep="last").sort_values(["fecha", "ticker"])
    df.to_csv(ruta, index=False)
    print(df.groupby("fecha").vn_usd_m.sum().tail(10).to_string())


if __name__ == "__main__":
    main()
