# EveMarket Screener

Screener de **station trading** para EVE Online, enfocado en The Forge (Jita,
región `10000002`). Ingresa datos de mercado directamente desde la **ESI**
(API oficial de CCP Games — no scraping), calcula demanda, rotación, volumen,
volatilidad y spread por ítem, aplica las fórmulas de **EveCalculator** para
evaluar oportunidades de compra-venta en estación, y clasifica cada ítem en:

- **POTENCIAL** — spread, liquidez y actividad real de mercado (7 días naturales) cumplen. Se
  registra automáticamente en Excel y dispara una alerta de Telegram.
- **POTENCIAL_SIN_ORDENES** — spread y liquidez cumplen, pero el histórico de
  transacciones ejecutadas es demasiado bajo (poco volumen o pocas operaciones/día):
  no hay evidencia de flujo real de compradores. No se registra como oportunidad.
- **EN_OBSERVACIÓN** — borderline, se necesita más historial.
- **DESCARTADO** — spread en pérdida, liquidez inviable, precio de snapshot
  contaminado por una orden basura, o ítem que no se puede evaluar: le falta un lado del
  libro (sin órdenes de compra o de venta) o no tuvo operaciones en los últimos 30 días.

La actividad (volumen y operaciones por día) se mide en **días naturales** hasta el último día
publicado por la ESI, con 0 en los días sin operaciones (`analytics/activity_window.py`); un ítem
más nuevo que la ventana se divide entre los días que lleva existiendo. Ningún ítem conserva un
estado viejo: todos se reevalúan en cada ciclo. `scripts/audit_classification.py` lo comprueba
(auditoría independiente, solo lectura) y el vigilante la corre a diario.

Dos motores separados, cada uno con su propia tarea programada de Windows: el de
**mercado** corre cada 5 minutos en producción (órdenes + screening; el histórico diario de ESI va en un proceso aparte, una vez al día) y cada 4 horas en el modo local de Windows; el de **posiciones** corre cada
5 minutos (revisa tus órdenes activas contra el libro de órdenes real y notifica solo
cuando cambia tu posición). Se puede consultar por consola, por una API REST, o por
una PWA instalable en el teléfono.

## Arquitectura

```
ESI (esi.evetech.net)
   │  cliente HTTP (paginación, rate-limit, sin scraping)
   ▼
ingestion/                → cliente ESI + OAuth (EVE SSO) para leer wallet/órdenes del personaje
storage/                   → SQLite (histórico, snapshots, clasificación vigente, órdenes propias)
analytics/                 → métricas de mercado + motor EveCalculator + clasificación + posición de órdenes
reporting/                 → registro Excel (fórmulas, append-only)
notifications/             → alertas de Telegram (componente compartido por ambos motores)
scheduler/run.py           → motor de MERCADO: precios y cálculos cada 5 min (--prices-only), histórico diario (--history-only)
scheduler/orders_run.py    → motor de POSICIONES, cada 5 min (tus órdenes vs. libro de órdenes real)
backend/api/               → API REST de solo lectura (FastAPI) sobre la SQLite
frontend/app/              → PWA (React) que consume la API — instalable en el teléfono
scripts/                    → autorización OAuth + registro de ambas tareas programadas de Windows
```

## Requisitos

