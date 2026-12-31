"""Entrenamiento nocturno del predictor por activo (31/12/2026, pedido de Domingo). Un modelo por activo.

Cada activo tiene su propio modelo. Empieza apoyado en su grupo (panel líder, panel general, bonos, letras, CEDEAR) y se
independiza a medida que junta ruedas: sus coeficientes parten de los del grupo y se alejan solo lo que sus propios datos justifican.
Cada noche: 1) evalúa lo que el modelo de ayer proyectó para la rueda de hoy (dato que no vio); 2) corrige el ancho de cada activo
con ese error; 3) vuelve a entrenar con la rueda nueva incluida.

Uso:  python predictor_entrenar.py BASE SALIDA [--desde AAAA-MM-DD]
  BASE    carpeta con las fotos por minuto (AAAA-MM-DD.npz, las arma predictor_base.py)
  SALIDA  carpeta con modelos.json.gz (el que lee el vivo), registro.csv (evaluaciones) y calibracion.json
"""
import csv, gzip, json, math, os, sys, warnings
from collections import defaultdict
from multiprocessing import Pool
from pathlib import Path
import numpy as np
from scipy import optimize as O, stats as S
import predictor_nucleo as N
warnings.filterwarnings("ignore")
LIDER = set("ALUA BBAR BMA BYMA CEPU COME CRES ECOG EDN GGAL IRSA LOMA METR PAMP SUPV TECO2 TGNO4 TGSU2 TRAN TXAR VALO YPFD".split())
FAM = {"Normal": S.norm, "t de Student": S.t, "Laplace": S.laplace, "Logística": S.logistic, "Cauchy": S.cauchy,
       "Error generalizada": S.gennorm, "Johnson SU": S.johnsonsu, "Normal inversa gaussiana": S.norminvgauss}
PROB = (.005, .1, .5, .9, .995)
T0 = (1, 2, 3, 5, 7, 10, 13)
T1 = tuple(sorted({*range(15, N.MIN - 4, 10), *(c - k for c in (390, N.MIN) for k in (5, 6, 7, 8, 10, 12, 14, 17, 20))}))   # más casos cerca del cierre (17:00 y 18:00)
MAXR = 60                      # ruedas que mira hacia atrás
GR = np.linspace(-25, 25, 2001)


def leer(base, dias):
    """{activo: {fecha: fotos}} y grupo de cada activo. Bajo 17:00 (cinta corta) las fotos que faltan quedan vacías."""
    A, G, TEO = defaultdict(dict), {}, {}
    for d in dias:
        z = np.load(f"{base}/{d}.npz")
        g = z["g"]; p = (g.shape[2] - 1) // N.MIN
        for i, (tk, ty) in enumerate(zip(z["tk"], z["tipo"])):
            gr = N.grupo(str(ty), str(tk), LIDER)
            if gr is None: continue
            A[str(tk)][d] = g[i, :, ::p].astype(float); G[str(tk)] = gr; TEO[str(tk), d] = float(z["teo"][i])
    return A, G, TEO


def cierre(d, g):
    """Minuto de cierre: bonos y letras 17:00; acciones y CEDEAR 18:00 desde el 02/11/2026 (antes 17:00)."""
    return 390 if g in ("bonos", "letras") or d < "2026-11-02" else N.MIN


def largo(a):
    """Último minuto con mercado grabado en la rueda (la cinta anterior al 16/11/2026 termina a las 17:00)."""
    k = np.flatnonzero(~np.isnan(a[0])); return int(k[-1]) if len(k) else 0


