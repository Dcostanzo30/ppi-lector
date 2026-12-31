"""Núcleo del predictor por activo (31/12/2026, pedido de Domingo). Lo usan IGUAL el entrenamiento nocturno, el vivo y las pruebas,
para que lo que se mide sea exactamente lo que corre en la rueda.

Estado   recibe cada mensaje de la cinta (libro u operación) y guarda, por activo, la foto de cada minuto de la rueda.
rasgos   arma las variables de un activo en un minuto, solo con lo ya ocurrido.
Solo usa numpy."""
import math
import numpy as np

INI, FIN = 37800, 64800                      # 10:30 a 18:00
MIN = (FIN - INI) // 60                       # 450 minutos
CAMPOS = ("m", "c", "v", "sp", "n")           # medio (centésimas de % en logaritmo), ln profundidad compra y venta, spread (cent. de %), operaciones acumuladas
SPMAX, VIEJO = 0.03, 1200                     # libro con spread mayor a 3% o quieto hace más de 20 minutos: no se usa


def grupo(tipo, tk, lider):
    if tipo == "ACCIONES": return "lider" if tk in lider else "general"
    return {"BONOS": "bonos", "LETRAS": "letras", "CEDEARS": "cedears"}.get(tipo)


class Estado:
    """Foto por minuto. paso: segundos entre fotos (60 en producción)."""
    def __init__(self, paso=60):
        self.paso, self.K = paso, (FIN - INI) // paso + 1
        self.lib, self.nops, self.vis, self.g, self.k, self.teo = {}, {}, {}, {}, 0, {}

    def mensaje(self, tk, m, seg):
        """m: mensaje ya leído; seg: hora de llegada en segundos del día. No hace cuentas pesadas."""
        if m.get("Trade") in (True, "true", "True"):
            if seg < INI or not m.get("Price"): return
            k = (m.get("Date"), m.get("Price"), m.get("VolumeAmount"), m.get("VolumeTotalAmount"))
            s = self.vis.setdefault(tk, set())
            if k not in s: s.add(k); self.nops[tk] = self.nops.get(tk, 0) + 1
        else:
            self.lib[tk] = (m.get("Bids") or (), m.get("Offers") or (), seg)

    @staticmethod
    def _lado(q, compra):
        r = []
        for x in q[:5]:
            try:
                p, n = float(x["Price"]), float(x["Quantity"])
            except (TypeError, ValueError, KeyError): continue
            if p > 0 and n > 0: r.append((p, n))
        r.sort(reverse=compra); return r

    def foto(self, tk, seg):
        """(m, c, v, sp, n) del activo en ese momento, o None si no hay libro que sirva."""
        l = self.lib.get(tk)
        if not l or seg - l[2] > VIEJO or l[2] > seg + 1: return None      # sin libro, viejo, o posterior a esa hora
        b, a = self._lado(l[0], True), self._lado(l[1], False)
        if not b or not a or b[0][0] >= a[0][0] or a[0][0] / b[0][0] - 1 > SPMAX: return None
        return (math.log((b[0][0] + a[0][0]) / 2) * 1e4, math.log(sum(n for _, n in b)), math.log(sum(n for _, n in a)),
                (a[0][0] / b[0][0] - 1) * 1e4, self.nops.get(tk, 0))

    def avanzar(self, seg):
        """Saca las fotos que correspondan hasta esa hora. Devuelve True si hubo un minuto nuevo."""
        nuevo = False
        while self.k < self.K and INI + self.k * self.paso <= seg:
            t = INI + self.k * self.paso
            if self.k == 0: self.teo = {tk: self.teorica(tk) for tk in self.lib}
            for tk in list(self.lib):
                f = self.foto(tk, t)
                if f:
                    a = self.g.get(tk)
                    if a is None: a = self.g[tk] = np.full((len(CAMPOS), self.K), np.nan)
                    a[:, self.k] = f
            self.k += 1; nuevo = True
        return nuevo

    def teorica(self, tk):
        """Precio teórico de apertura (el que más ejecuta con el libro cruzado); None si no se cruza."""
        l = self.lib.get(tk)
        if not l: return None
        b, a = self._lado(l[0], True), self._lado(l[1], False)
        if not b or not a or b[0][0] < a[0][0]: return None
        med = (b[0][0] + a[0][0]) / 2; mejor = None
        for p in sorted({x for x, _ in b + a}):
            d, o = sum(q for x, q in b if x >= p), sum(q for x, q in a if x <= p)
            k = (min(d, o), -abs(d - o), -abs(p - med))
            if mejor is None or k > mejor[0]: mejor = (k, p)
        return mejor[1]