- Python 3.11+
- Node.js 18+ / npm (solo si vas a tocar la PWA)
- Windows (la automatización usa el Programador de Tareas; el resto es portable)
- Una cuenta de EVE Online y, opcionalmente, una app registrada en
  [developers.eveonline.com](https://developers.eveonline.com/applications) para leer
  tu wallet (no es obligatorio: sin ella, el pipeline usa un volumen de referencia fijo)

## Instalación

```bash
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
copy .env.example .env
```

Editá `.env` con tus valores. Como mínimo no hace falta tocar nada para correr el
screening de mercado — los defaults apuntan a The Forge y a rutas locales. Para
wallet/Telegram/Sheets, ver la sección de cada uno más abajo.

```bash
python -m storage.init_db
```

## Uso básico

```bash
python -m scheduler.run --backfill      # primera vez: trae histórico completo (~1 año)
python -m scheduler.run                 # corridas siguientes: actualiza y reclasifica
python -m scheduler.run --rescreen-only # solo re-evalúa lo ya guardado, sin golpear la ESI
python -m scheduler.orders_run          # motor de posiciones: revisa tus órdenes activas ahora
python -m reporting.status_report       # conteo de ítems por categoría
python -m reporting.status_report --detail POTENCIAL   # lista completa, ordenada por volumen real
```

## Wallet (dimensiona el volumen de compra según tu ISK)

Sin esto, el pipeline usa un volumen de referencia fijo (100 unidades). Con esto,
usa el 10% de tu wallet real / precio de compra de cada ítem.

1. Registrá una app en developers.eveonline.com con Callback URL
   `http://localhost:8765/callback` y el scope `esi-wallet.read_character_wallet.v1`.
2. Poné `ESI_SSO_CLIENT_ID` / `ESI_SSO_CLIENT_SECRET` en `.env`.
3. Corré una vez:

```bash
.venv\Scripts\python.exe scripts\authorize.py
```

Te abre el navegador para que inicies sesión **vos mismo** con tu cuenta de EVE — el
script nunca toca tus credenciales de juego. Guarda un `refresh_token` local y no hay
que repetirlo salvo que lo revoques.

## API REST

```bash
uvicorn backend.api.main:app --port 8001
```

- `GET /api/summary` — conteos por categoría + wallet
- `GET /api/items?status=POTENCIAL&sort=volumen_diario_real&order=desc` — lista
  (por defecto ordenada por volumen real, ROI como desempate)
- `GET /api/items/{type_id}` — detalle: histórico, snapshot, oportunidad
- `GET /api/status-changes` — últimos cambios de categoría

## PWA (web + móvil, un solo código)

```bash
npm --prefix frontend/app install     # una vez
npm --prefix frontend/app run dev     # desarrollo, localhost:5173 (proxy a la API en :8001)
npm --prefix frontend/app run build   # build de producción → frontend/app/dist
```

Se instala en la pantalla de inicio del teléfono desde el navegador (Chrome/Safari →
"Agregar a pantalla de inicio"), sin tienda de apps. El service worker que la hace
instalable **solo se activa en el build de producción** — en `npm run dev` no cachea
nada, así los cambios se ven al instante.

## Automatización (Windows Task Scheduler)

```bash
scripts\setup_task_scheduler.ps1   # registra la tarea, corre cada 4 horas
```

No superpone corridas (`MultipleInstances=IgnoreNew`). Logs diarios en
`logs\scheduler_YYYY-MM-DD.log`. Ver [OPERATIONS.md](OPERATIONS.md) para comandos de
consulta/parada y el resto del manual operativo (Telegram, verificación).

## Notificaciones (opcionales)

- **Telegram**: bot vía @BotFather → `TELEGRAM_BOT_TOKEN` / `TELEGRAM_CHAT_ID` en `.env`.

Sin configurar, Telegram degrada sin romper el pipeline.

## Verificación

```bash
python -m pytest tests/ -q
python -m ruff check .
python -m pip_audit -r requirements.txt
npm --prefix frontend/app audit --audit-level=high
npm --prefix frontend/app run build
```

## Arbitraje: agregar una estación

Las estaciones del módulo de arbitraje están en la tabla `arbitrage_stations` (no en el código). Para agregar una:

1. **Obtener su ID.**
   - NPC: buscar el nombre en `POST https://esi.evetech.net/latest/universe/ids/` (campo `stations`) y confirmar con
     `GET /universe/stations/{id}/` (de ahí salen `system_id` y el dueño).
   - Estructura: el ID aparece en el enlace de la estructura dentro del juego (o con
     `GET /universe/structures/{id}/`, que pide un token con acceso).
2. **Región y seguridad:** `GET /universe/systems/{system_id}/` (`security_status`, `constellation_id`) y
   `GET /universe/constellations/{id}/` (`region_id`). Las estaciones NPC solo se calculan si su región es uno de los
   mercados que se descargan (tabla `market`); si no, el job la omite y lo deja en el log.
3. **Estructuras:** hace falta el personaje de servicio (una vez) y que tenga acceso de docking y de mercado:

   - La app SSO del dueño (`ESI_SSO_CLIENT_ID`) debe tener habilitado el scope `esi-markets.structure_markets.v1`
     en developers.eveonline.com.
   - En la VM, `cd ~/app` y autorizar el personaje (pega la URL a la que EVE te redirige; el token se guarda
     cifrado):
     `docker compose run --rm engine-market python scripts/service_character.py login`
   - Probar el acceso antes de habilitarla:
     `docker compose run --rm engine-market python scripts/service_character.py check <structure_id>`
   - `status` muestra el personaje, el último refresh y el último error; `remove` lo borra.
   - Fila con `kind = 'structure'`, `requires_auth = 1` y `broker_fee_override` (sin él no se calcula).
   - Si la ESI responde 403 (sin acceso) o 404 (no existe), la estructura queda no disponible (`unavailable_since`,
     `unavailable_reason`), sus datos se borran y se reintenta cada hora.
4. **Broker fee:** en estaciones NPC se calcula con las skills y los standings del jugador; `broker_fee_override`
   (por ejemplo `0.015` = 1,5 %) lo fija para todos. En estructuras es obligatorio, porque lo decide su dueño.
5. **Rol:** `source` (solo se compra ahí), `destination` (solo se vende ahí) o `both`.
6. Insertar la fila, por ejemplo:

   ```sql
   INSERT INTO arbitrage_stations (station_id, slug, label, name, system_id, region_id, security, kind, is_hub, role,
                                   broker_fee_override, requires_auth, enabled)
   VALUES (60003754, 'perimeter', 'Perimeter', 'Perimeter II - Moon 1 - Caldari Navy Assembly Plant',
           30000144, 10000002, 0.949, 'npc_station', 0, 'both', NULL, 0, 1);
   ```

   El cambio se aplica en el siguiente ciclo de mercado (cada 5 min); `enabled = 0` la saca y borra sus datos.
   Diseño y limitaciones: [docs/ARBITRAJE_ESTACIONES_Y_ESTRUCTURAS.md](docs/ARBITRAJE_ESTACIONES_Y_ESTRUCTURAS.md).

## Documentación adicional

- [OPERATIONS.md](OPERATIONS.md) — manual operativo día a día (comandos, logs, troubleshooting)
