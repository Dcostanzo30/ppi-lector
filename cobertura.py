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
     Al vencimiento la circulación pasa a cero. Datos oficiales extra: el % del VNO en circulación del título de
     origen que informa cada comunicado de conversión, y lo adjudicado a un título nuevo en su primera operación.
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


def porcentajes_conversion(finanzas):
    """doc -> (% del VNO en circulación del título de origen que se rescató, ticker de origen), leído del comunicado."""
    import gzip, html as h
    out = {}
    for f in (finanzas / "comunicados").glob("20*/nodo*.html.gz"):
        t = gzip.open(f, "rt", errors="ignore").read()
        t = h.unescape(re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", t)))
        m = re.search(r"representa el ([\d.,]+)\s*% del VNO en circulaci[óo]n de(?:l| la)? (?:[A-ZÁÉÍÓÚ]+ )*?([A-Z]{1,4}\d[A-Z0-9]{1,4})\b", t)
        if m:
            out[f.name.split(".")[0]] = (float(m.group(1).replace(".", "").replace(",", ".")), m.group(2))
    return out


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
    pct = porcentajes_conversion(finanzas)
    for doc, r in resc.iterrows():
        org = origen_conversion(titulos.get(doc, ""))
        if doc in pct and pct[doc][1]:
            org = org or pct[doc][1]
        if org:
            # el comunicado de la conversión dice qué % del VNO en circulación del título de origen se rescató:
            # eso da la circulación oficial del origen el día de la conversión (antes del rescate)
            if doc in pct and pct[doc][0] and r.vno > 0:
                ev.append(dict(fecha=r.fecha, ticker=org, clase=None, moneda=None, vencimiento=pd.NaT, tipo="ancla",
                               vno=0.0, oficial=round(r.vno / pct[doc][0] * 100, 1), doc=doc))
            ev.append(dict(fecha=r.fecha, ticker=org, clase=None, moneda=None, vencimiento=pd.NaT,
                           tipo="salida", vno=r.vno, oficial=float("nan"), doc=doc))
    # título nuevo: lo adjudicado en su primera operación es toda su circulación (dato oficial)
    nuevos = set(ins[ins.descripcion.astype(str).str.contains(r"[-–]\s*nuev[ao]\b", case=False, regex=True)].doc + "|" +
                 ins[ins.descripcion.astype(str).str.contains(r"[-–]\s*nuev[ao]\b", case=False, regex=True)].ticker)
    for e in ev:
        if e["tipo"] == "entrada" and pd.isna(e["oficial"]) and f"{e['doc']}|{e['ticker']}" in nuevos:
            e["oficial"] = e["vno"]
    # emisiones al BCRA en conversiones posteriores al último dato oficial del título: todavía no se ven en la
    # circulación oficial; entran por el tope (a confirmar) para que la circulación y la cartera del BCRA sean coherentes.
    # Cuando llega un dato oficial posterior, éste manda (y el salto queda en circulacion_control).
    try:
        conv = conversiones_bcra(finanzas)
        for c in conv.itertuples():
            fc = pd.Timestamp(c.fecha)
            del_tk = [e for e in ev if e["ticker"] == c.ticker and e["tipo"] in ("entrada", "ancla")]
            if del_tk and not any(pd.notna(e["oficial"]) and e["fecha"] > fc for e in del_tk):
                ev.append(dict(fecha=fc, ticker=c.ticker, clase=None, moneda=None, vencimiento=pd.Timestamp(c.vencimiento),
                               tipo="entrada", vno=float(c.tope), oficial=float("nan"), doc=c.doc))
    except Exception as ex:
        print(f"Emisiones al BCRA: {type(ex).__name__} {ex}")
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
    orden = {"ancla": -1, "entrada": 0, "salida": 1}
    return ev.assign(o=ev.tipo.map(orden)).sort_values(["fecha", "o"]).drop(columns="o")


def reproducir(ev, hasta):
    """Circulación de cada título al cierre de 'hasta' y control contra cada dato oficial."""
    estado, control = {}, []
    for _, e in ev[ev.fecha <= hasta].iterrows():
        s = estado.setdefault(e.ticker, dict(vno=0.0, origen="a_confirmar", fecha_dato=None, ultimo_oficial=None,
                                             fecha_oficial=None, clase=e.clase, moneda=e.moneda, vencimiento=e.vencimiento))
        if e.tipo == "salida":                       # lo rescatado es un dato oficial: no cambia el origen
            s["vno"] -= float(e.vno or 0)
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


# ---------------------------------------------------------------- 2b. cartera de dólar linked del BCRA (estimada)

# Ancla oficial: Estados Contables del BCRA, Anexo III "Cuadro comparativo de Títulos Públicos" (anual; el BCRA no
# publica el detalle por especie con otra frecuencia). VNO en millones de US$. Agregar una línea por año al publicarse.
ANCLAS_BCRA = [
    ("2025-12-31", "D16E6", 2171.297), ("2025-12-31", "D30A6", 1343.750), ("2025-12-31", "D30E6", 799.887),
    ("2025-12-31", "TZV26", 1456.984),
]
ANCLA_FUENTE = "BCRA, Estados Contables al 31/12/2025, Anexo III (publicados el 14/05/2026)"
MES_NUM = {m: i + 1 for i, m in enumerate(["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto",
                                           "septiembre", "octubre", "noviembre", "diciembre"])}


def conversiones_bcra(finanzas):
    """Ampliaciones de dólar linked para conversiones con el BCRA (resoluciones conjuntas): fecha, ticker, tope."""
    import gzip, html as h
    ops = pd.read_csv(finanzas / "operaciones.csv").set_index("doc")
    filas = []
    for f in sorted((finanzas / "comunicados").glob("20*/norma*.html.gz")):
        doc = f.name.split(".")[0]
        t = gzip.open(f, "rt", errors="ignore").read()
        t = h.unescape(re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", t)))
        if not re.search(r"conversi[óo]n con el Banco Central", t, re.I):
            continue
        for m in re.finditer(r"Dispónese la (?:ampliación de la )?(?:emisión de la |emisión del |)“?(Letra|Bono) del Tesoro "
                             r"Nacional vinculad[oa] al d[óo]lar estadounidense cero cup[óo]n con vencimiento (\d+) de (\w+) "
                             r"de (\d{4})(.{0,900}?)VNO USD ([\d.]+)", t, re.I):
            d, mes, a = int(m.group(2)), MES_NUM.get(m.group(3).lower()), int(m.group(4))
            if not mes:
                continue
            tk = f"D{d:02d}{LETRA_MES[mes - 1]}{a % 10}" if m.group(1).lower() == "letra" else f"TZV{a % 100}"
            fecha = ops.loc[doc, "fecha"] if doc in ops.index else None
            if fecha:
                filas.append(dict(fecha=fecha, doc=doc, ticker=tk, vencimiento=date(a, mes, d).isoformat(),
                                  tope=int(m.group(6).replace(".", "")) / 1e6))
    # tabla común con tesoro_vencimientos.py (ppi--datos, armada a mano desde cada resolución): suma las conversiones
    # que no están entre los comunicados guardados (p. ej. RC 67/2026 del 25/11/26: D15E7 y D29E7). Si el mismo título
    # ya figura por comunicado dentro de los 15 días, manda el comunicado.
    tabla = finanzas / "conversiones_bcra.csv"
    if tabla.exists():
        for r in pd.read_csv(tabla).itertuples():
            if r.moneda != "USD" or not re.fullmatch(r"D\d{2}[A-Z]\d|TZV\d\d", str(r.destino)):
                continue
            ya = [x for x in filas if x["ticker"] == r.destino
                  and abs((pd.Timestamp(x["fecha"]) - pd.Timestamp(r.liquidacion)).days) <= 15]
            if not ya:
                filas.append(dict(fecha=r.liquidacion, doc=r.norma, ticker=r.destino,
                                  vencimiento=VENC_CONOCIDOS.get(r.destino) or vencimiento_ticker(r.destino),
                                  tope=float(r.tope_vno_mill)))
    return pd.DataFrame(filas).drop_duplicates(["doc", "ticker"])


# Parte del exceso de volumen que se atribuye a ventas del BCRA (Domingo, 14/12/2026). Único caso contrastado: D30E6,
# RC 61/2025 del 09/12/2025 (tope USD 1.500 M); el balance al 31/12/2025 da 799,9, o sea ≈700 vendidos contra ≈806 de
# exceso de volumen en BYMA del 12/12 al 30/12 → 0,87. Recalibrar con el balance al 31/12/2026.
FACTOR_VENTA = 0.87


def cartera_bcra(fuentes):
    """Cartera de dólar linked del BCRA por título, día por día, desde el último ancla oficial.
    Entradas: conversiones con el BCRA (monto = salto de la circulación si se ve, si no el tope de la resolución).
    Salidas: ventas estimadas = FACTOR_VENTA × volumen en BYMA por encima de la mediana de las 20 ruedas previas, con
    tope en la tenencia; y vencimientos. También guarda la tenencia sin ventas de cada título (cota: el BCRA no vendió
    nada de ese título; lo que le llegó rolleado desde otros entra con la estimación central) y la tenencia mínima (cota
    física: no pudo vender más que todo el exceso de volumen). Todo "a confirmar" hasta el próximo balance anual."""
    fin = fuentes / "finanzas"
    ruta_vol = fuentes / "dl_secundario.csv"
    if not ruta_vol.exists():
        return pd.DataFrame(), pd.DataFrame()
    vol = pd.read_csv(ruta_vol)
    vol = vol[vol.ticker.str.match(r"^(D\d{2}[A-Z]\d|TZV\d\d|TZVD\d|TMVE\d)$")]
    v = vol.groupby(["fecha", "ticker"]).vn_usd_m.sum().unstack().fillna(0)
    v.index = pd.to_datetime(v.index)
    exceso = (v - v.rolling(20, min_periods=8).median().shift(1)).clip(lower=0).fillna(0)
    ancla_f = max(a[0] for a in ANCLAS_BCRA)
    tenencia = {tk: m for f, tk, m in ANCLAS_BCRA if f == ancla_f}
    vendido = {}                                          # ventas estimadas acumuladas por título (cota sin ventas)
    vend_max = {}                                         # ventas si todo el exceso fue del BCRA (cota física)
    venc = {}
    for tk in tenencia:                                   # vencimiento de los títulos del ancla
        venc[tk] = pd.Timestamp(VENC_CONOCIDOS.get(tk) or vencimiento_ticker(tk))
    conv = conversiones_bcra(fin)
    conv = conv[conv.fecha > ancla_f]
    ctrl = pd.read_csv(fin / "circulacion_control.csv") if (fin / "circulacion_control.csv").exists() else pd.DataFrame()
    entradas = []
    for _, c in conv.iterrows():
        salto = ctrl[(ctrl.ticker == c.ticker) & (ctrl.diferencia > 1) & (ctrl.fecha >= c.fecha)
                     & (pd.to_datetime(ctrl.fecha) <= pd.Timestamp(c.fecha) + pd.Timedelta(days=180))] if not ctrl.empty else ctrl
        monto, origen = (min(float(salto.diferencia.iloc[0]), c.tope), "salto de circulación") if len(salto) else (c.tope, "tope de la resolución")
        entradas.append(dict(fecha=pd.Timestamp(c.fecha), ticker=c.ticker, monto=monto, origen=origen, doc=c.doc))
        venc[c.ticker] = pd.Timestamp(c.vencimiento)
    # canjes del BCRA: la circulación oficial de un título que el BCRA tiene cae sin rescate registrado
    # (el BCRA lo entregó en una conversión por otro dólar linked; p. ej. D30A6 -1.200 el 21/04/26)
    if not ctrl.empty:
        for _, k in ctrl[(ctrl.diferencia < -1) & (ctrl.fecha > ancla_f)
                         & ctrl.ticker.str.match(r"^(D\d{2}[A-Z]\d|TZV\d\d|TZVD\d|TMVE\d)$")].iterrows():
            entradas.append(dict(fecha=pd.Timestamp(k.fecha), ticker=k.ticker, monto=float(k.diferencia),
                                 origen="canje del BCRA (caída de circulación)", doc=k.doc))
    # canjes abiertos del Tesoro (conversiones ofrecidas a todos los tenedores). Criterio propio: el BCRA "siempre va
    # rolleando sus posiciones vía canjes", así que lo que todavía tenga del título de origen el día del canje pasa a
    # los títulos de destino, en proporción a lo adjudicado en cada uno (con tope en lo rescatado del origen).
    canjes_abiertos = []
    try:
        ins = pd.read_csv(fin / "instrumentos.csv")
        ops = pd.read_csv(fin / "operaciones.csv").set_index("doc")
        pct = porcentajes_conversion(fin)
        conv_rows = ins[(ins.tipo_doc == "resultado_conversion") & ins.vno_rescatado.notna() & ins.ticker.notna()]
        for doc, g in conv_rows.groupby("doc"):
            org = origen_conversion(ops.titulo.get(doc, "")) or (pct.get(doc) or (None, None))[1]
            if not org or g.fecha.iloc[0] <= ancla_f:
                continue
            canjes_abiertos.append(dict(fecha=pd.Timestamp(g.fecha.iloc[0]), origen=org, doc=doc,
                                        rescatado=float(g.vno_rescatado.sum()),
                                        destinos={r.ticker: float(r.vno_rescatado) for r in g.itertuples()},
                                        vencs={r.ticker: r.vencimiento for r in g.itertuples()}))
    except Exception as e:
        print(f"Canjes abiertos: {type(e).__name__} {e}")
    rolleos = []
    E = pd.DataFrame(entradas)
    diario, pend = [], list(E.itertuples()) if len(E) else []
    for f in v.index[v.index > pd.Timestamp(ancla_f)]:
        for e in [e for e in pend if e.fecha <= f]:
            if e.monto >= 0:
                tenencia[e.ticker] = tenencia.get(e.ticker, 0.0) + e.monto
            elif e.ticker in tenencia:
                tenencia[e.ticker] = max(tenencia[e.ticker] + e.monto, 0.0)
            pend.remove(e)
        for c in [c for c in canjes_abiertos if c["fecha"] <= f]:
            tiene = tenencia.get(c["origen"], 0.0)
            if tiene > 0:
                pasa = min(tiene, c["rescatado"])
                tenencia[c["origen"]] = tiene - pasa
                for tk, r in c["destinos"].items():
                    parte = pasa * r / c["rescatado"]
                    tenencia[tk] = tenencia.get(tk, 0.0) + parte
                    venc.setdefault(tk, pd.Timestamp(c["vencs"][tk]))
                    rolleos.append(dict(fecha=c["fecha"].date(), ticker=tk, monto=round(parte, 1),
                                        origen=f"canje abierto desde {c['origen']} (criterio: el BCRA rollea)", doc=c["doc"]))
            canjes_abiertos.remove(c)
        for tk in list(tenencia):
            if f > venc[tk]:
                tenencia[tk] = vendido[tk] = vend_max[tk] = 0.0
                continue
            venta = min(tenencia[tk], FACTOR_VENTA * exceso.at[f, tk]) if tk in exceso.columns else 0.0
            tenencia[tk] -= venta
            vendido[tk] = vendido.get(tk, 0.0) + venta
            bruta_tk = tenencia[tk] + vendido[tk]           # lo que tendría sin vender nada
            vend_max[tk] = min(bruta_tk, vend_max.get(tk, 0.0) + (exceso.at[f, tk] if tk in exceso.columns else 0.0))
            diario.append(dict(fecha=f.date().isoformat(), ticker=tk, venta_estimada=round(venta, 1), tenencia=round(tenencia[tk], 1),
                               tenencia_sin_ventas=round(tenencia[tk] + vendido.get(tk, 0.0), 1),
                               tenencia_min=round(tenencia[tk] + vendido[tk] - vend_max[tk], 1)))
    D = pd.DataFrame(diario)
    D.to_csv(fuentes / "bcra_cartera_dl.csv", index=False)
    if rolleos:
        E = pd.concat([E, pd.DataFrame(rolleos).assign(fecha=lambda x: pd.to_datetime(x.fecha))], ignore_index=True)
    if len(E):
        E.assign(fecha=E.fecha.dt.date).to_csv(fuentes / "bcra_cartera_dl_entradas.csv", index=False)
    return D, E


VENC_CONOCIDOS = {"TZV26": "2026-06-30"}


def vencimiento_ticker(tk):
    m = re.fullmatch(r"D(\d{2})([A-Z])(\d)", tk)
    return date(2020 + int(m.group(3)), LETRA_MES.index(m.group(2)) + 1, int(m.group(1))).isoformat() if m else "2099-12-31"


# ---------------------------------------------------------------- 3. resumen

def resumen(fuentes, ia, ev, bcra, cartera=None):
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
    # cartera del BCRA (estimada): no es cobertura para el mercado; se descuenta de los dólar linked en circulación
    tot["linked_cartera_bcra"] = None
    if cartera is not None and len(cartera):
        h = cartera.groupby("fecha").tenencia.sum()
        tot["linked_cartera_bcra"] = [h[h.index <= f].iloc[-1] if (h.index <= f).any() else None for f in tot.index]
        tot["linked_estado"] = tot.linked_estado - tot.linked_cartera_bcra.fillna(0).where(tot.linked_estado.notna())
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
             ("· Dólar linked del Tesoro en manos privadas", "linked_estado"),
             ("  (cartera del BCRA estimada, descontada)", "linked_cartera_bcra"),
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
           "reconstruido desde el registro de finanzas (desde " + dd(inicio_registro) + "), menos la cartera estimada del BCRA.",
           "- Cartera del BCRA (a confirmar): parte del " + ANCLA_FUENTE + "; suma las conversiones con el BCRA (resoluciones "
           "conjuntas: monto real cuando se ve el salto de la circulación, si no el tope) y resta las ventas estimadas en BYMA "
           "(volumen por encima de la mediana de 20 ruedas) y los vencimientos. Criterio propio para lo que no se publica: en "
           "cada canje abierto del Tesoro, lo que el BCRA todavía tenga del título de origen pasa a los de destino (el BCRA "
           "rollea sus posiciones vía canjes); los canjes bilaterales con el BCRA se ven como caídas de la circulación "
           "oficial. Se recalibra con cada balance anual. "
           "Detalle en bcra_cartera_dl.csv y bcra_cartera_dl_entradas.csv.",
           "- No se descuentan otras tenencias públicas: FGS-ANSES (dólar linked ≈ 0,8% de su cartera según la prensa, sin "
           "detalle por especie) ni Banco Nación (su Anexo A al 30/06/26 no muestra dólar linked entre las especies abiertas).",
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
    try:
        cartera, _ = cartera_bcra(fuentes)
    except Exception as e:
        print(f"No se pudo estimar la cartera del BCRA: {type(e).__name__} {e}")
        cartera = None
    resumen(fuentes, ia, ev, bcra, cartera)


if __name__ == "__main__":
    main()
