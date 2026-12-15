"""Guarda en una serie que no se pisa el forex diario de A3/MAE (estudios/mae/forex_hoy.csv se reescribe cada día).

Agrega las filas de forex_hoy.csv a estudios/mae/forex_historico.csv; si ya hay filas de esa misma fecha de consulta, las
reemplaza (la última lectura del día manda). Sirve para medir las compras del BCRA como parte del volumen del mercado
de cambios (pedido de Domingo del 15/12/2026). Uso: python3 forex_historico.py [archivos_extra.csv ...]
(los extra sirven para cargar lecturas viejas; se procesan en el orden dado, cada uno reemplaza su fecha).
"""
import csv
import sys
from pathlib import Path

HOY = Path("estudios/mae/forex_hoy.csv")
HIST = Path("estudios/mae/forex_historico.csv")


def leer(p):
    with open(p, encoding="utf-8", newline="") as fh:
        return [{k: (v or "").strip() for k, v in r.items()} for r in csv.DictReader(fh)]


def main():
    filas = leer(HIST) if HIST.exists() else []
    campos = list(filas[0].keys()) if filas else None
    for p in [*sys.argv[1:], HOY]:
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
        print("forex_historico: sin datos"); return
    filas.sort(key=lambda r: (r["consulta"], r.get("ticker", ""), r.get("segmento", ""), r.get("plazo", "")))
    with open(HIST, "w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=campos, extrasaction="ignore"); w.writeheader(); w.writerows(filas)
    dias = sorted({r["consulta"] for r in filas})
    print(f"forex_historico: {len(filas)} filas, {len(dias)} días ({dias[0]} a {dias[-1]})")


if __name__ == "__main__":
    main()