def estado_diario(A, G, dias):
    """Por activo: movimiento diario típico, cierre anterior y perfil de actividad ANTES de cada rueda (y para la próxima: clave None)."""
    fin = {d: max((largo(A[t][d]) for t in A if d in A[t]), default=0) for d in dias}
    crudo = defaultdict(list); E = {}
    for tk in A:
        for d in sorted(A[tk]):
            a = A[tk][d]; n = a[4]; u = largo(a)
            if u > 60 and np.nanmax(n) >= 20:
                x = np.interp(np.arange(N.MIN + 1), np.flatnonzero(~np.isnan(n)), n[~np.isnan(n)]); f = fin[d]
                esc = x[f] if f >= cierre(d, G[tk]) - 5 else x[f] / .87     # cinta cortada a las 17:00 con mercado hasta las 18:00
                crudo[tk].append((d, np.minimum(x / max(esc, 1), 1.0)))
    pg = {g: np.mean([p for tk in crudo if G[tk] == g for _, p in crudo[tk]] or [np.linspace(0, 1, N.MIN + 1)], axis=0) for g in set(G.values())}
    vg = {}
    for g in set(G.values()):
        r = []
        for tk in A:
            if G[tk] != g: continue
            c = [N.ult(A[tk][d][0], largo(A[tk][d])) for d in sorted(A[tk])]; r += [abs(x) for x in np.diff(c) if x == x and abs(x) < 2500]
        vg[g] = max(np.median(r) * 1.25, 3.0) if len(r) > 5 else 100.0
    for tk in A:
        v2, w, ca, da = vg[G[tk]] ** 2 * 5, 5.0, np.nan, None; pr = dict(crudo[tk])
        hist = []
        for d in sorted(A[tk]) + [None]:
            p = (np.sum(hist[-8:], axis=0) + 3 * pg[G[tk]]) / (len(hist[-8:]) + 3)
            E[tk, d] = (max(math.sqrt(v2 / w), 1.0), ca, p, da)
            if d is None: break
            c = N.ult(A[tk][d][0], largo(A[tk][d]))
            if c == c:
                if ca == ca and abs(c - ca) < 2500: v2 = v2 * .966 + (c - ca) ** 2; w = w * .966 + 1
                ca, da = c, d
            if d in pr: hist.append(pr[d])
    return E


def tabla(tk, dd, E, g, plazos=N.PLAZOS):
    """Casos de un activo: {(fase, plazo): [(fecha, minuto, vector ancho, vector centro, movimiento real)]}."""
    T = defaultdict(list)
    for d in sorted(dd):
        a = dd[d]; vd, ca, per, _ = E[tk, d]; fin = min(largo(a), cierre(d, g))
        for t in T0 + T1:
            if t >= fin - 4: break
            r = N.rasgos(a, t, vd, ca, per)
            if r is None: continue
            fase, r = r
            for h in plazos:
                hh = fin - t if h == 999 else h
                if hh < 5 or t + hh > fin or (h == 999 and fin < cierre(d, g) - 15): continue
                y = N.ult(a[0], t + hh)
                if y != y: continue
                vx, vc = N.vectores(fase, r, hh, t, per)
                T[fase, h].append((d, t, vx, vc, y - a[0][t]))
    return T


def _nll(p, X, C, y, w, p0, lam):
    n = X.shape[1]; ls = (p[0] + X @ p[2:2 + n]).clip(-3, 9); s = np.exp(ls); e = math.exp(min(max(p[1], -5), 4)); g = 2.1 + e
    u = y / s - C @ p[2 + n:]; q = 1 + u * u / g; du = (g + 1) * u / g / q; dl = 1 - du * y / s
    lp = lambda g: S.t.logpdf(u, g).sum()
    f = w * (-lp(g) + ls.sum()) + (lam * (p - p0) ** 2).sum()
    G = np.empty_like(p); G[0] = w * dl.sum(); G[2:2 + n] = w * (X.T @ dl); G[2 + n:] = -w * (C.T @ du); G[1] = w * (lp(g - 1e-3) - lp(g + 1e-3)) / 2e-3 * e
    return f, G + 2 * lam * (p - p0)


def ajustar(X, C, y, w, p0, lam):
    return O.minimize(_nll, p0, args=(X, C, y, w, p0, lam), jac=True, method="L-BFGS-B", options={"maxiter": 120}).x


def aplicar(p, X, C):
    n = X.shape[1]; s = np.exp((p[0] + X @ p[2:2 + n]).clip(-3, 9)); return s, C @ p[2 + n:]


def _cuantiles(F, p0):
    """Cuantiles de la mezcla con una probabilidad p0 de que el precio quede igual (movimiento 0)."""
    return np.interp(PROB, p0 * (GR >= 0) + (1 - p0) * F, GR)


