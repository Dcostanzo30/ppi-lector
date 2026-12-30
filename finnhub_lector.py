"""Lector de Nueva York por Finnhub: graba cada operación de los ADR argentinos y de fondos que reflejan
Wall Street, petróleo, oro, dólar y tasas. Corre aparte del lector de PPI: si falla, la cinta local no se toca.

Uso: python finnhub_lector.py HH:MM archivo.txt.gz
Cada renglón: <hora de recepción>\t<mensaje de Finnhub tal como llegó>
Al arrancar guarda también el cierre anterior de cada símbolo (renglones con "type":"previo").
"""
import gzip, json, os, sys, threading, time, urllib.request
from datetime import datetime

SIMBOLOS = os.environ.get("FINNHUB_SIMBOLOS",
    "GGAL,BMA,SUPV,BBAR,YPF,PAM,TEO,CEPU,LOMA,EDN,TGS,CRESY,IRS,VIST,"
    "SPY,QQQ,DIA,IWM,EWZ,ARGT,XLE,USO,BNO,GLD,UUP,IEF,TLT,VIXY,HYG,EEM").split(",")[:30]
CLAVE = os.environ.get("FINNHUB_API_KEY", "").strip()


def log(t):
    print(f"{datetime.now():%H:%M:%S} {t}", flush=True)


def ahora():
    return datetime.now().isoformat(timespec="milliseconds")


# ADR a la mesa (30/12/2026): cada 10 s, una fila por símbolo y día ("N:SÍMBOLO") con el último precio y la variación contra el
# cierre anterior, y el aviso en vivo "x". En su propio hilo: si Supabase falla, la grabación sigue igual.
ADR = {"GGAL", "BMA", "SUPV", "BBAR", "YPF", "PAM", "TEO", "CEPU", "LOMA", "EDN", "TGS", "CRESY", "IRS", "VIST"}
_adr, _cambio, _previo = {}, set(), {}


def anotar_adr(msj):
    for d in json.loads(msj).get("data") or []:
        if d.get("s") in ADR and d.get("p") and d.get("t", 0) >= _adr.get(d["s"], (0, 0))[1]:
            _adr[d["s"]] = (d["p"], d["t"]); _cambio.add(d["s"])


def enviar_adr():
    import requests
    url, k = os.environ.get("SUPABASE_URL", "").strip().rstrip("/"), os.environ.get("SUPABASE_SECRET", "").strip()
    if not (url and k):
        return
    h = {"apikey": k, "Content-Type": "application/json"}
    if k.startswith("eyJ"):
        h["Authorization"] = "Bearer " + k
    s, errores = requests.Session(), 0
    while True:
        time.sleep(10)
        tks = list(_cambio)
        if not tks:
            continue
        for t in tks:
            _cambio.discard(t)
        filas, p = [], {}
        for t in tks:
            precio, ms = _adr[t]; ts = datetime.fromtimestamp(ms / 1000); pc = _previo.get(t)
            var = precio / pc - 1 if pc else None
            p["N:" + t] = [precio, var, None]
            filas.append({"clave": f"N|{t}|{ts:%Y-%m-%d}", "fecha": f"{ts:%Y-%m-%d}", "ts": ts.isoformat(timespec="milliseconds"),
                          "tk": "N:" + t, "precio": precio, "nom": 0, "monto": 0, "lado": "M", "var": var})
        try:
            r = s.post(f"{url}/rest/v1/ops?on_conflict=clave", data=json.dumps(filas), timeout=10,
                       headers=dict(h, Prefer="resolution=merge-duplicates,return=minimal"))
            r2 = s.post(f"{url}/realtime/v1/api/broadcast", timeout=10, headers=h,
                        data=json.dumps({"messages": [{"topic": "cinta", "event": "x", "payload": {"p": p}}]}))
            if r.status_code >= 300 or r2.status_code >= 300:
                raise RuntimeError(f"{r.status_code} {r2.status_code} {r.text[:100]}")
        except Exception as e:
            _cambio.update(tks); errores += 1
            if errores in (1, 10, 100) or errores % 1000 == 0:
                log(f"ADR a la mesa: error {errores}: {str(e)[:120]}")


def guardar_previos(out):
    for s in SIMBOLOS:
        try:
            with urllib.request.urlopen(f"https://finnhub.io/api/v1/quote?symbol={s}&token={CLAVE}", timeout=15) as r:
                q = json.loads(r.read())
            if s in ADR and q.get("pc"):
                _previo[s] = q["pc"]
            out.write(ahora() + "\t" + json.dumps({"type": "previo", "s": s, "pc": q.get("pc"), "c": q.get("c"),
                                                    "t": q.get("t")}) + "\n")
        except Exception as e:
            log(f"sin cierre anterior de {s}: {e}")
        time.sleep(1.1)   # el plan gratuito admite 60 consultas por minuto
    out.flush()


def main(hasta, archivo):
    import websocket
    fin = datetime.strptime(datetime.now().strftime("%Y-%m-%d ") + hasta, "%Y-%m-%d %H:%M")
    if (fin - datetime.now()).total_seconds() <= 0 or not CLAVE:
        log("nada que hacer (hora de fin pasada o falta la clave)")
        return
    out = gzip.open(archivo, "at", encoding="utf-8")
    guardar_previos(out)
    n = {"msjs": 0}
    threading.Thread(target=enviar_adr, daemon=True).start()
    lock = threading.Lock()

    def al_abrir(ws):
        log(f"conectado a Finnhub; suscribiendo {len(SIMBOLOS)} símbolos")
        for s in SIMBOLOS:
            ws.send(json.dumps({"type": "subscribe", "symbol": s}))

    def al_recibir(ws, msj):
        if '"type":"ping"' in msj:
            return
        try:
            anotar_adr(msj)
        except Exception:
            pass
        with lock:
            out.write(ahora() + "\t" + msj.replace("\n", " ") + "\n")
            n["msjs"] += 1
            if n["msjs"] in (1, 100, 1000) or n["msjs"] % 10000 == 0:
                log(f"{n['msjs']} mensajes")
                out.flush()

    def terminar():
        log(f"fin; {n['msjs']} mensajes")
        with lock:
            out.close()
        os._exit(0)

    threading.Timer((fin - datetime.now()).total_seconds(), terminar).start()
    while True:
        try:
            ws = websocket.WebSocketApp(f"wss://ws.finnhub.io?token={CLAVE}", on_open=al_abrir,
                                        on_message=al_recibir,
                                        on_error=lambda ws, e: log(f"error: {str(e)[:120]}"))
            ws.run_forever(ping_interval=30, ping_timeout=10)
        except Exception as e:
            log(f"se cortó: {str(e)[:120]}")
        log("reconectando en 15 s")
        time.sleep(15)


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
