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
  3. Posición del BCRA en futuros: Planilla de Reservas Internacionales y Liquidez en Moneda Extranjera (mensual,
     sección IV.b, derivados liquidados en pesos). Se guarda el texto de cada planilla para controlar la lectura.
     -> fuentes/bcra_posicion_futuros.csv y fuentes/bcra_planilla_liquidez/
  4. Resumen en tres bloques (US$ millones): cobertura del mercado (futuros entre privados = interés abierto menos la
     posición vendida del BCRA), cobertura del Estado (futuros del BCRA + dólar linked + duales TAMAR/dólar linked)
     y cobertura total.
     -> fuentes/cobertura_cambiaria.csv y fuentes/COBERTURA.md

Límites:
  - La posición del BCRA en futuros es mensual: entre planillas se arrastra el último dato publicado.
  - Los dólar linked del Estado todavía no descuentan lo que tiene el BCRA en cartera (techo).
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


# ---------------------------------------------------------------- 1b. posición del BCRA en futuros (planilla mensual)

PLANILLA = "https://www.bcra.gob.ar/archivos/Pdfs/PublicacionesEstadisticas/temp{mm:02d}{aa:02d}.pdf"
PLANILLA_DESDE = date(2023, 1, 1)
NUM = r"-?\(?\d{1,3}(?:[.,]\d{3})*(?:[.,]\d+)?\)?"


def numero(t):
    t = t.strip()
    neg = t.startswith("-") or t.startswith("(")
    t = t.strip("-()")
    if re.search(r",\d{1,2}$", t):                     # 1.946,2
        t = t.replace(".", "").replace(",", ".")
    elif re.search(r"\.\d{1,2}$", t) and t.count(".") == 1 and "," not in t:
        pass                                          # 1946.2
    else:
        t = t.replace(",", "").replace(".", "")
    return -float(t) if neg else float(t)


def leer_planilla(texto):
    """Sección IV(b): derivados liquidados en pesos (futuros de dólar en A3). Devuelve cortas, largas (US$ millones)."""
    i = texto.find("liquidados por otros medios")
    if i < 0:
        return None, None
    bloque = texto[i:i + 1500]
    vals = {}
    for etiqueta in ("cortas", "largas"):
        m = re.search(r"Posiciones\s+" + etiqueta + r"[^\n\d-]*(" + NUM + r")", bloque)
        vals[etiqueta] = numero(m.group(1)) if m else None
    return vals["cortas"], vals["largas"]


def posicion_bcra(fuentes):
    ruta = fuentes / "bcra_posicion_futuros.csv"
    crudo = fuentes / "bcra_planilla_liquidez"
    crudo.mkdir(exist_ok=True)
    previo = pd.read_csv(ruta) if ruta.exists() else pd.DataFrame(columns=["fecha", "cortas", "largas", "neta", "fuente"])
    tenidos = set(previo.fecha.astype(str))
    hoy, filas = date.today(), []
    a, m = PLANILLA_DESDE.year, PLANILLA_DESDE.month
    while (a, m) < (hoy.year, hoy.month):
        fin = date(a + (m == 12), m % 12 + 1, 1) - timedelta(days=1)
        reciente = (hoy - fin).days < 75                # los dos últimos meses se vuelven a leer por si el BCRA corrige
        if fin.isoformat() not in tenidos or reciente:
            url = PLANILLA.format(mm=m, aa=a % 100)
            try:
                r = requests.get(url, timeout=60)
                if r.status_code == 200 and r.content[:4] == b"%PDF":
                    import io, pdfplumber
                    with pdfplumber.open(io.BytesIO(r.content)) as pdf:
                        texto = "\n".join((pg.extract_text() or "") for pg in pdf.pages)
                    (crudo / f"{fin.isoformat()}.txt").write_text(texto, encoding="utf-8")
                    c, l = leer_planilla(texto)
                    filas.append(dict(fecha=fin.isoformat(), cortas=c, largas=l,
                                      neta=None if c is None else round((l or 0) - abs(c), 1), fuente=url))
                    print(f"Planilla {fin}: cortas {c} largas {l}", flush=True)
                else:
                    print(f"Planilla {fin}: sin publicar ({r.status_code})", flush=True)
            except Exception as e:
                print(f"Planilla {fin}: {type(e).__name__} {e}", flush=True)
            time.sleep(0.5)
        m += 1
        if m == 13:
            a, m = a + 1, 1
    df = pd.concat([previo, pd.DataFrame(filas)], ignore_index=True) if filas else previo
    df = df.drop_duplicates("fecha", keep="last").sort_values("fecha")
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

