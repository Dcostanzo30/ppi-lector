"""Cobertura cambiaria: interés abierto de futuros de dólar (A3) + circulación de títulos dólar linked del Tesoro.

Acordado con Domingo el 12/12/2026. Sirve para seguir el stock de cobertura cambiaria y separar precio de cantidad
(¿la cobertura crece porque la pide el mercado o porque la ofrece el Estado?).

Uso:  python cobertura.py RUTA_FUENTES        (RUTA_FUENTES = carpeta fuentes/ de ppi--datos)

Qué hace:
  1. Interés abierto: baja de la API pública de A3 (CEM2, sin credenciales) los cierres de los futuros de dólar (DLR)
     y guarda por contrato y por día: ajuste, volumen, interés abierto y su variación. Cada contrato es de US$ 1.000.
     La primera vez trae la historia desde DESDE; después solo lo nuevo (refresca los últimos días por si A3 corrige).
     -> fuentes/a3_interes_abierto.csv
  2. Circulación: reconstruye el valor nominal en circulación de cada título del Tesoro a partir de
     fuentes/finanzas/instrumentos.csv y operaciones.csv. Cuando el comunicado informa la circulación, ese dato
     (oficial) manda. Entre un dato oficial y el siguiente suma lo adjudicado (licitación, segunda vuelta, conversión
     de entrada) y resta lo rescatado cuando el título fue el origen de una conversión. Eso queda "a confirmar".
     Al vencimiento la circulación pasa a cero.
     -> fuentes/finanzas/circulacion.csv            (foto de hoy, todos los títulos vigentes)
     -> fuentes/finanzas/circulacion_control.csv    (diferencia entre la reconstrucción y cada dato oficial nuevo:
                                                     operaciones que el registro no capta)
  3. Resumen: serie diaria de cobertura en US$ millones (futuros + dólar linked + dual TAMAR/dólar linked).
     -> fuentes/cobertura_cambiaria.csv y fuentes/COBERTURA.md

Límites:
  - El interés abierto es el total del mercado, no la posición del BCRA (A3 no la publica).
  - La circulación de dólar linked es completa desde nov-2025 (inicio del registro de finanzas); un título emitido
    antes y sin reapertura ni dato oficial posterior no aparece.
  - Las fechas de los títulos son las de licitación, no las de liquidación (diferencia de 1 a 3 días).
"""
import re, sys, time
from datetime import date, timedelta
from pathlib import Path

import pandas as pd
import requests

API = "https://apicem.matbarofex.com.ar/api/v1/closing-prices"
DESDE = date(2023, 1, 1)
REFRESCO_DIAS = 7
MESES = ["ENE", "FEB", "MAR", "ABR", "MAY", "JUN", "JUL", "AGO", "SEP", "OCT", "NOV", "DIC"]
LETRA_MES = "EFMAYJLGSOND"
CLASES_COBERTURA = ("dolar_linked", "dual_tamar_dolar_linked")


# ---------------------------------------------------------------- 1. interés abierto (A3)

def bajar_a3(d0, d1):
    filas, pagina = [], 1
    while True:
        for intento in range(4):
            try:
                r = requests.get(API, params=dict(product="DLR", type="FUT", **{"from": d0.isoformat(), "to": d1.isoformat()},
                                                  page=pagina, pageSize=1000), timeout=60)
                r.raise_for_status()
                j = r.json()
                break
            except Exception as e:
                if intento == 3:
                    raise RuntimeError(f"A3 {d0}..{d1} página {pagina}: {e}")
                time.sleep(5 * (intento + 1))
        datos = j.get("data") or []
        filas += datos
        if not datos or len(filas) >= int(j.get("totalEntries") or 0):
            return filas
        pagina += 1
        time.sleep(0.5)


def contrato(simbolo):
    m = re.fullmatch(r"DLR(\d{2})(\d{4})", str(simbolo))
    return f"DLR/{MESES[int(m.group(1)) - 1]}{m.group(2)[2:]}" if m else str(simbolo)


