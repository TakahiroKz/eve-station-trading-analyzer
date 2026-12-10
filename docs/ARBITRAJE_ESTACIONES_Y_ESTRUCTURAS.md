# Arbitraje: estaciones adicionales y estructuras de jugadores

**Estado: PENDIENTE — feature futura, no implementada.** Registrada el 2026-12-10, después del MVP de Arbitrage
Trading (5 hubs NPC). El requerimiento del dueño se copia tal cual abajo; las notas del final describen el punto de
partida del código actual y el uso de base de datos medido para el MVP.

---

## Requerimiento (textual)

# Preparación para estaciones adicionales y estructuras de jugadores
(No implementar la lógica de rutas ni la descarga de estructuras todavía: solo dejar lista la estructura de datos y el diseño.)

## Tabla de estaciones
- No hardcodees los IDs de estación. Crea la tabla `arbitrage_stations` con:
  station_id, name, system_id, region_id, security,
  kind ENUM('npc_station','structure'),
  is_hub (bool),
  role ENUM('source','destination','both'),
  broker_fee_override (nullable),
  requires_auth (bool),
  enabled (bool).
- Siembra los 5 hubs NPC con kind='npc_station', is_hub=true, role='both', requires_auth=false, enabled=true.

## Generación de pares
- El job debe iterar sobre las estaciones con enabled=true y generar solo pares con origen en role IN ('source','both')
  y destino en role IN ('destination','both'), con origen distinto de destino.
- Si una estación NPC habilitada está en una región que hoy no se descarga, el job debe registrarlo en el log y omitirla
  (no descargar regiones nuevas automáticamente).
- Las estaciones con kind='structure' se omiten por ahora (fase 2), y se registra en el log.

## Impuestos por estación
- Los impuestos deben resolverse por estación: si `broker_fee_override` tiene valor, usarlo en lugar del broker fee global.

## Columnas futuras de ruta
- Agrega a `arbitrage_opportunities` las columnas nullable: jumps, route_all_highsec (bool), lowsec_systems (int),
  profit_per_jump. Quedan vacías en el MVP; las va a llenar una fase futura que use ESI /route con flag=secure.

## Front
- El filtro de estaciones se arma a partir de GET /api/arbitrage/stations (lista de estaciones habilitadas),
  no de una lista fija en el código.

## Fase 2: estructuras de jugadores (solo diseño, sin implementar)
- Diseña un fetcher `fetch_structure_orders(structure_id, token)` que use GET /markets/structures/{structure_id}
  con el scope `esi-markets.structure_markets.v1`, paginado, y que maneje: 403 (sin acceso de docking → marcar la
  estación como no disponible y loguear), 404 y los límites de error de la ESI.
- El token debe venir de un personaje de servicio configurado por el administrador (yo), no de los usuarios visitantes.
  Guarda el refresh token cifrado y nunca lo expongas al front.
- Documenta en el README cómo agregar una estación nueva (NPC o estructura): obtener su ID, verificar el acceso de
  docking si es estructura, fijar el broker fee y definir su rol.

---

## Punto de partida en el código (MVP, 2026-12-10)

Dónde están hoy los IDs fijos que esta feature debe reemplazar por `arbitrage_stations`:

- `finance/hubs.py` → `HUBS`: los 5 hubs con station_id, corporación dueña y facción (los usa también EF-02 para
  standings; no borrarlo, sino sembrar la tabla desde él o dejarlo como fuente de los datos de facción).
- `scheduler/arbitrage_job.py` → `STATION_BY_MARKET` / `MARKET_BY_STATION` y `station_orders()` (filtra por
  `location_id` de la estación del hub de cada región descargada). Con la tabla, el filtro pasa a ser «todas las
  estaciones habilitadas de esta región».
- `backend/api/arbitrage.py` → `STATION_BY_KEY` / `HUB_MARKET` (validación de `from`/`to` y nombres en la respuesta).
- `frontend/app/src/ArbitragePanel.tsx` → constante `HUBS` (lista del filtro): pasa a venir de
  `GET /api/arbitrage/stations`.

Lo que ya está preparado:

- `finance/arbitrage_fees.py` → `ArbitrageFees.broker_fee` ya es un dict **por estación**; aplicar
  `broker_fee_override` es completar ese dict (las estructuras tienen broker fee propio del dueño y no usan standings).
- `arbitrage_opportunities.shipping_cost` ya existe (nullable) y la tabla es nueva, sin datos históricos: las columnas
  de ruta se agregan con `ALTER TABLE ... ADD COLUMN` sin costo.
- El volumen diario usado en el modo B es el de la **región** (`item_status.volumen_diario_real`): para estaciones
  secundarias de una misma región sobreestima la demanda local. Definir el criterio antes de habilitarlas.

## Uso de base de datos del MVP (medido 2026-12-10, libros reales de los 5 hubs)

| Tabla | Filas | Tamaño | Crecimiento |
|---|---|---|---|
| `hub_order` (+ índice) | ~121k | ~7,8 MB | No crece: se reemplaza cada ciclo |
| `arbitrage_opportunities` (+ PK) | ~21k | ~4,4 MB | No crece: se reemplaza cada ciclo |
| `item_volume` | ~19k (una vez completa) | < 1 MB | Solo ítems nuevos |

- Base de prod en esa fecha: 1,49 GB, con 391 MB de páginas libres (el reemplazo por ciclo reutiliza páginas libres,
  así que el archivo no crece). Disco: 34 GB libres de 45 GB.
- Escritura: ~12 MB de páginas por ciclo (borrado + inserción), unos 3,5 GB/día de WAL con el cron cada 5 min.
- Escalado con más estaciones: `hub_order` crece aproximadamente lineal con las estaciones; los candidatos crecen con
  los pares N·(N−1) (5 estaciones = 20 pares; 10 estaciones = 90 pares ≈ 4,5× → ~95k filas, ~20 MB). Sigue siendo
  viable, pero el cálculo de la API para el modo B (1,2–1,5 s con 5 hubs) crecería en la misma proporción.
- Memoria de la API: ~28 MB por ciclo (libro + candidatos) más la caché de resultados, limitada a 100k filas
  (≈ 100 MB) en `RESULT_CACHE_MAX_ROWS`.