def _grupo(a):
    """Entrena un grupo, una fase y un plazo: el modelo del grupo y el de cada uno de sus activos."""
    (g, fase, h), casos = a; rg = np.random.default_rng(7)
    tks = sorted(casos); tam = [len(casos[t]) for t in tks]
    if sum(tam) < 400: return None
    X = np.array([c[2] for t in tks for c in casos[t]]); C = np.array([c[3] for t in tks for c in casos[t]]); y = np.array([c[4] for t in tks for c in casos[t]])
    D = np.array([c[0] for t in tks for c in casos[t]]); I = np.repeat(np.arange(len(tks)), tam)
    cero = np.abs(y) < 1e-6              # veces que el precio queda igual: van aparte y las familias se ajustan a los movimientos
    if (~cero).sum() < 400: return None
    pc = cero.mean()
    mx, sx, mc, sc = X.mean(0), X.std(0) + 1e-6, C.mean(0), C.std(0) + 1e-6; Z = ((X - mx) / sx).clip(-5, 5); W = ((C - mc) / sc).clip(-4, 4); W -= 0
    n, nc = Z.shape[1], W.shape[1]; mv = np.flatnonzero(~cero); j = rg.choice(mv, min(len(mv), 20000), False); hh = 200 if h == 999 else h
    p0 = np.r_[math.log(np.median(np.abs(y[mv])) + 1), 1.0, np.zeros(n + nc)]
    pg = ajustar(Z[j], W[j], y[j], 1.0, p0, np.r_[0, .5, np.full(n, .002 * len(j)), np.full(nc, .02 * len(j))])
    sg, cg = aplicar(pg, Z, W); zg = (y / sg - cg)[mv]; muestra = zg[rg.choice(len(zg), min(len(zg), 5000), False)]; P = {}
    for k, f in FAM.items():
        try:
            m, s = np.median(muestra), np.std(muestra)
            q = f.fit(muestra, 4, loc=m, scale=s * .7) if k == "t de Student" else f.fit(muestra, 1.2, loc=m, scale=s) if k == "Error generalizada" else \
                f.fit(muestra, 0., 1.3, loc=m, scale=s) if k == "Johnson SU" else f.fit(muestra, .8, 0., loc=m, scale=s) if k == "Normal inversa gaussiana" else f.fit(muestra)
            if np.all(np.isfinite(q)) and np.isfinite(f.logpdf(muestra, *q)).all(): P[k] = q
        except Exception: pass
    F = {k: FAM[k].cdf(GR, *q) for k, q in P.items()}; lg = {k: FAM[k].logpdf(muestra, *q).mean() for k, q in P.items()}
    mg = max(lg.values()); wg = {k: math.exp(30 * (v - mg)) for k, v in lg.items()}; FG = sum(wg[k] * F[k] for k in P) / sum(wg.values())
    wd = min(1.0, 12.0 / hh)             # los casos de una misma rueda se pisan: pesan menos cuanto más largo el plazo
    lam = np.r_[2.0, 3.0, np.full(n, 25.0), np.full(nc, 60.0)]; out = {}
    for i, tk in enumerate(tks):
        q = I == i; nd = len(set(D[q])); p00 = (cero[q].sum() * wd + 20 * pc) / (q.sum() * wd + 20); q = q & ~cero
        p = ajustar(Z[q], W[q], y[q], wd, pg, lam) if q.sum() >= 30 else pg
        s, c = aplicar(p, Z[q], W[q]); z = y[q] / s - c
        L = {k: 6 * lg[k] * 5 + wd * FAM[k].logpdf(z, *P[k]).sum() * .2 for k in P}; mxl = max(L.values()); w = {k: math.exp(v - mxl) for k, v in L.items()}; sw = sum(w.values())
        qz = _cuantiles(sum(w[k] / sw * F[k] for k in P), p00)
        out[tk] = dict(p=p, q=qz, qg=_cuantiles(FG, p00), w={k: v / sw for k, v in w.items() if v / sw > .01}, nd=nd)
    return (g, fase, h), dict(mx=mx, sx=sx, mc=mc, sc=sc, pg=pg, qg=_cuantiles(FG, pc), act=out)


def entrenar(TB, G, hasta, dias, pool=None):
    """TB: tablas por activo. hasta: usa ruedas estrictamente anteriores a esa fecha (None = todas)."""
    ds = [d for d in dias if hasta is None or d < hasta][-MAXR:]; ok = set(ds); J = defaultdict(dict)
    for tk, T in TB.items():
        for (fase, h), L in T.items():
            L = [c for c in L if c[0] in ok]
            if L: J[G[tk], fase, h][tk] = L
    r = (pool.map if pool else lambda f, x: list(map(f, x)))(_grupo, list(J.items()))
    return dict(x for x in r if x)