def interes_abierto(fuentes):
    ruta = fuentes / "a3_interes_abierto.csv"
    previo = pd.read_csv(ruta, dtype={"simbolo_a3": str}) if ruta.exists() else pd.DataFrame()
    hoy = date.today()
    d0 = DESDE if previo.empty else date.fromisoformat(previo.fecha.max()) - timedelta(days=REFRESCO_DIAS)
    nuevas, a = [], d0
    while a <= hoy:                                   # de a un mes, para no pedir páginas enormes
        b = min(date(a.year + (a.month == 12), a.month % 12 + 1, 1) - timedelta(days=1), hoy)
        for x in bajar_a3(a, b):
            if x.get("optionType"):
                continue
            nuevas.append(dict(fecha=str(x["dateTime"])[:10], contrato=contrato(x["symbol"]), simbolo_a3=x["symbol"],
                               ajuste=x.get("settlement"), cierre=x.get("close"), volumen=x.get("volume"),
                               operaciones=x.get("tradeCount"), interes_abierto=x.get("openInterest"),
                               variacion_ia=x.get("openInterestChange"), tasa_implicita=x.get("impliedRate")))
        print(f"A3 {a}..{b}: acumuladas {len(nuevas)} filas", flush=True)
        a = b + timedelta(days=1)
    df = pd.concat([previo, pd.DataFrame(nuevas)], ignore_index=True) if nuevas else previo
    if df.empty:
        return df
    df = df.drop_duplicates(["fecha", "simbolo_a3"], keep="last").sort_values(["fecha", "simbolo_a3"])
    df = df[pd.to_numeric(df.interes_abierto, errors="coerce").fillna(0) > 0]   # contratos vencidos o sin posiciones
    df.to_csv(ruta, index=False)
    return df


# ---------------------------------------------------------------- 2. circulación de títulos

def ticker_por_vencimiento(clase, venc):
    if clase == "dolar_linked" and pd.notna(venc):
        return f"D{venc.day:02d}{LETRA_MES[venc.month - 1]}{str(venc.year)[-1]}"
    return None


def origen_conversion(titulo):
    t = str(titulo)
    m = re.search(r"LELINK\s+([A-Z]\d{2}[A-Z]\d)\b", t) or re.search(r"\(([A-Z]{1,4}\d{1,2}[A-Z]?\d?)\)", t)
    return m.group(1) if m else None


def eventos(finanzas):
    ins = pd.read_csv(finanzas / "instrumentos.csv", parse_dates=["fecha", "vencimiento"])
    ops = pd.read_csv(finanzas / "operaciones.csv")
    ins = ins[ins.tipo_doc.isin(["resultado", "resultado_segunda_vuelta", "resultado_conversion"])].copy()
    # ticker faltante: otro registro con la misma clase y vencimiento, o la nomenclatura de las LELINK
    ref = ins.dropna(subset=["ticker"]).groupby(["clase", "vencimiento"]).ticker.first()
    falta = ins.ticker.isna()
    ins.loc[falta, "ticker"] = [ref.get((c, v)) or ticker_por_vencimiento(c, v)
                                for c, v in zip(ins.loc[falta, "clase"], ins.loc[falta, "vencimiento"])]
    ins = ins.dropna(subset=["ticker"])
    ev = []
    for _, r in ins.iterrows():
        ev.append(dict(fecha=r.fecha, ticker=r.ticker, clase=r.clase, moneda=r.moneda, vencimiento=r.vencimiento,
                       tipo="entrada", vno=r.vno_adjudicado, oficial=r.vno_circulacion, doc=r.doc))
    # salidas: el título de origen de cada conversión pierde lo rescatado (suma de los tramos del comunicado)
    titulos = ops.set_index("doc").titulo.to_dict()
    resc = ins[ins.vno_rescatado.notna()].groupby("doc").agg(vno=("vno_rescatado", "sum"), fecha=("fecha", "first"))
    for doc, r in resc.iterrows():
        org = origen_conversion(titulos.get(doc, ""))
        if org:
            ev.append(dict(fecha=r.fecha, ticker=org, clase=None, moneda=None, vencimiento=pd.NaT,
                           tipo="salida", vno=r.vno, oficial=float("nan"), doc=doc))
    ev = pd.DataFrame(ev)
    datos = ev[ev.tipo == "entrada"].groupby("ticker").agg(clase=("clase", lambda s: s.mode().iloc[-1]),
                                                         moneda=("moneda", "first"), vencimiento=("vencimiento", "max"))
    # la clase del registro a veces viene mal (TZV27 figura como cer): la descripción del título manda
    for tk, desc in ins.groupby("ticker").descripcion.apply(lambda s: " ".join(map(str, s)).upper()).items():
        if "DUAL TAMAR / DÓLAR LINKED" in desc or "DUAL TAMAR/DÓLAR LINKED" in desc:
            datos.loc[tk, "clase"] = "dual_tamar_dolar_linked"
        elif "VINCULAD" in desc and "DÓLAR" in desc:
            datos.loc[tk, "clase"] = "dolar_linked"
    ev = ev.drop(columns=["clase", "moneda", "vencimiento"]).join(datos, on="ticker")
    ev = ev[ev.clase.notna()]                          # salidas de títulos que no están en el registro
    orden = {"entrada": 0, "salida": 1}
    return ev.assign(o=ev.tipo.map(orden)).sort_values(["fecha", "o"]).drop(columns="o")


