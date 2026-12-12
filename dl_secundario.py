"""Mercado secundario de los títulos dólar linked (y duales TAMAR/dólar linked), rueda por rueda.

Acordado con Domingo el 12/12/2026: sirve para estimar las ventas del BCRA de dólar linked en el secundario
(volumen anormal, sobre todo en los días de fixing) y así descontar su cartera del bloque "Estado" de COBERTURA.md.

Uso:  python dl_secundario.py RUTA_FUENTES     (carpeta fuentes/ de ppi--datos)

Fuentes, sin consultas nuevas a BYMA ni a PPI:
  - Historia BYMA 02/01/2023–06/11/2026 (captura única en Hugging Face, domingo27/cinta-byma; necesita HF_TOKEN).
    Solo se lee la primera vez, cuando todavía no existe fuentes/dl_secundario.csv.
  - Desde el 07/11/2026, las capturas diarias de mercado_total/ de este repositorio.
Salida: fuentes/dl_secundario.csv  (fecha, ticker, plazo, precio, monto_pesos, vn_usd_m, fuente)
  vn_usd_m = monto en pesos / precio × 100 / 1e6: valor nominal operado en millones de US$ (el precio es por 100 VN).
"""
import gzip, os, re, sys
from pathlib import Path

import pandas as pd

PATRON = re.compile(r"^(D\d{2}[A-Z]\d|TZV\w{2,3}|TZVD\d|TMVE\d|TV\d{2}|T2V\d|TDE\d{2}|TDJ\d{2}|TDA\d{2}|TDG\d{2}|TDN\d{2}|TDF\d{2})$")
HF_REPO = "domingo27/cinta-byma"
HF_ARCHIVO = "historico/byma_titulos_publicos/historico_2023-01-02_2026-11-06.csv.gz"


def columna(df, *opciones):
    low = {c.lower(): c for c in df.columns}
    for o in opciones:
        for k, c in low.items():
            if o in k:
                return c
    return None


def desde_hf():
    from huggingface_hub import hf_hub_download
    ruta = hf_hub_download(HF_REPO, HF_ARCHIVO, repo_type="dataset", token=os.environ.get("HF_TOKEN"))
    df = pd.read_csv(ruta, low_memory=False)
    print("Columnas de la historia BYMA:", list(df.columns), flush=True)
    tk = columna(df, "ticker", "especie", "simbolo", "símbolo")
    fe = columna(df, "fecha", "date")
    pr = columna(df, "cierre", "close", "price", "último", "ultimo")
    mo = columna(df, "monto", "volumen", "volume", "efectivo")
    pl = columna(df, "plazo", "settlement")
    df = df[df[tk].astype(str).str.upper().str.match(PATRON)]
    out = pd.DataFrame(dict(fecha=pd.to_datetime(df[fe], errors="coerce").dt.date.astype(str), ticker=df[tk].str.upper(),
                            plazo=df[pl] if pl else "P. E.", precio=pd.to_numeric(df[pr], errors="coerce"),
                            monto_pesos=pd.to_numeric(df[mo], errors="coerce"), fuente="BYMA historia"))
    return out


def desde_mercado_total(despues_de):
    filas = []
    for f in sorted(Path("mercado_total").glob("20??-??-??.csv")):
        if f.stem <= despues_de:
            continue
        df = pd.read_csv(f, low_memory=False)
        df = df[df.ticker.astype(str).str.match(PATRON)]
        for _, r in df.iterrows():
            filas.append(dict(fecha=f.stem, ticker=r.ticker, plazo=r.plazo, precio=r.price, monto_pesos=r.volume,
                              fuente="mercado_total (PPI)"))
    return pd.DataFrame(filas)


def main():
    fuentes = Path(sys.argv[1] if len(sys.argv) > 1 else "fuentes")
    ruta = fuentes / "dl_secundario.csv"
    if ruta.exists():
        base = pd.read_csv(ruta)
    else:
        base = desde_hf()
    ultimo = base.fecha.max() if not base.empty else "2000-01-01"
    nuevo = desde_mercado_total(min(ultimo, "2026-11-06") if not ruta.exists() else ultimo)
    df = pd.concat([base, nuevo], ignore_index=True)
    df["vn_usd_m"] = (df.monto_pesos / df.precio * 100 / 1e6).where(df.precio > 0).round(3)
    df = df.drop_duplicates(["fecha", "ticker", "plazo"], keep="last").sort_values(["fecha", "ticker", "plazo"])
    df.to_csv(ruta, index=False)
    print(f"dl_secundario.csv: {len(df)} filas, {df.ticker.nunique()} títulos, {df.fecha.min()} a {df.fecha.max()}")
    print(df.groupby("ticker").fecha.agg(["min", "max", "count"]).to_string())


if __name__ == "__main__":
    main()