def evaluar(MOD, TB, G, d, cal, modo="propio"):
    """Lo que el modelo (que no vio la rueda d) proyectó para d, con el modelo propio de cada activo o con el de su grupo."""
    F = []
    for tk, T in TB.items():
        for (fase, h), L in T.items():
            L = [c for c in L if c[0] == d]; M = MOD.get((G[tk], fase, h))
            if not L or M is None: continue
            a = M["act"].get(tk); p, q = (a["p"], a["q"]) if a and modo == "propio" else (M["pg"], a["qg"] if a else M["qg"])
            Z = ((np.array([c[2] for c in L]) - M["mx"]) / M["sx"]).clip(-5, 5); W = ((np.array([c[3] for c in L]) - M["mc"]) / M["sc"]).clip(-4, 4); y = np.array([c[4] for c in L])
            s, c = aplicar(p, Z, W); k = factor(cal, modo, G[tk], tk, fase, h); lo, hi, l8, h8 = (s * (c + x) for x in (q[0] * k, q[4] * k, q[1], q[3])); e = 1e-6
            mv = np.abs(y) > e; an = (hi - lo) / 2
            F.append(dict(fecha=d, activo=tk, grupo=G[tk], fase=fase, plazo=h, modo=modo, casos=len(y), dentro99=int(((y >= lo - e) & (y <= hi + e)).sum()), dentro80=int(((y >= l8 - e) & (y <= h8 + e)).sum()),
                          ancho99=round(float(np.median(an)) / 100, 4), puntaje=round(float((2 * an + 200 * (np.maximum(lo - y, 0) + np.maximum(y - hi, 0))).mean()) / 100, 4),
                          lado=int((np.sign(c) == np.sign(y))[mv].sum()), lado_casos=int(mv.sum()), ruedas=a["nd"] if a else 0, factor=round(k, 3)))
    return F


def factor(cal, modo, g, tk, fase, h): return cal.get(f"{modo}|{g}|{fase}|{h}", 1.0) * cal.get(f"{modo}|{tk}|{fase}|{h}", 1.0)


def calibrar(cal, filas, eta_g=1.0, eta_a=.5, meta=.01):
    """Aprende del error de la rueda. 1) Ancho: escaparse de más lo ensancha enseguida; sobrar lo achica de a poco.
    2) Qué modelo conviene por activo y plazo, el propio o el del grupo, según el puntaje acumulado (lo reciente pesa más)."""
    X = defaultdict(lambda: [0, 0]); P = defaultdict(dict)
    for f in filas:
        for j, u in enumerate((f["grupo"], f["activo"])): x = X[j, f"{f['modo']}|{u}|{f['fase']}|{f['plazo']}"]; x[0] += f["casos"] - f["dentro99"]; x[1] += f["casos"]
        P[f["activo"], f["grupo"], f["fase"], f["plazo"]][f["modo"]] = f["puntaje"]
    for (j, k), (e, n) in X.items(): cal[k] = float(np.clip(cal.get(k, 1.0) * math.exp((eta_a if j else eta_g) * min(e / n - meta, .15)), .7, 2.0))
    R = defaultdict(list)
    for (tk, g, fase, h), v in P.items():
        if len(v) == 2 and min(v.values()) > 0:
            r = max(min(math.log(v["propio"] / v["grupo"]), 1), -1); k = f"elige|{tk}|{fase}|{h}"; cal[k] = .92 * cal.get(k, 0.0) + r; R[g, fase, h].append(r)
    for (g, fase, h), r in R.items(): k = f"elige|{g}|{fase}|{h}"; cal[k] = .92 * cal.get(k, 0.0) + float(np.mean(r))
    return cal


def elige(cal, g, tk, fase, h):
    return "propio" if .5 * cal.get(f"elige|{tk}|{fase}|{h}", 0.0) + cal.get(f"elige|{g}|{fase}|{h}", 0.0) <= 0 else "grupo"