def reproducir(ev, hasta):
    """Circulación de cada título al cierre de 'hasta' y control contra cada dato oficial."""
    estado, control = {}, []
    for _, e in ev[ev.fecha <= hasta].iterrows():
        s = estado.setdefault(e.ticker, dict(vno=0.0, origen="a_confirmar", fecha_dato=None, ultimo_oficial=None,
                                             fecha_oficial=None, clase=e.clase, moneda=e.moneda, vencimiento=e.vencimiento))
        if e.tipo == "salida":
            s["vno"] -= float(e.vno or 0)
            s["origen"] = "a_confirmar"
        elif pd.notna(e.oficial):
            estimado = s["vno"] + float(e.vno or 0)
            if s["fecha_oficial"] is not None or s["vno"]:
                control.append(dict(fecha=e.fecha.date(), ticker=e.ticker, reconstruido=round(estimado, 1),
                                    oficial=float(e.oficial), diferencia=round(float(e.oficial) - estimado, 1), doc=e.doc))
            s.update(vno=float(e.oficial), origen="oficial", ultimo_oficial=float(e.oficial), fecha_oficial=e.fecha.date())
        else:
            s["vno"] += float(e.vno or 0)
            s["origen"] = "a_confirmar"
        s["fecha_dato"] = e.fecha.date()
    return estado, control


def circulacion(fuentes):
    fin = fuentes / "finanzas"
    ev = eventos(fin)
    hoy = pd.Timestamp(date.today())
    estado, control = reproducir(ev, hoy)
    filas = []
    for tk, s in sorted(estado.items(), key=lambda kv: kv[1]["vencimiento"]):
        if s["vencimiento"] < hoy:
            continue
        filas.append(dict(ticker=tk, clase=s["clase"], moneda=s["moneda"], vencimiento=s["vencimiento"].date(),
                          vno_circulacion=round(max(s["vno"], 0), 1), origen=s["origen"], fecha_dato=s["fecha_dato"],
                          ultimo_oficial=s["ultimo_oficial"], fecha_oficial=s["fecha_oficial"]))
    pd.DataFrame(filas).to_csv(fin / "circulacion.csv", index=False)
    pd.DataFrame(control).to_csv(fin / "circulacion_control.csv", index=False)
    return ev


def stock_linked(ev, fechas):
    ev = ev[ev.clase.isin(CLASES_COBERTURA)]
    out = {}
    for f in fechas:
        t = pd.Timestamp(f)
        estado, _ = reproducir(ev, t)
        vig = [s for s in estado.values() if s["vencimiento"] >= t]
        out[f] = dict(linked=sum(max(s["vno"], 0) for s in vig if s["clase"] == "dolar_linked"),
                      dual=sum(max(s["vno"], 0) for s in vig if s["clase"] == "dual_tamar_dolar_linked"),
                      linked_a_confirmar=any(s["origen"] != "oficial" for s in vig))
    return out


# ---------------------------------------------------------------- 3. resumen

