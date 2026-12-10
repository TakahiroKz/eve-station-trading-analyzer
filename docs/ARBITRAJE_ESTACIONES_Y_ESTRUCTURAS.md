# Arbitraje: estaciones adicionales y estructuras de jugadores

**Estado (2026-12-10):** fase 1 (tabla, pares por rol, broker fee por estación, columnas de ruta,
`GET /api/arbitrage/stations`, filtros del front) y **fase 2 (estructuras con el personaje de servicio) implementadas**.
**Rutas implementadas** (ver «Rutas» al final). El requerimiento del dueño se copia tal cual.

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

## Fase 2: estructuras de jugadores (requerimiento)
- Diseña un fetcher `fetch_structure_orders(structure_id, token)` que use GET /markets/structures/{structure_id}
  con el scope `esi-markets.structure_markets.v1`, paginado, y que maneje: 403 (sin acceso de docking → marcar la
  estación como no disponible y loguear), 404 y los límites de error de la ESI.
- El token debe venir de un personaje de servicio configurado por el administrador (yo), no de los usuarios visitantes.
  Guarda el refresh token cifrado y nunca lo expongas al front.
- Documenta en el README cómo agregar una estación nueva (NPC o estructura): obtener su ID, verificar el acceso de
  docking si es estructura, fijar el broker fee y definir su rol.

---

## Implementación (fase 1)

| Pieza | Dónde |
|---|---|
| Tabla `arbitrage_stations` (+ `slug` y `label`, que no pedía el requerimiento: clave de la API y nombre corto) | `storage/schema.sql` |
| Siembra de los 5 hubs (INSERT OR IGNORE: no pisa cambios del administrador) | `storage/arbitrage_stations.py` → `seed_stations`, llamada desde `init_db` |
| Estaciones por región, omisiones con log (estructura / región no descargada) | `plan_stations` y `build_station_sink` (`scheduler/arbitrage_job.py`) |
| Pares según el rol, nunca origen = destino | `storage/arbitrage_stations.py` → `pairs` |
| Broker fee por estación con `broker_fee_override` | `finance/arbitrage_fees.py` (`fees_for`, `fees_from_skills`, `lowest_fees`) |
| Columnas `jumps`, `route_all_highsec`, `lowsec_systems`, `profit_per_jump` (vacías) | `storage/schema.sql` y migración en `storage/db.py` |
| `GET /api/arbitrage/stations` | `backend/api/arbitrage.py` |
| Filtros de origen y destino desde la API | `frontend/app/src/ArbitragePage.tsx` |

Detalles:

- Al deshabilitar una estación, el siguiente ciclo borra sus órdenes y oportunidades; la API deja de aceptarla en
  `from`/`to` (400) cuando carga el ciclo nuevo.
- Las estaciones que no son hubs usan, para el modo B, el volumen diario y el precio de 7 días de **su región**: la ESI
  no publica histórico por estación, así que en estaciones secundarias la demanda local queda sobreestimada.
- Con sesión, en estaciones que no son hubs el broker fee se calcula con las skills del jugador y standings 0 (no se
  conoce al dueño). Con `broker_fee_override`, ese valor manda para todos.
- `finance/hubs.py` sigue existiendo: tiene la corporación y la facción dueñas de cada hub, que el perfil EF-02 usa
  para los standings.

## Implementación de la fase 2

| Pieza | Dónde |
|---|---|
| `fetch_structure_orders(client, structure_id, token, budget)`: páginas, 403/404/401, límite de errores | `ingestion/structure_markets.py` |
| Personaje de servicio: guardado cifrado, refresh con rotación, verificación de firma, personaje y scope | `ingestion/service_character.py`, tabla `service_character` |
| Login por pegado de URL, `status`, `check <id>`, `remove` | `scripts/service_character.py` |
| Paso del ciclo tras las regiones: `collect_structures` | `scheduler/arbitrage_job.py`, llamado desde `scheduler/run.py` |
| Estructuras no disponibles (`unavailable_since`/`unavailable_reason`), reintento cada hora | `storage/arbitrage_stations.py` |

Diferencias con el diseño de abajo:

- Se eligió `unavailable_since` (y no `enabled = 0`) para no perder la configuración; mientras dura, la estructura no
  se calcula, la API no la acepta y sus datos se borran.
- Un fallo de red o un 5xx no la marca como no disponible: conserva su cálculo anterior, como un mercado que falló.
- La app SSO es la del dueño (`ESI_SSO_*`); `SERVICE_SSO_CLIENT_ID/SECRET/CALLBACK_URL` permiten usar otra.
- El login no levanta un servidor local: el administrador pega la URL de callback (sirve dentro del contenedor en la VM).
- El access token vive en memoria durante el ciclo; nunca se escribe ni se registra en el log.

## Diseño original de la fase 2