def apertura(A, G, TEO, E, dias, hasta):
    """Antes de abrir: distribución de la apertura, de una hora después y del cierre, contra el precio teórico y contra el cierre
    anterior, en movimientos diarios típicos. Devuelve {activo: {base: {plazo: cuantiles}}}; plazo 0 = apertura."""
    Z = defaultdict(list); ds = [d for d in dias if hasta is None or d < hasta][-MAXR:]
    for tk in A:
        for d in ds:
            for b, h, y in _ap(A, G, TEO, E, tk, d): Z[b, h, G[tk]].append((tk, y))
    out = defaultdict(lambda: defaultdict(dict)); rg = np.random.default_rng(5)
    for (b, h, g), L in Z.items():
        y = np.array([x[1] for x in L]).clip(-6, 6); t = np.array([x[0] for x in L])
        if len(y) < 60: continue
        nz = np.abs(y) >= 1e-6; cr = 1 - nz.mean(); mv = y[nz]; q = S.t.fit(mv, 4) if len(set(mv)) > 20 else (4, 0, .5)
        qg = _cuantiles(S.t.cdf(GR, *q), cr); mg = np.median(np.abs(y - qg[2])) + 1e-3
        for tk in [k for k in A if G[k] == g]:           # la forma es del grupo; el tamaño, de cada activo a medida que junta ruedas
            o = y[t == tk]; n = len(o); r = math.exp(n / (n + 15) * math.log((np.median(np.abs(o - qg[2])) + .02) / (mg + .02))) if n else 1.0
            out[tk][b][str(h)] = [round(float(x), 4) for x in qg[2] + (qg - qg[2]) * r]
    return out


def _ap(A, G, TEO, E, tk, d):
    a = A[tk].get(d)
    if a is None: return
    m = a[0]; vd, ca, _, _ = E[tk, d]; v = np.flatnonzero(~np.isnan(m[:11]))
    if not len(v): return
    fin = min(largo(a), cierre(d, G[tk])); T = {0: m[v[0]], 60: N.ult(m, v[0] + 60) if v[0] + 60 <= fin else np.nan, 999: N.ult(m, fin) if fin >= cierre(d, G[tk]) - 15 else np.nan}; te = TEO.get((tk, d), np.nan)
    for b, r in (("cierre", ca), ("teorica", math.log(te) * 1e4 if te == te and te > 0 else np.nan)):
        if r != r or abs(m[v[0]] - r) > 2500: continue
        for h, x in T.items():
            if x == x: yield b, h, (x - r) / vd


def evaluar_apertura(AP, A, G, TEO, E, d):
    F = []
    for tk in A:
        for b, h, y in _ap(A, G, TEO, E, tk, d):
            q = AP.get(tk, {}).get(b, {}).get(str(h))
            if q: vd = E[tk, d][0]; F.append(dict(fecha=d, activo=tk, grupo=G[tk], fase=-1, plazo=h, modo=b, casos=1, dentro99=int(q[0] <= y <= q[4]), dentro80=int(q[1] <= y <= q[3]), ancho99=round((q[4] - q[0]) * vd / 200, 4), puntaje=0, lado=0, lado_casos=0, ruedas=0, factor=1))
    return F


RA = (0, .1, .25, .5, .75, 1, 1.25, 1.5, 2, 2.5, 3)              # cuánto hay que subir, medido en "techos de 80% al cierre"
VIDA = 10                                                        # ruedas en que el peso baja a la mitad
RE = (5, 15, 30, 60, 120, 210, 330, 451)                         # tramos de minutos que faltan para el cierre


def _logit(p, d=0.0):
    p = np.clip(p, .0005, .9995); return 1 / (1 + np.exp(-(np.log(p / (1 - p)) + d)))