def resumen(fuentes, ia, ev):
    if ia.empty:
        return
    tot = ia.groupby("fecha").agg(futuros_contratos=("interes_abierto", "sum"), variacion=("variacion_ia", "sum"))
    tot["futuros_usd_m"] = (tot.futuros_contratos / 1000).round(1)          # contrato = US$ 1.000
    inicio_registro = ev.fecha.min().date().isoformat()
    fechas = [f for f in tot.index if f >= inicio_registro]
    st = stock_linked(ev, fechas)
    tot["linked_usd_m"] = [st[f]["linked"] if f in st else None for f in tot.index]
    tot["dual_tamar_dl_usd_m"] = [st[f]["dual"] if f in st else None for f in tot.index]
    tot["total_usd_m"] = tot[["futuros_usd_m", "linked_usd_m", "dual_tamar_dl_usd_m"]].sum(axis=1, min_count=3)
    tot["linked_a_confirmar"] = [st[f]["linked_a_confirmar"] if f in st else None for f in tot.index]
    tot.reset_index().to_csv(fuentes / "cobertura_cambiaria.csv", index=False)

    u = tot.index.max()
    hace30 = tot.index[tot.index <= (date.fromisoformat(u) - timedelta(days=30)).isoformat()].max()
    pre25 = tot.index[tot.index <= "2025-10-24"].max()       # última rueda antes de las legislativas 2025

    def fila(f, nombre):
        if not isinstance(f, str):
            return f"| {nombre} | – | – | – | – |"
        r = tot.loc[f]
        g = lambda v: "–" if pd.isna(v) else f"{v:,.0f}".replace(",", ".")
        return f"| {nombre} ({f}) | {g(r.futuros_usd_m)} | {g(r.linked_usd_m)} | {g(r.dual_tamar_dl_usd_m)} | {g(r.total_usd_m)} |"

    md = [f"# Cobertura cambiaria — {date.today():%d/%m/%Y}", "",
          "US$ millones. Futuros = interés abierto total de DLR en A3 (contrato de US$ 1.000; es el total del mercado, "
          "no la posición del BCRA). Linked = VN en circulación de LELINK y bonos dólar linked; dual = bonos duales "
          "TAMAR/dólar linked. Circulación reconstruida desde el registro de finanzas (desde " + inicio_registro + ").", "",
          "| Fecha | Futuros | Dólar linked | Dual TAMAR/DL | Total |", "|---|---|---|---|---|",
          fila(u, "Último dato"), fila(hace30, "Hace 30 días"), fila(pre25, "Antes de las legislativas 2025")]
    if tot.loc[u, "linked_a_confirmar"]:
        md += ["", "Hay títulos con circulación **a confirmar** (sin dato oficial después de la última operación): "
                   "ver finanzas/circulacion.csv y circulacion_control.csv."]
    ult = ia[ia.fecha == u].sort_values("simbolo_a3")
    md += ["", f"## Futuros por contrato ({u})", "", "| Contrato | Ajuste | Interés abierto (contratos) | Variación | Tasa implícita |",
           "|---|---|---|---|---|"]
    for _, r in ult.iterrows():
        md.append(f"| {r.contrato} | {r.ajuste} | {int(r.interes_abierto):,} | {int(r.variacion_ia or 0):+,} | {r.tasa_implicita} |".replace(",", "."))
    circ = pd.read_csv(fuentes / "finanzas" / "circulacion.csv")
    circ = circ[circ.clase.isin(CLASES_COBERTURA)]
    md += ["", "## Dólar linked en circulación (VN US$ millones)", "", "| Título | Vence | Circulación | Origen |", "|---|---|---|---|"]
    for _, r in circ.iterrows():
        md.append(f"| {r.ticker} | {r.vencimiento} | {r.vno_circulacion:,.0f} | {r.origen.replace('_', ' ')} |".replace(",", "."))
    (fuentes / "COBERTURA.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    print("\n".join(md))


def main():
    fuentes = Path(sys.argv[1] if len(sys.argv) > 1 else "fuentes")
    ev = circulacion(fuentes)
    try:
        ia = interes_abierto(fuentes)
    except Exception as e:                            # sin A3 igual queda la circulación al día
        print(f"No se pudo bajar el interés abierto: {e}")
        ruta = fuentes / "a3_interes_abierto.csv"
        ia = pd.read_csv(ruta) if ruta.exists() else pd.DataFrame()
    resumen(fuentes, ia, ev)


if __name__ == "__main__":
    main()