**Endpoint:** `GET /markets/structures/{structure_id}/?page=N`, con `Authorization: Bearer <access token>` y el scope
`esi-markets.structure_markets.v1`. Paginado con `X-Pages`, igual que `/markets/{region_id}/orders/`. Las órdenes
tienen el mismo formato que las de región, así que la salida pasa por `station_orders` y `StationSink` sin cambios.

**Firma propuesta** (en `ingestion/structure_markets.py`):

```python
class StructureUnavailable(Exception): ...      # 403: el personaje de servicio no tiene acceso de docking/mercado
class StructureNotFound(Exception): ...         # 404: la estructura ya no existe (destruida, ID mal copiado)

def fetch_structure_orders(client: EsiClient, structure_id: int, token: str) -> list[dict]:
    """Todas las páginas de órdenes de la estructura. Reutiliza EsiClient._get (respeta X-Esi-Error-Limit-Remain,
    reintenta 420 con Retry-After y 5xx con backoff). 403 → StructureUnavailable, 404 → StructureNotFound."""
```

**Flujo en el ciclo** (después del bucle de regiones, antes de `run_arbitrage`):

1. Obtener un access token del **personaje de servicio** (refresh token → token de acceso; caché en memoria hasta que
   vence). Si no hay personaje configurado, se omiten todas las estructuras con un solo aviso en el log.
2. Para cada estructura habilitada (`kind='structure'`), `fetch_structure_orders` y `sink.orders[structure_id] = ...`.
3. **403:** marcar la estación como no disponible (columna nueva `unavailable_since` o `enabled = 0` con
   `disabled_reason`; recomiendo la primera para no perder la configuración), log de advertencia y seguir con las
   demás. No reintentar en el mismo ciclo: los 403 cuentan contra el límite de errores de la ESI.
4. **404:** igual que 403, con otro motivo.
5. **Límite de errores:** si `X-Esi-Error-Limit-Remain` baja de un umbral (p. ej. 20), cortar las estructuras que
   falten en este ciclo y loguearlo, para no arriesgar el bloqueo de la IP, que también usa la descarga de regiones.
6. El volumen diario y el precio de 7 días de una estructura serán los de su región (mismo criterio que las estaciones
   NPC secundarias).

**Token del personaje de servicio:**

- Lo configura el administrador una sola vez con un login SSO aparte que pida solo
  `esi-markets.structure_markets.v1` (p. ej. `scripts/service_character.py login`). Nunca el token de un visitante.
- El refresh token se guarda cifrado con el mismo esquema que los usuarios (`storage/token_crypto.py`, AES-256-GCM
  con `USERS_ENC_KEYS` y el character_id como dato asociado), en una tabla propia `service_character`.
- Nunca sale por la API ni llega al front; los logs muestran solo el character_id.
- Si el refresh falla (token revocado), log de error y alerta del watchdog; las estructuras se omiten hasta que se
  vuelva a autorizar.

**Broker fee en estructuras:** lo fija su dueño y la ESI no lo publica. Se carga a mano en `broker_fee_override`
(si falta, la estructura no se habilita, porque el cálculo del modo B sería incorrecto). El sales tax es el mismo.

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

## Rutas (implementado)

| Pieza | Dónde |
|---|---|
| Ruta segura por par de sistemas: `GET /route/{origen}/{destino}/?flag=secure` (autopiloto «Más segura») | `ingestion/arbitrage_routes.py` |
| Caché `arbitrage_route` (sistemas, saltos, sistemas fuera de highsec), renovada cada 7 días; `solar_system` con la seguridad de cada sistema (se pide una vez) | `storage/schema.sql` |
| `refresh_routes` en cada ciclo, antes de `run_arbitrage`: solo llama a la ESI si falta o caducó una ruta (20 rutas y 70 sistemas entre los 5 hubs: ~10 s la primera vez) | `scheduler/run.py` |
| Columnas `jumps`, `route_all_highsec`, `lowsec_systems`, `profit_per_jump` rellenadas al guardar cada candidato | `scheduler/arbitrage_job.py` |
| API: `sort=jumps` / `sort=profit_per_jump` y filtro `highsec_only=true`; front: columnas Saltos e ISK/salto (⚠ si la ruta cruza low/null) y casilla «Solo rutas completamente en highsec» | `backend/api/arbitrage.py`, `ArbitragePage.tsx` |

Detalles:
- Highsec = seguridad ≥ 0.45 (EVE la muestra redondeada: 0.45 se ve como 0.5). `lowsec_systems` cuenta low **y** null.
- Estaciones en el mismo sistema: 0 saltos, sin llamada a la ESI; `profit_per_jump` queda vacío.
- Una ruta que falla conserva la anterior y se reintenta el ciclo siguiente; sin ruta, las columnas quedan vacías y el filtro highsec deja fuera ese par.
- Entre los 5 hubs NPC ninguna ruta segura cruza lowsec hoy (Jita → Amarr: 45 saltos). El aviso importa para estructuras o estaciones fuera de highsec.
- `shipping_cost` sigue sin lógica.