def resumen(fuentes, ia, ev, bcra):
    """Tres bloques: cobertura del mercado (privados entre sí), cobertura del Estado y total."""
    if ia.empty:
        return
    tot = ia.groupby("fecha").agg(futuros_contratos=("interes_abierto", "sum"))
    tot["futuros_total"] = (tot.futuros_contratos / 1000).round(1)          # contrato = US$ 1.000
    # Estado en futuros: posición vendida neta del BCRA, último dato mensual publicado (se arrastra hasta el siguiente)
    b = bcra.dropna(subset=["neta"]).set_index("fecha").neta.sort_index() if not bcra.empty else pd.Series(dtype=float)
    def ultimo_bcra(f):
        previos = b[b.index <= f]
        return (None, None) if previos.empty else (max(-previos.iloc[-1], 0.0) + 0.0, previos.index[-1])
    pares = [ultimo_bcra(f) for f in tot.index]
    tot["futuros_estado"] = [p[0] for p in pares]
    tot["fecha_dato_bcra"] = [p[1] for p in pares]
    tot["futuros_mercado"] = tot.futuros_total - tot.futuros_estado
    inicio_registro = ev.fecha.min().date().isoformat()
    st = stock_linked(ev, [f for f in tot.index if f >= inicio_registro])
    tot["linked_estado"] = [st[f]["linked"] if f in st else None for f in tot.index]
    tot["dual_estado"] = [st[f]["dual"] if f in st else None for f in tot.index]
    tot["linked_a_confirmar"] = [st[f]["linked_a_confirmar"] if f in st else None for f in tot.index]
    tot["cobertura_mercado"] = tot.futuros_mercado
    tot["cobertura_estado"] = tot[["futuros_estado", "linked_estado", "dual_estado"]].sum(axis=1, min_count=3)
    tot["cobertura_total"] = tot.cobertura_mercado + tot.cobertura_estado
    tot.drop(columns="futuros_contratos").reset_index().to_csv(fuentes / "cobertura_cambiaria.csv", index=False)

    u = tot.index.max()
    mes_ant = tot.index[tot.index < u[:7] + "-01"].max()
    pre25 = tot.index[tot.index <= "2025-10-24"].max()       # última rueda antes de las legislativas 2025
    cols = [f for f in (pre25, mes_ant, u) if isinstance(f, str)]
    fmt = lambda v: "–" if v is None or pd.isna(v) else f"{v:,.0f}".replace(",", ".")
    dd = lambda f: f"{f[8:10]}/{f[5:7]}/{f[2:4]}"
    filas = [("**Cobertura del mercado** (futuros entre privados)", "cobertura_mercado"),
             ("**Cobertura del Estado**", "cobertura_estado"),
             ("· Futuros vendidos por el BCRA", "futuros_estado"),
             ("· Dólar linked del Tesoro", "linked_estado"),
             ("· Duales TAMAR/dólar linked", "dual_estado"),
             ("**Cobertura total**", "cobertura_total"),
             ("Interés abierto total de futuros", "futuros_total")]
    md = [f"# Cobertura cambiaria al {' vs '.join(dd(f) for f in cols)} (US$ millones)", "",
          "| Concepto | " + " | ".join(dd(f) for f in cols) + " |", "|---|" + "---|" * len(cols)]
    for nombre, c in filas:
        md.append(f"| {nombre} | " + " | ".join(fmt(tot.loc[f, c]) for f in cols) + " |")
    md += ["", "Criterios:",
           "- Mercado: interés abierto de futuros de dólar en A3 menos la posición vendida del BCRA. Es cobertura que se "
           "dan los privados entre sí; no compromete al Estado.",
           "- Estado, futuros: posición vendida neta del BCRA según la Planilla de Reservas Internacionales y Liquidez en "
           "Moneda Extranjera (sección IV.b, mensual). Se usa el último dato publicado: "
           + ", ".join(f"{dd(f)} → dato al {dd(tot.loc[f, 'fecha_dato_bcra'])}" for f in cols if isinstance(tot.loc[f, "fecha_dato_bcra"], str)) + ".",
           "- Estado, títulos: valor nominal en circulación (US$) de los dólar linked y duales TAMAR/dólar linked del Tesoro, "
           "reconstruido desde el registro de finanzas (desde " + dd(inicio_registro) + "). Todavía no descuenta lo que tiene "
           "el BCRA en cartera: es un techo.",
           "- Total = mercado + Estado. Contrato de futuros = US$ 1.000."]
    if tot.loc[u, "linked_a_confirmar"]:
        md += ["- Hay títulos con circulación a confirmar (sin dato oficial después de la última operación)."]
    ult = ia[ia.fecha == u].sort_values("simbolo_a3")
    md += ["", f"## Futuros por contrato al {dd(u)}", "", "| Contrato | Ajuste | Interés abierto (contratos) | Variación | Tasa implícita |",
           "|---|---|---|---|---|"]
    for _, r in ult.iterrows():
        md.append(f"| {r.contrato} | {r.ajuste} | {int(r.interes_abierto):,} | {int(r.variacion_ia or 0):+,} | {r.tasa_implicita} |".replace(",", "."))
    circ = pd.read_csv(fuentes / "finanzas" / "circulacion.csv")
    circ = circ[circ.clase.isin(CLASES_COBERTURA)]
    md += ["", f"## Dólar linked en circulación al {date.today():%d/%m/%y} (VN US$ millones)", "",
           "| Título | Vence | Circulación | Origen |", "|---|---|---|---|"]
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
    try:
        bcra = posicion_bcra(fuentes)
    except Exception as e:
        print(f"No se pudo leer la planilla del BCRA: {e}")
        ruta = fuentes / "bcra_posicion_futuros.csv"
        bcra = pd.read_csv(ruta) if ruta.exists() else pd.DataFrame()
    resumen(fuentes, ia, ev, bcra)


if __name__ == "__main__":
    main()
