"""Rollover oficial de las licitaciones del Tesoro, leído de la prensa (Google News RSS).

Para cada licitación de ppi--datos/fuentes/finanzas/rollover.csv ya liquidada (últimos 120 días) que no tenga fila en
rollover_oficial.csv, busca las notas del resultado y lee "rollover de X%" y "adjudicó $ Y billones" en el título y la
bajada. Solo acepta un dato si dos fuentes distintas coinciden (rollover ±0,05 puntos; adjudicado ±0,01 billones).
Lo que agrega va con nota "automático" y las dos fuentes. Nunca reemplaza filas existentes ni estima nada.

Uso: python3 rollover_oficial_prensa.py RUTA_PPI--DATOS [--probar AAAA-MM-DD]   (--probar: no escribe, muestra lo leído)
Pedido de Domingo del 15/12/2026 ("vida propia" del modelo de vencimientos).
"""
import csv
import html
import re
import sys
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import date, timedelta
from pathlib import Path

PCT = re.compile(r"(?:rollover|renov\w*|refinanci\w*)[^%]{0,60}?(\d{2,3}(?:[.,]\d{1,2})?)\s?%", re.I)
PCT2 = re.compile(r"(\d{2,3}(?:[.,]\d{1,2})?)\s?%[^.]{0,40}?(?:rollover|de los vencimientos|de renovaci)", re.I)
ADJ = re.compile(r"(?:adjudic\w*|captó|captar\w*|colocó|consiguió|obtuvo)[^.]{0,50}?\$\s?(\d{1,2}(?:[.,]\d{1,3})?)\s?(?:billones|bn)", re.I)


def num(t):
    return float(t.replace(".", "").replace(",", ".")) if t.count(",") == 1 else float(t.replace(",", "."))


def noticias(lic):
    d = date.fromisoformat(lic)
    q = f'licitación Tesoro rollover after:{d - timedelta(days=1)} before:{d + timedelta(days=4)}'
    url = "https://news.google.com/rss/search?" + urllib.parse.urlencode({"q": q, "hl": "es-419", "gl": "AR", "ceid": "AR:es-419"})
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    raiz = ET.fromstring(urllib.request.urlopen(req, timeout=40).read())
    for it in raiz.iter("item"):
        titulo = it.findtext("title") or ""
        bajada = re.sub(r"<[^>]+>", " ", html.unescape(it.findtext("description") or ""))
        fuente = (it.find("source").text if it.find("source") is not None else "") or titulo.rsplit(" - ", 1)[-1]
        yield fuente.strip(), f"{titulo} {bajada}", it.findtext("link") or ""


def leer(lic):
    pcts, adjs = {}, {}
    for fuente, texto, link in noticias(lic):
        m = PCT.search(texto) or PCT2.search(texto)
        if m:
            v = num(m.group(1))
            if 30 <= v <= 300: pcts.setdefault(fuente, v)
        a = ADJ.search(texto)
        if a:
            v = num(a.group(1))
            if 0.1 <= v <= 60: adjs.setdefault(fuente, v)
    return pcts, adjs


def coincide(valores, tol):
    """Primer valor confirmado por dos fuentes distintas, con esas dos fuentes; None si no hay."""
    it = list(valores.items())
    for i, (f1, v1) in enumerate(it):
        for f2, v2 in it[i + 1:]:
            if f1 != f2 and abs(v1 - v2) <= tol:   # de los dos, el más preciso (91,28 antes que 91,3)
                v = max((v1, v2), key=lambda x: len(f"{x:.4f}".rstrip("0")))
                return v, f"{f1} + {f2}"
    return None, ""


def main():
    datos = Path(sys.argv[1]); FIN = datos / "fuentes" / "finanzas"
    probar = sys.argv[sys.argv.index("--probar") + 1] if "--probar" in sys.argv else None
    of = FIN / "rollover_oficial.csv"
    hechas = {r["licitacion"] for r in csv.DictReader(open(of, encoding="utf-8"))}
    hoy = date.today()
    if probar:
        pend = [probar]
    else:
        pend = sorted({r["licitacion"] for r in csv.DictReader(open(FIN / "rollover.csv", encoding="utf-8"))
                       if r["licitacion"] not in hechas and r.get("liquidacion", "9") <= hoy.isoformat()
                       and r["licitacion"] >= (hoy - timedelta(days=120)).isoformat()})
    nuevas = []
    for lic in pend:
        try:
            pcts, adjs = leer(lic)
        except Exception as e:
            print(f"{lic}: no se pudo leer Google News ({type(e).__name__})"); continue
        p, fp = coincide(pcts, 0.05); a, fa = coincide(adjs, 0.01)
        print(f"{lic}: rollover leído {pcts or '-'}; adjudicado leído {adjs or '-'} -> rollover {p if p else 's/d'}, adjudicado {a if a else 's/d'}")
        if p and not probar:
            nuevas.append({"licitacion": lic, "rollover_oficial_pct": p, "adjudicado_oficial_billones": a if a else "",
                           "nota": "automático (rollover_oficial_prensa.py)" + ("" if a else "; adjudicado sin dos fuentes coincidentes"),
                           "fuente": fp + (f"; adjudicado: {fa}" if a and fa != fp else "")})
    if nuevas:
        filas = list(csv.DictReader(open(of, encoding="utf-8"))) + nuevas
        filas.sort(key=lambda r: r["licitacion"])
        with open(of, "w", newline="", encoding="utf-8") as fh:
            w = csv.DictWriter(fh, fieldnames=["licitacion", "rollover_oficial_pct", "adjudicado_oficial_billones", "nota", "fuente"])
            w.writeheader(); w.writerows(filas)
    print(f"rollover_oficial_prensa: {len(pend)} pendientes, {len(nuevas)} agregadas")


if __name__ == "__main__":
    main()
