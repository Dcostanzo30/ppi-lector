"""Mercado secundario de los títulos del Tesoro en pesos (LECAP, BONCAP, CER, TAMAR y duales), rueda por rueda.

Acordado con Domingo el 15/12/2026: sirve para comparar la tasa de corte de cada licitación con la tasa del mismo título
en el secundario la rueda anterior (¿el corte es el dato de política monetaria del día?). Copia de dl_secundario.py con
otro patrón de títulos.

Uso:  python pesos_secundario.py RUTA_FUENTES     (carpeta fuentes/ de ppi--datos)

Fuentes, sin consultas nuevas a BYMA ni a PPI:
  - Historia BYMA 02/01/2023–06/11/2026 (captura única en Hugging Face, domingo27/cinta-byma; necesita HF_TOKEN).
    Solo se lee la primera vez, cuando todavía no existe fuentes/pesos_secundario.csv.
  - Desde el 07/11/2026, las capturas diarias de mercado_total/ de este repositorio.
Salida: fuentes/pesos_secundario.csv  (fecha, ticker, plazo, precio, monto_pesos, fuente); precio por 100 VN.
"""
import gzip, os, re, sys
from pathlib import Path

import pandas as pd

PATRON = re.compile(r"^(S\d{2}[A-Z]\d|T\d{2}[A-Z]\d|X\d{2}[A-Z]\d|TZX\w{2,3}|M\d{2}[A-Z]\d|TT[A-Z]\d{2})$")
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
    ruta = fuentes / "pesos_secundario.csv"
    if ruta.exists():
        base = pd.read_csv(ruta)
    else:
        base = desde_hf()
    ultimo = base.fecha.max() if not base.empty else "2000-01-01"
    nuevo = desde_mercado_total(min(ultimo, "2026-11-06") if not ruta.exists() else ultimo)
    df = pd.concat([base, nuevo], ignore_index=True)
    df = df.drop_duplicates(["fecha", "ticker", "plazo"], keep="last").sort_values(["fecha", "ticker", "plazo"])
    df.to_csv(ruta, index=False)
    print(f"pesos_secundario.csv: {len(df)} filas, {df.ticker.nunique()} títulos, {df.fecha.min()} a {df.fecha.max()}")
    print(df.groupby("ticker").fecha.agg(["min", "max", "count"]).to_string())


if __name__ == "__main__":
    main()