ANCHO = ("rv", "rh", "vd", "ne", "n15", "sp", "prof")          # variables del ancho (más ln del plazo en el tramo al cierre)
CENTRO = ("des", "r15", "gap")                                  # variables del centro
ANCHO0 = ("vd", "agap", "sp", "prof", "n0", "lt")               # primeros 15 minutos (relevo de la apertura)
CENTRO0 = ("des", "gap", "r0")
PLAZOS = (5, 15, 30, 60, 90, 120, 180, 240, 999)                # minutos; 999 = todo lo que falta hasta el cierre


def operado(z, sp, i=0):
    """Pasa un borde (distancia al precio medio) del medio del libro al precio operado: se opera en las puntas, no en el medio.
    Suma media distancia entre puntas en raíz de cuadrados: pesa a 5 minutos y casi nada al cierre. i = 2 es el centro: no cambia."""
    if i == 2: return z
    d = math.sqrt(z * z + sp * sp / 4) - abs(z)
    return z - d if i < 2 else z + d


def ult(m, t, atras=20):
    """Último medio conocido en el minuto t (hasta 20 minutos atrás)."""
    for k in range(t, max(-1, t - atras - 1), -1):
        if not np.isnan(m[k]): return m[k]
    return np.nan


def rasgos(a, t, vd, cierre, perfil):
    """a: fotos por minuto (CAMPOS × minutos) con lo ocurrido hasta t; vd: movimiento diario típico; cierre: cierre anterior (misma
    escala que m); perfil: fracción acumulada típica de operaciones por minuto. Devuelve (fase, dict de variables) o None."""
    m = a[0]
    if np.isnan(m[t]): return None
    v = np.flatnonzero(~np.isnan(m[:t + 1])); i0 = v[0]
    L = math.log; gap = (m[i0] - cierre) / vd if cierre == cierre and cierre else 0.0
    if abs(gap) > 4: gap = 0.0
    des, prof, sp, n = a[1, t] - a[2, t], (a[1, t] + a[2, t]) / 2, L(a[3, t] + 1), a[4, t]
    if t < 15 or t - i0 < 10:
        return 0, dict(vd=L(vd), agap=abs(gap), sp=sp, prof=prof, n0=L(n + 1), lt=L(t - i0 + 1), des=des, gap=gap, r0=(m[t] - m[i0]) / vd)
    # movimiento por minuto, reciente (30 min) y de toda la rueda; si faltan fotos se reparte por el tiempo transcurrido
    j = max(i0, t - 30); w = m[j:t + 1]; k = np.flatnonzero(~np.isnan(w)); d = np.diff(w[k]); rv = math.sqrt(float((d * d).sum()) / max(k[-1] - k[0], 1) + .25)
    s = m[t % 5:t + 1:5]; k = np.flatnonzero(~np.isnan(s)); d = np.diff(s[k]); rh = math.sqrt(float((d * d).sum()) / max(5 * (k[-1] - k[0]), 1) + .25) if len(k) else .5
    u = ult(m, max(t - 15, 0)); n15 = a[4, max(t - 15, 0)]; n15 = n - n15 if n15 == n15 else 0.0
    return 1, dict(rv=L(rv), rh=L(rh), vd=L(vd), esc=n / max(perfil[t], .01), n15=L(max(n15, 0) + 1), sp=sp, prof=prof, des=des,
                   r15=(m[t] - u) / rv / 4 if u == u else 0.0, gap=gap * math.exp(-t / 45), pt=perfil[t])


def vectores(fase, r, h, t, perfil):
    """Vectores de ancho y centro para el plazo h (minutos)."""
    if fase == 0: return [r[k] for k in ANCHO0] + [math.log(h)], [r[k] for k in CENTRO0]
    r = dict(r, ne=math.log(max(r["esc"] * (perfil[min(t + h, MIN)] - r["pt"]), 1) + 1))
    return [r[k] for k in ANCHO] + [math.log(h)], [r[k] for k in CENTRO]
