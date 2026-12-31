// Cuenta de práctica guardada en el dispositivo (31/12/2026, pedido de Domingo): Operar funciona sin usuario ni clave.
// Se comporta como las tablas papel_ops y papel_ordenes de Supabase, y ejecuta las órdenes con precio con las mismas reglas que
// papel_ejecutor.py: un solo precio, espera ahí, toma lo que el mercado absorbe y puede quedar parcial. No manda nada al mercado.
(() => {
'use strict';
const CLAVE = 'mesa.cuenta', r2 = x => Math.round((x + Number.EPSILON) * 100) / 100, EPS = 1e-9;
const leer = () => { try { const d = JSON.parse(localStorage.getItem(CLAVE)); if (d && Array.isArray(d.ops) && Array.isArray(d.ordenes)) return d; } catch (e) {} return { id: 0, ops: [], ordenes: [] }; };
const escribir = d => { try { localStorage.setItem(CLAVE, JSON.stringify(d)); return null; } catch (e) { return { message: 'el dispositivo no deja guardar datos' }; } };
function anotarOps(filas) {
  const d = leer(); if (filas.some(f => d.ops.some(o => o.grupo === f.grupo && o.n === f.n))) return { code: '23505', message: 'ya estaba anotada' };
  const creado = new Date().toISOString(); for (const f of filas) d.ops.push({ ...f, id: ++d.id, creado }); return escribir(d);
}
const tabla = t => {
  let ins = null, upd = null, eq = null, rg = null; const q = {
    select: () => q, order: () => q, limit: () => q, range: (a, b) => { rg = [a, b]; return q; }, eq: (k, v) => { eq = [k, v]; return q; }, insert: x => { ins = [].concat(x); return q; }, update: x => { upd = x; return q; },
    then: (f, g) => Promise.resolve().then(() => {
      if (ins && t === 'papel_ops') return { data: null, error: anotarOps(ins) };
      const d = leer();
      if (ins) { for (const o of ins) if (!d.ordenes.some(x => x.grupo === o.grupo)) d.ordenes.push({ cancelada: null, ...o, id: ++d.id, creado: new Date().toISOString() }); return { data: null, error: escribir(d) }; }
      if (upd) { for (const o of d.ordenes) if (o[eq[0]] === eq[1]) Object.assign(o, upd); return { data: null, error: escribir(d) }; }
      const L = t === 'papel_ops' ? d.ops.map(o => ({ ...o, orden: o.detalle?.orden ?? null })) : d.ordenes; return { data: rg ? L.slice(rg[0], rg[1] + 1) : L, error: null };
    }).then(f, g) };
  return q;
};
const cliente = { local: true, from: tabla, rpc: async () => ({ data: true }), auth: { getSession: async () => ({ data: { session: {} } }), signInWithPassword: async () => ({ error: null }), signOut: async () => {} } };

function barrer(ren, cada, tasa, compra, { cant, neto }) {
  const det = []; let q = 0, monto = 0, corto = true;
  for (const [p, k] of ren) {
    if (!(p > 0) || !(k > 0)) continue;
    const falta = cant != null ? cant - q : Math.ceil((neto / (1 - tasa) - monto) * cada / p - EPS), t = Math.min(Math.floor(k), Math.max(0, falta));
    if (t > 0) { det.push([p, t]); q += t; monto += t * p / cada; } if (t >= falta) { corto = false; break; }
  }
  return q ? { cant: q, monto: r2(monto), precio: +(monto * cada / q).toFixed(6), costo: r2(monto * tasa), det, corto } : null;
}
// m: lo que da la mesa. libro(tk) -> libro de hace menos de 10 minutos o null; ops(tk) -> operaciones del día [{t, p, n, l}]; cada, tasa, moneda, mep, hoy() y hora() (HH:MM de Buenos Aires)
function ejecutor(m) {
  const usado = new Map(), cola = new Map(), vistas = new Set(), puntero = new Map(), kU = (t, l, p) => t + '|' + l + '|' + p;
  let hasta; try { hasta = JSON.parse(localStorage.getItem('mesa.cuentaHasta')); } catch (e) {}
  function cruce(o, falta, lb, ev) {
    const compra = o.lado === 'COMPRA', lim = +o.limite, det = [], nueva = !vistas.has(o.id) && Date.now() - Date.parse(o.creado) < 60000, suma = t => { if (det.length) det[0][1] += t; else det.push([lim, t]); };
    for (const [p, k] of lb[compra ? 'offers' : 'bids'] || []) {
      if (!p || !k || (compra ? p > lim + EPS : p < lim - EPS)) continue;
      const u = kU(o.especie, o.lado, p), t = Math.min(falta, Math.floor(k - (usado.get(u) || 0))); if (t > 0) { usado.set(u, (usado.get(u) || 0) + t); falta -= t; if (nueva) det.push([p, t]); else suma(t); }
    }
    const del = (lb[compra ? 'bids' : 'offers'] || []).find(x => x[1] && Math.abs(x[0] - lim) < EPS); if (del) cola.set(o.id, Math.min(cola.get(o.id) ?? del[1], del[1]));
    if (nueva) return det;
    for (const x of ev) {
      if (falta <= 0) break; if (x.k <= 0) continue;
      const paso = compra ? x.p < lim - EPS : x.p > lim + EPS, justo = Math.abs(x.p - lim) < EPS; let t;
      if (x.l !== (compra ? 'V' : 'C') && !(x.l === 'M' && paso)) continue;
      if (paso) { cola.set(o.id, 0); t = x.k; } else if (justo && !x.vieja) { const c = cola.get(o.id) || 0; t = Math.max(0, x.k - c); cola.set(o.id, Math.max(0, c - x.k)); } else continue;      // de lo operado con la mesa cerrada solo cuenta lo que pasó el precio: no se sabe qué fila había
      t = Math.min(falta, Math.floor(t)); if (t > 0) { x.k -= t; falta -= t; suma(t); }
    }
    return det;
  }
  function ejecutar(o, falta, ops, ev) {
    const tk = o.especie, compra = o.lado === 'COMPRA', cada = m.cada(tk), tasa = m.tasa(tk), mon = m.moneda(tk), lb = m.libro(tk); if (!lb) return null;
    const cta = ops.filter(x => x.cuenta === 'ROTACION'), usd = r2(cta.reduce((a, x) => a + +x.usd, 0)), ars = r2(cta.reduce((a, x) => a + +x.ars, 0));
    if (!compra && o.cuenta === 'ROTACION') falta = Math.min(falta, Math.floor(cta.filter(x => x.cartera === o.cartera && x.especie === tk).reduce((a, x) => a + x.cantidad * (x.tipo === 'COMPRA' ? 1 : -1), 0)));
    if (falta <= 0) return null;
    const mep = m.mep() || null; if (mon === 'ARS' && !mep) return null;
    const antes = new Map(usado), evA = ev.map(x => x.k), volver = () => { usado.clear(); antes.forEach((v, k) => usado.set(k, v)); ev.forEach((x, i) => { x.k = evA[i]; }); return null; };
    const det = cruce(o, falta, lb, ev), p = det.length ? barrer(det, cada, tasa, compra, { cant: det.reduce((a, x) => a + x[1], 0) }) : null; if (!p) return null;
    const base = { cuenta: o.cuenta, cartera: o.cartera, especie: null, cantidad: null, precio: null, moneda: null, costo: 0, usd: 0, ars: 0, mep, detalle: null }, filas = [], neto = compra ? r2(p.monto + p.costo) : r2(p.monto - p.costo);
    if (compra && mon === 'USD' && neto > usd + .005) return volver();
    if (compra && mon === 'ARS' && neto > ars + .005) {
      const a = m.libro('AL30'), d = m.libro('AL30D'), v = a && d && barrer(a.bids || [], 100, .006, false, { neto: neto - ars }), c = v && !v.corto && barrer(d.offers || [], 100, .006, true, { cant: v.cant });
      if (!c || c.corto || c.monto + c.costo > usd + .005) return volver();
      filas.push({ ...base, tipo: 'CAMBIO', usd: -r2(c.monto + c.costo), ars: r2(v.monto - v.costo), detalle: { vn: v.cant } });
    }
    filas.push({ ...base, tipo: o.lado, especie: tk, cantidad: p.cant, precio: p.precio, moneda: mon, costo: p.costo, [mon === 'ARS' ? 'ars' : 'usd']: compra ? -neto : neto, detalle: { orden: o.id, limite: +o.limite } });
    return filas;
  }
  return function vuelta() {                                                   // devuelve cuántas ejecuciones anotó
    const hoy = m.hoy(), h = m.hora(); if (h < '10:30' || h >= '18:00') return 0;
    const d = leer(), hecho = o => d.ops.filter(x => x.grupo === o.grupo && (x.tipo === 'COMPRA' || x.tipo === 'VENTA')).reduce((a, x) => a + +x.cantidad, 0);
    const V = d.ordenes.filter(o => !o.cancelada && (!o.vence || o.vence >= hoy) && +o.cantidad - hecho(o) > 0).sort((a, b) => (a.lado === 'COMPRA' && b.lado === 'COMPRA' ? b.limite - a.limite : a.limite - b.limite) || a.id - b.id);
    for (const k of [...usado.keys()]) { const [t, l, p] = k.split('|'), lb = m.libro(t); if (lb && !(lb[l === 'COMPRA' ? 'offers' : 'bids'] || []).some(x => x[0] === +p)) usado.delete(k); }      // el renglón se fue: si vuelve, es cantidad nueva
    const EV = {}; let n = 0;
    for (const o of V) {
      const tk = o.especie; if (!EV[tk]) {                                     // operaciones nuevas desde la vuelta anterior; al reabrir, las de hoy desde que la mesa se cerró
        const L = m.ops(tk); if (!L) continue; const i = puntero.get(tk), desde = hasta?.hoy === hoy ? hasta.t : 0;
        EV[tk] = (i == null ? L.filter(x => x.t > desde).map(x => ({ ...x, vieja: true })) : L.slice(i)).map(x => ({ t: x.t, p: x.p, k: +x.n || 0, l: x.l, vieja: x.vieja })); puntero.set(tk, L.length);
      }
      const c = new Date(Date.parse(o.creado) - 3 * 3600e3), tc = c.toISOString().slice(0, 10) === hoy ? c.getUTCHours() * 3600 + c.getUTCMinutes() * 60 + c.getUTCSeconds() : 0;
      const f = ejecutar(o, +o.cantidad - hecho(o), d.ops, EV[tk].filter(x => x.t > tc)); if (m.libro(tk)) vistas.add(o.id);
      if (!f) continue; const k = d.ops.filter(x => x.grupo === o.grupo).length; f.forEach((x, i) => { x.grupo = o.grupo; x.n = k + i; });
      if (!anotarOps(f)) { d.ops.push(...f); n++; }
    }
    hasta = { hoy, t: m.seg() }; try { localStorage.setItem('mesa.cuentaHasta', JSON.stringify(hasta)); } catch (e) {}
    return n;
  };
}
window.CuentaLocal = { cliente, ejecutor, hayDatos: () => { const d = leer(); return d.ops.length + d.ordenes.length > 0; }, copia: () => JSON.stringify(leer()),
  recuperar: t => { let d; try { d = JSON.parse(t); } catch (e) {} if (!d || !Array.isArray(d.ops) || !Array.isArray(d.ordenes) || !d.ops.every(o => o.grupo && o.tipo && o.cuenta)) return 'Ese archivo no es una copia de la cuenta.'; return escribir({ id: Math.max(0, +d.id || 0, ...d.ops.map(o => +o.id || 0), ...d.ordenes.map(o => +o.id || 0)), ops: d.ops, ordenes: d.ordenes })?.message ?? null; } };
})();