def alcance(casos, ajuste=0.0):
    """Chance de que la punta compradora llegue a un precio antes del cierre, y en cuánto tiempo. Contada en las ruedas, no supuesta.
    casos: (fecha, grupo, minutos que faltan, medio, techo 80% al cierre, puntas compradoras que siguieron). Cada rueda pesa igual.
    Devuelve {"r": RA, "t": puntos medios de los tramos, grupo: {"p": [tramo][r], "m": [tramo][r] minutos típicos}}."""
    S_, Mi = defaultdict(lambda: np.zeros((2, len(RA)))), defaultdict(list); R = np.array(RA)
    for d, g, rest, ref, u, b in casos:
        k = int(np.searchsorted(RE, rest, side="right")) - 1
        if k < 0 or k >= len(RE) - 1 or u <= ref or not len(b): continue
        mx = np.maximum.accumulate(np.where(np.isnan(b), -1e18, b)); j = np.searchsorted(mx, ref + R * (u - ref) - 1e-6); si = j < len(mx)
        for q in (g, "todos"): S_[q, k, d][0] += si; S_[q, k, d][1] += 1
        for i in np.flatnonzero(si): Mi[k, i].append(j[i] + 1)
    F = sorted({k[2] for k in S_}); pe = {d: .5 ** ((len(F) - 1 - i) / VIDA) for i, d in enumerate(F)}       # lo reciente pesa más
    nb = len(RE) - 1; out = {"r": list(RA), "t": [round((RE[k] + RE[k + 1]) / 2) for k in range(nb)]}
    def tasa(g, k):
        L = [(v[0] / v[1], pe[d]) for (q, kk, d), v in S_.items() if q == g and kk == k and v[1][0] >= (20 if g == "todos" else 5)]
        return (np.average([x[0] for x in L], axis=0, weights=[x[1] for x in L]), sum(x[1] for x in L)) if L else (None, 0)
    base = [tasa("todos", k)[0] for k in range(nb)]
    for g in ("lider", "general", "bonos", "letras", "cedears"):
        P_, M_ = [], []
        for k in range(nb):
            if base[k] is None: P_.append(None); M_.append(None); continue
            x, n = tasa(g, k); p = base[k] if x is None else (x * n + base[k] * 5) / (n + 5)
            P_.append([round(float(v), 3) for v in _logit(np.minimum.accumulate(p), ajuste)])
            M_.append([int(np.median(Mi[k, i])) if len(Mi[k, i]) >= 20 else None for i in range(len(RA))])
        out[g] = {"p": P_, "m": M_}
    return out


def aprender_alcance(K, casos, ajuste):
    """Corrige las chances con lo que pasó en una rueda que la tabla no vio: si se dijo de más, bajan (de a poco: una rueda sola no manda)."""
    dicho, hubo = [], []; R = np.array(RA[2:8])
    for _, g, rest, ref, u, b in casos:
        k = int(np.searchsorted(RE, rest, side="right")) - 1
        if k < 0 or k >= len(RE) - 1 or u <= ref or not len(b) or K[g]["p"][k] is None: continue
        dicho.append(K[g]["p"][k][2:8]); hubo.append(np.nanmax(np.where(np.isnan(b), -1e18, b)) >= ref + R * (u - ref))
    if len(dicho) < 300: return ajuste
    p, s = float(np.mean(dicho)), float(np.clip(np.mean(hubo), .02, .98)); L = lambda x: math.log(x / (1 - x))
    return float(np.clip(ajuste + .1 * (L(s) - L(p)), -1.2, .6))


def casos_alcance(M, TB, A, G, cal, dias):
    """Arma los casos con el techo que el predictor pone en cada momento de las últimas ruedas."""
    ok = set(dias[-40:])
    for tk, T in TB.items():
        for fase in (0, 1):
            L = [c for c in T.get((fase, 999), []) if c[0] in ok]; m = M.get((G[tk], fase, 999))
            if not L or m is None: continue
            a = m["act"].get(tk); de = elige(cal, G[tk], tk, fase, 999) if a else "grupo"; p, q = (a["p"], a["q"]) if de == "propio" else (m["pg"], a["qg"] if a else m["qg"])
            Z = ((np.array([c[2] for c in L]) - m["mx"]) / m["sx"]).clip(-5, 5); W = ((np.array([c[3] for c in L]) - m["mc"]) / m["sc"]).clip(-4, 4); s, c = aplicar(p, Z, W); u = s * (c + q[3])
            for (d, t, *_), x in zip(L, u):
                f = A[tk][d]; fin = min(largo(f), cierre(d, G[tk])); yield d, G[tk], fin - t, f[0][t], f[0][t] + N.operado(x, f[3][t], 3), (f[0] - f[3] / 2)[t + 1:fin + 1]


