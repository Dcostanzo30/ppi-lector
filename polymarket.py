"""Probabilidad implícita del mercado de apuestas Polymarket "Argentina Presidential Election Winner" (elección del
24/10/2027), para el reloj electoral del Semanal (pedido de Domingo, 14/12/2026).

Uso: python polymarket.py RUTA_FUENTES   → agrega la foto del día a fuentes/polymarket_argentina.csv
Solo lee la API pública de Polymarket (gamma-api.polymarket.com), sin claves. Es una APUESTA: plataforma prohibida en la
Argentina, con poco volumen; se muestra como termómetro, con esa advertencia, nunca como dato de mercado financiero.
"""
import csv, json, sys
from datetime import date
from pathlib import Path

import requests

SLUG = "argentina-presidential-election-winner"
URL = "https://gamma-api.polymarket.com/events"


def main():
    fuentes = Path(sys.argv[1]); arch = fuentes / "polymarket_argentina.csv"
    r = requests.get(URL, params={"slug": SLUG}, timeout=30, headers={"User-Agent": "Mozilla/5.0"})
    r.raise_for_status()
    ev = r.json()
    ev = ev[0] if isinstance(ev, list) else ev
    hoy = date.today().isoformat()
    filas = []
    for m in ev.get("markets", []):
        if m.get("closed"): continue
        nombre = m.get("groupItemTitle") or m.get("question", "")
        try:
            precios = json.loads(m.get("outcomePrices") or "[]"); prob = float(precios[0])
        except Exception:
            continue
        filas.append(dict(fecha=hoy, candidato=nombre, probabilidad=round(prob, 4),
                          volumen_usd=round(float(m.get("volume") or 0)), liquidez_usd=round(float(m.get("liquidity") or 0)),
                          volumen_evento_usd=round(float(ev.get("volume") or 0)), fuente=f"polymarket.com/event/{SLUG}"))
    if not filas:
        print("Polymarket: sin mercados abiertos"); return
    viejas = []
    if arch.exists():
        viejas = [x for x in csv.DictReader(open(arch, encoding="utf-8")) if x["fecha"] != hoy]
    with open(arch, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=list(filas[0])); w.writeheader(); w.writerows(viejas + filas)
    top = sorted(filas, key=lambda x: -x["probabilidad"])[:3]
    print("Polymarket:", ", ".join(f"{x['candidato']} {x['probabilidad']:.0%}" for x in top), f"(volumen total US$ {filas[0]['volumen_evento_usd']:,})")


if __name__ == "__main__":
    main()
