# Diagnóstico A3 market data — 2026-12-10 21:50

- Cauciones 2026-06-01 a 2026-07-01: 63 filas
- Cauciones 2026-07-02 a 2026-08-01: 58 filas
- Cauciones 2026-08-02 a 2026-09-01: 58 filas
- Cauciones 2026-09-02 a 2026-10-02: 70 filas
- Cauciones 2026-10-03 a 2026-11-02: 60 filas
- Cauciones 2026-11-03 a 2026-12-03: 56 filas
- Cauciones 2026-12-04 a 2026-12-10: 12 filas
  Columnas: ['fecha', 'montoConcertado', 'montoColocador', 'montoTomador', 'tasaColocador', 'tasaTomador', 'tasaPP', 'ticker', 'tipoEmision', 'fechaLiquidacion', 'volumen', 'monto', 'descripcion', 'plazo', 'codigoPlazo', 'segmento', 'codigoSegmento', 'moneda', 'variacion', 'ultimo', 'ultimaTasa', 'cierreAnterior', 'minimo', 'maximo', 'openInterest', 'precioCierre', 'precioApertura', 'fecha_dia', 'volumen_dia']
  Ejemplo: {"fecha": "2026-07-01T00:00:00", "montoConcertado": 302481633.0, "montoColocador": 0, "montoTomador": 0, "tasaColocador": 0, "tasaTomador": 0, "tasaPP": 1.9981, "ticker": "CAUSD", "tipoEmision": "CAU", "fechaLiquidacion": "0001-01-01T00:00:00", "volumen": 0, "monto": 0, "descripcion": "CAUSD D 001", "plazo": "001", "codigoPlazo": null, "segmento": null, "codigoSegmento": null, "moneda": "D", "vari
- resumen/DDF: 13 filas
  Ejemplo: {"ticker": "DLR/PF0", "tipoEmision": "DDF", "descripcion": "DLR/PF0", "plazo": "---", "fechaLiquidacion": null, "moneda": "", "segmento": "DDF", "variacion": -18.75, "ultimo": 13.0, "cantidad": 20, "monto": 265000.0, "codigoOrden": null, "tickerOrden": null, "tipoNegociacion": null, "consulta": "202
- datos/DER: 0 filas  <- sin operaciones
- datos/FOR: 12 filas
  Ejemplo: {"ticker": "ET$T", "tipoEmision": "FOR", "fechaLiquidacion": "0001-01-01T00:00:00", "volumen": 400000, "monto": 705200000, "descripcion": "ET$T  (EURO TR. A PESO TR.)", "plazo": "001", "codigoPlazo": "001", "segmento": "Minorista", "codigoSegmento": "N", "moneda": "T", "variacion": -0.7887, "ultimo"
  - datos/DDF: HTTP 500
  - datos/DDF: HTTP 500
  - datos/DDF: HTTP 500
- datos/DDF: 0 filas
- volumen-categoria: 12 filas; categorías: ['Cauciones', 'FOREX', 'Futuro de Dólar', 'REPO', 'Renta Fija PPT', 'Renta Fija TRD']