def exportar(M, AP, A, G, E, cal, dias, TB=None):
    """Un archivo con un modelo por activo, listo para el vivo."""
    hoy = {}; gr = {}
    r5 = lambda v: [float(f"{x:.5g}") for x in v]
    for (g, fase, h), m in M.items(): gr[f"{g}|{fase}|{h}"] = {k: r5(m[k]) for k in ("mx", "sx", "mc", "sc")}
    ult = set(dias[-8:])                                     # activos con cinta en las últimas 8 ruedas
    for tk in A:
        if not ult & set(A[tk]): continue
        g = G[tk]; vd, ca, per, dc = E[tk, None]; mo = {}
        for (gg, fase, h), m in M.items():
            if gg != g: continue
            a = m["act"].get(tk); k = elige(cal, g, tk, fase, h); k = k if a else "grupo"
            p, q = (a["p"], a["q"]) if k == "propio" else (m["pg"], a["qg"] if a else m["qg"])
            mo[f"{fase}|{h}"] = dict(p=r5(p), q=r5(q), k=round(factor(cal, k, g, tk, fase, h), 4), de=k, nd=a["nd"] if a else 0, fam=max(a["w"], key=a["w"].get) if a else None)
        hoy[tk] = dict(g=g, vd=round(vd, 2), cierre=None if ca != ca else round(ca, 3), fecha_cierre=dc, fin=390 if g in ("bonos", "letras") else N.MIN, perfil=r5(per[::10]), ruedas=len(A[tk]), m=mo, ap=AP.get(tk, {}))
    return dict(version=1, hasta=dias[-1], ruedas=len(dias), grupos=gr, activos=hoy, alcance=alcance(casos_alcance(M, TB, A, G, cal, dias), cal.get("alcance|ajuste", -.35)) if TB else None)


def _t(a): return a[0], tabla(*a)


def noche(base, salida, rehacer_desde=None):
    """Lo que corre cada noche. Evalúa las ruedas que todavía no se evaluaron con el modelo de la víspera, aprende y entrena."""
    sal = Path(salida); sal.mkdir(parents=True, exist_ok=True); dias = sorted(f[:10] for f in os.listdir(base) if f.endswith(".npz"))
    A, G, TEO = leer(base, dias[-MAXR - 12:]); dias = dias[-MAXR - 12:]; E = estado_diario(A, G, dias)
    est = json.loads((sal / "calibracion.json").read_text()) if (sal / "calibracion.json").exists() and not rehacer_desde else {"hecho": rehacer_desde or dias[-1], "cal": {}}
    cal = est["cal"]; filas = []
    with Pool(max(os.cpu_count() or 2, 2)) as pool:
        TB = dict(pool.map(_t, [(tk, A[tk], E, G[tk]) for tk in A], chunksize=4))
        for d in [x for x in dias if (x >= est["hecho"] if rehacer_desde else x > est["hecho"])]:
            M = entrenar(TB, G, d, dias, pool); F = evaluar(M, TB, G, d, cal, "propio") + evaluar(M, TB, G, d, cal, "grupo")
            for f in F: f["usado"] = int(f["modo"] == elige(cal, f["grupo"], f["activo"], f["fase"], f["plazo"]))
            U = evaluar_apertura(apertura(A, G, TEO, E, dias, d), A, G, TEO, E, d); [f.update(usado=1) for f in U]
            K = alcance(casos_alcance(M, TB, A, G, cal, [x for x in dias if x < d]), cal.get("alcance|ajuste", -.35))
            cal["alcance|ajuste"] = aprender_alcance(K, casos_alcance(M, TB, A, G, cal, [d]), cal.get("alcance|ajuste", -.35))
            calibrar(cal, F); filas += F + U; est["hecho"] = d; x = [f for f in F if f["usado"] and f["plazo"] == 60 and f["fase"] == 1]
            print(d, f"{len({f['activo'] for f in F})} activos · 99% a una hora: {100 * sum(f['dentro99'] for f in x) / max(sum(f['casos'] for f in x), 1):.1f}%", flush=True)
        M = entrenar(TB, G, None, dias, pool)
    mod = exportar(M, apertura(A, G, TEO, E, dias, None), A, G, E, cal, dias, TB)
    (sal / "modelos.json.gz").write_bytes(gzip.compress(json.dumps(mod, separators=(",", ":")).encode(), mtime=0))
    est["cal"] = {k: round(v, 5) for k, v in cal.items()}; (sal / "calibracion.json").write_text(json.dumps(est, separators=(",", ":")))
    if filas:
        r = sal / "registro.csv.gz"; viejas = list(csv.DictReader(gzip.open(r, "rt"))) if r.exists() and not rehacer_desde else []; nuevas = {f["fecha"] for f in filas}
        with gzip.open(r, "wt", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=list(filas[0])); w.writeheader(); w.writerows([f for f in viejas if f["fecha"] not in nuevas]); w.writerows(filas)
    print(f"modelos para la próxima rueda: {len(mod['activos'])} activos, con ruedas hasta {mod['hasta']}")
    return mod


if __name__ == "__main__":
    noche(sys.argv[1], sys.argv[2], sys.argv[sys.argv.index("--desde") + 1] if "--desde" in sys.argv else None)
# FIN predictor_entrenar.py
