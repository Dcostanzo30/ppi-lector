"""Guarda en series que no se pisan los archivos diarios de A3/MAE que mae.py reescribe cada día.

  estudios/mae/forex_hoy.csv            -> estudios/mae/forex_historico.csv            (pedido de Domingo 15/12/2026)
  estudios/mae/ddf_hoy.csv              -> estudios/mae/ddf_historico.csv              (derivados: futuros por contrato)
  estudios/mae/volumen_categoria.csv    -> estudios/mae/volumen_categoria_historico.csv

Agrega las filas del día a la serie; si ya hay filas de esa misma fecha de consulta, las reemplaza (la última lectura
del día manda). Uso: python3 forex_historico.py [NOMBRE=archivo_viejo.csv ...]  (NOMBRE: forex, ddf o volumen_categoria;
sirve para cargar lecturas viejas, en el orden dado, cada una reemplaza su fecha).
"""
import csv
import sys
from pathlib import Path

M = Path("estudios/mae")
SERIES = {"forex": (M / "forex_hoy.csv", M / "forex_historico.csv"),
          "ddf": (M / "ddf_hoy.csv", M / "ddf_historico.csv"),
          "volumen_categoria": (M / "volumen_categoria.csv", M / "volumen_categoria_historico.csv")}


def leer(p):
    with open(p, encoding="utf-8", newline="") as fh:
        return [{k: (v or "").strip() for k, v in r.items()} for r in csv.DictReader(fh)]


def acumular(nombre, extras):
    hoy, hist = SERIES[nombre]
    filas = leer(hist) if hist.exists() else []
    campos = list(filas[0].keys()) if filas else None
    for p in [*extras, hoy]:
        p = Path(p)
        if not p.exists() or p.stat().st_size == 0:
            continue
        nuevas = [r for r in leer(p) if r.get("consulta")]
        if not nuevas:
            continue
        campos = campos or list(nuevas[0].keys())
        fechas = {r["consulta"] for r in nuevas}
        filas = [r for r in filas if r.get("consulta") not in fechas] + nuevas
    if not filas:
        print(f"{nombre}: sin datos"); return
    filas.sort(key=lambda r: (r["consulta"], *(r.get(k, "") for k in ("ticker", "nombre", "segmento", "plazo"))))
    with open(hist, "w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=campos, extrasaction="ignore"); w.writeheader(); w.writerows(filas)
    dias = sorted({r["consulta"] for r in filas})
    print(f"{hist.name}: {len(filas)} filas, {len(dias)} días ({dias[0]} a {dias[-1]})")


def main():
    extras = {k: [] for k in SERIES}
    for a in sys.argv[1:]:
        n, _, p = a.partition("=")
        extras[n].append(p)
    for n in SERIES:
        try:
            acumular(n, extras[n])
        except Exception as e:  # una serie que falla no frena a las otras
            print(f"::warning::{n}: {type(e).__name__}: {e}")


if __name__ == "__main__":
    main()
