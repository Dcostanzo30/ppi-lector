"""Foto por minuto de todos los activos (libro y operaciones), una por rueda, desde la cinta. Es la memoria del predictor por activo.
python predictor_base.py CARPETA_CINTAS CARPETA_BASE FECHA [FECHA ...]"""
import glob, gzip, heapq, json, sys
import numpy as np
from predictor_nucleo import Estado, FIN
TIPOS = ("ACCIONES", "BONOS", "LETRAS", "CEDEARS")


def leer(p):
    with gzip.open(p, "rt", errors="ignore") as f:
        try:
            for l in f:
                if '"A-24HS"' not in l: continue
                try: yield int(l[11:13]) * 3600 + int(l[14:16]) * 60 + float(l[17:23]), l
                except ValueError: continue
        except (EOFError, OSError): return               # parte cortada: se usa lo que hay


def armar(cintas, d, paso=60):
    es, tipo = Estado(paso), {}
    for seg, l in heapq.merge(*[leer(p) for p in sorted(glob.glob(f"{cintas}/{d}/parte_*.txt.gz"))], key=lambda x: x[0]):
        if seg > FIN + 30: break
        try: m = json.loads(l.split("\t", 1)[1])
        except Exception: continue
        if not isinstance(m, dict): continue
        ty, tk = str(m.get("Type", "")).upper(), str(m.get("Ticker"))
        if ty not in TIPOS: continue
        es.avanzar(seg - 1e-6); tipo[tk] = ty; es.mensaje(tk, m, seg)
    es.avanzar(FIN); tks = sorted(es.g)
    if not tks: return None
    return dict(tk=np.array(tks), tipo=np.array([tipo[t] for t in tks]), g=np.array([es.g[t] for t in tks], dtype=np.float32), teo=np.array([es.teo.get(t) or np.nan for t in tks], float))


if __name__ == "__main__":
    for d in sys.argv[3:]:
        r = armar(sys.argv[1], d)
        if r is None: print(d, "sin datos: no se arma"); continue
        np.savez_compressed(f"{sys.argv[2]}/{d}.npz", **r); print(d, len(r["tk"]), "activos")
