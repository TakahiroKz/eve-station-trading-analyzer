# Guía técnica — EveMarket Screener

Referencia técnica del proyecto: arquitectura, módulos, datos, procesos programados, API, seguridad,
despliegue y desarrollo local. La presentación general está en el [README](../README.md); la operación del
día a día en [OPERATIONS.md](../OPERATIONS.md) y el flujo de trabajo (ramas, CI/CD, aprobaciones) en
[CONTRIBUTING.md](../CONTRIBUTING.md).

Estado de esta guía: 2026-12-10.

## 1. Stack

| Capa | Tecnología |
|---|---|
| Motores y API | Python 3.11, FastAPI, pandas, httpx |
| Base de datos | SQLite en modo WAL (`storage/market.db`) y una base aparte para cuentas (`storage/users.db`) |
| Frontend | React 19 + TypeScript + Vite, PWA instalable, i18n en 5 idiomas (en por defecto, es, de, fr, it) |
| Fuente de datos | ESI, la API oficial de CCP (`esi.evetech.net`); sin scraping |
| Contenedores | Una sola imagen Docker (API + frontend compilado + motores), publicada en GHCR |
| Producción | VM Oracle Cloud A1 (ARM), Docker Compose + cron del host |
| Borde | Cloudflare: túnel (sin puertos abiertos), caché, WAF y Cloudflare Access para las rutas privadas |
| Avisos | Bot de Telegram (solo para el dueño) |

## 2. Arquitectura

```
                       ESI (esi.evetech.net)
                                │
        ┌───────────────────────┼─────────────────────────┐
        ▼                       ▼                         ▼
 engine-market (*/5)     engine-history (:35)      engine-positions (*/5)
 scheduler/run.py        scheduler/run.py          scheduler/orders_run.py
 --prices-only           --history-only            órdenes propias del dueño
 órdenes → screening     histórico diario           vs. libro real → Telegram
 → arbitraje → rutas     → IndexNow diario
        │                       │                         │
        └───────────────► storage/market.db ◄─────────────┘
                                │      storage/users.db (cuentas EVE SSO)
                                ▼
                    evemarket-api (FastAPI, :8001)
          /api/* (JSON) · páginas SEO · sitemap · PWA estática
                                │
                     cloudflared (túnel) → Cloudflare
                                │
                         navegador / PWA
```

- **Una imagen, varios roles.** El contenedor `evemarket-api` sirve la API y el build estático de la PWA
  desde el mismo origen. Los motores son contenedores de un solo uso (`docker compose --profile cron run --rm`)
  que lanza el cron del host con `flock` para que nunca se solapen.
- **Una sola escritura por proceso.** Los motores escriben `market.db`; la API casi solo lee (salvo ajustes,
  analítica y escenarios). Las conexiones de la API usan `busy_timeout` para esperar a un motor en vez de fallar.
- **Mercados.** Cada mercado es una región de EVE (tabla `market`): Jita, Amarr, Dodixie, Rens y Hek. Las
  tablas por mercado llevan `market_id` en la clave. Ver «Mercados» en OPERATIONS.md para activar uno nuevo.

## 3. Mapa del código

| Carpeta | Contenido |
|---|---|
| `ingestion/` | Cliente ESI (paginación, rate limit, reintentos), OAuth EVE SSO (dueño, visitantes y personaje de servicio), mercados de estructuras, libro de una estación, rutas del arbitraje, perfil del jugador. |
| `analytics/` | Cálculo de negocio puro: actividad en días naturales, spread, rotación, volatilidad, demanda, filtro de órdenes basura (`sanity`), fórmulas EveCalculator, **clasificación** de estados, **puntaje 0-100** (`scoring`), elegibilidad y recomendación (`opportunity`), tendencia de precio y sus avisos, arbitraje, posición de órdenes propias. |
| `finance/` | Motor financiero EF-02 en `Decimal`, puro y determinista: comisiones, impuestos, recorrido del libro, beneficio, precios objetivo, capital, escenarios y perfil efectivo del jugador. Reglas con fuente en `docs/EF02_REGLAS_DE_COMISIONES.md`. |
| `scheduler/` | Motores: `run.py` (mercado e histórico), `orders_run.py` (posiciones), `arbitrage_job.py` (oportunidades de arbitraje), `indexnow_job.py` (aviso diario de URLs nuevas). |
| `storage/` | Esquema (`schema.sql`) y migraciones (`db.py`), base de usuarios (`users_db.py`), cifrado de tokens (`token_crypto.py`), registro de ajustes editables (`settings_registry.py`), estaciones de arbitraje. |
| `backend/api/` | FastAPI: rutas públicas (`main.py`), privadas (`private.py`), cuentas (`auth.py`, `me.py`), simulador (`finance.py`), Screener personalizado (`personalize.py`), arbitraje, analítica con consentimiento, páginas HTML para SEO (`pages.py`, `market_pages.py`, `market_item_pages.py`), IndexNow, endurecimiento (`security.py`, `seo.py`, `ratelimit.py`). |
| `frontend/app/` | PWA React: Screener (`App.tsx`), arbitraje (`ArbitragePage.tsx`), puntaje, simulador, comisiones propias, perfil, portada; textos en `src/i18n`. |
| `notifications/` | Eventos de dominio y despacho a Telegram, con cola duradera de reintentos (`outbox`). |
| `reporting/` | Registro Excel de oportunidades (modo local) e informe por consola de estados. |
| `scripts/` | Autorización OAuth, personaje de servicio, auditorías (clasificación, recomendación), pruebas de mutación, backup, watchdog, cron, IndexNow manual, administración de usuarios. |
| `tests/` | Suite de pytest (unas 890 pruebas): cada módulo, la API y las páginas SEO. |

## 4. Flujo de datos

### Ciclo de precios (cada 5 min, `--prices-only`)

1. Descarga las órdenes activas de cada región activa (páginas en paralelo, `ESI_ORDERS_WORKERS`).
2. Guarda una foto por ítem en `market_snapshot` (mejor compra/venta, profundidad, número de órdenes) y
   borra las fotos más viejas que `SNAPSHOT_RETENTION_HOURS`.
3. Calcula la actividad de 7 y 30 días desde `market_history`, filtra precios contaminados y evalúa cada
   ítem con EveCalculator.
4. Clasifica (`analytics/classification.py`), calcula puntaje y tendencia, y actualiza `item_status`. Cada
   cambio de estado queda en `item_status_history`. Los ítems que no se pudieron evaluar pasan a DESCARTADO
   con su motivo: ningún ítem conserva un estado viejo.
5. Arbitraje: con las órdenes de las estaciones de `arbitrage_stations` (y el mercado de las estructuras, leído
   con el personaje de servicio) calcula `arbitrage_opportunities`, con saltos y seguridad de ruta desde
   `arbitrage_route` (caché de 7 días).
6. Emite eventos (oportunidad nueva, cambio de tendencia) que se envían por Telegram.

### Histórico (cada hora en el minuto 35, `--history-only`)

- Baja el histórico diario de la ESI (publicado el día D-1 a las 11:05 UTC). Si el día ya está completo no
  hace nada; si detecta huecos en los últimos 30 días, los rellena solo.
- Al final, `run_indexnow` avisa a IndexNow de las URLs nuevas del sitemap, como mucho una vez al día.

### Posiciones (cada 5 min, `orders_run.py`)

Revisa las órdenes activas del dueño contra el libro real de cada ítem (cuántas órdenes van por delante y a
qué distancia), detecta ejecuciones y cierres, y avisa por Telegram solo cuando la posición cambia.

## 5. Clasificación y puntaje

- **Estados:** POTENCIAL, POTENCIAL_SIN_ORDENES, EN_OBSERVACION y DESCARTADO. La regla completa está en el
  docstring de `analytics/classification.py`. La auditoría independiente `scripts/audit_classification.py`
  (solo lectura) la corre el watchdog a diario.
- **Puntaje 0-100:** complementa a los estados sin cambiarlos. Pesos calibrados y explicación por componente:
  [PUNTAJE_OPORTUNIDADES.md](PUNTAJE_OPORTUNIDADES.md).
- **Umbrales editables:** se guardan en `app_settings` y se cambian desde la sección de ajustes privada
  (`storage/settings_registry.py` define cada uno, con su categoría y límites).

## 6. Base de datos

`storage/market.db` (esquema en `storage/schema.sql`, migraciones idempotentes en `storage/db.py` al arrancar):

| Tabla | Contenido |
|---|---|
| `market` | Mercados (región, sistema, orden, activo). |
| `item_type`, `item_category`, `item_volume` | Catálogo: nombre, grupo y categoría, volumen empaquetado. |
| `market_history` | Histórico diario por ítem y mercado. |
| `market_snapshot` | Fotos del libro por ciclo (retención limitada). |
| `item_status`, `item_status_history` | Estado vigente de cada ítem por mercado y su historial de cambios. |
| `opportunity_log` | Registro de oportunidades detectadas. |
| `trend_alert_state` | Estado de los avisos de tendencia. |
| `app_settings` | Umbrales y parámetros editables. |
| `character_order`, `character_order_closed`, `character_order_fill` | Órdenes del dueño, cerradas y ejecuciones. |
| `hub_order` | Libro de las estaciones de referencia. |
| `arbitrage_stations`, `arbitrage_opportunities` | Estaciones del arbitraje y oportunidades calculadas. |
| `arbitrage_route`, `solar_system` | Rutas seguras entre sistemas y seguridad de cada sistema. |
| `service_character` | Personaje de servicio para estructuras (refresh token cifrado). |
| `indexnow_url`, `indexnow_run` | URLs ya avisadas a IndexNow y última pasada. |
| `analytics_visit`, `analytics_visitor` | Métricas de uso con consentimiento. |

`storage/users.db` (aparte, para limitar el daño de una fuga): `user`, `user_token` (refresh token cifrado),
`user_session`, `user_profile`, `financial_scenario`. Los tokens se cifran con las claves de `USERS_ENC_KEYS`.

Backups diarios a Object Storage de Oracle (`scripts/backup_db.sh`, 03:17 UTC). Ver OPERATIONS.md.

## 7. Procesos programados (cron de la VM)

| Cuándo | Proceso |
|---|---|
| Cada 5 min | `engine-market`: ciclo de precios, screening y arbitraje. |
| Cada 5 min | `engine-positions`: órdenes propias. |
| Minuto 35 de cada hora | `engine-history`: histórico diario e IndexNow. |
| Cada 10 min | `scripts/healthcheck.sh`: watchdog (motores, API, túnel, histórico, auditoría diaria). |
| 03:17 UTC | `scripts/backup_db.sh`: backup de la base. |
| 03:30 UTC | Borrado de logs de más de 14 días. |

Instalación de las entradas: `scripts/setup_cron.sh`.

## 8. API y páginas

Rutas públicas (sin datos personales):

- `GET /api/summary`, `/api/markets`, `/api/schedule`, `/api/categories`, `/api/status-changes`.
- `GET /api/items` (filtros, orden y paginación; con parámetros de comisiones devuelve el Screener
  personalizado) y `GET /api/items/{type_id}` (detalle, histórico, puntaje, recomendación).
- `GET /api/arbitrage`, `/api/arbitrage/stations`, `/api/arbitrage/{type_id}`.
- `POST /api/finance/evaluate`, `/api/finance/compare` (simulador).
- `POST /api/analytics/ping` (solo con consentimiento).

Cuentas de visitantes (cookie de sesión, EVE SSO): `/api/auth/` + `login`, `callback`, `logout`, `forget`,
`me/export`; `/api/me/` + `profile`, `profile/refresh`, `profile/override`, `capital`, `scenarios`.
Apagadas si no están configuradas las variables `EVE_LOGIN_*`.

Rutas privadas del dueño, detrás de Cloudflare Access (`/api/private/*`): wallet, órdenes propias y sus
ejecuciones, ajustes de los motores, abrir un ítem en el cliente del juego, métricas de uso.

Páginas HTML generadas en el servidor para buscadores: `/items/{id}-{slug}` (una por ítem, todas
indexables), `/items`, portadas por mercado (`/jita/`, `/es/jita/`…, todas indexables), fichas por mercado
(`/amarr/items/{id}-{slug}` y el índice `/amarr/items`, en `market_item_pages.py`: el sitemap y los enlaces solo
incluyen los 400 ítems más operados de cada mercado distinto de Jita; `/jita/items/...` redirige a `/items/...`),
`/privacy`, `/sitemap.xml`, `robots.txt`, `llms.txt` y el archivo de clave de IndexNow.

## 9. Seguridad

- **Sin puertos abiertos:** la API escucha solo en `127.0.0.1`; todo entra por el túnel de Cloudflare.
- **Rutas privadas** protegidas por Cloudflare Access, con verificación del JWT de Access en la API.
- **Cabeceras de seguridad**, defensa CSRF en rutas que escriben, límite de peticiones por IP en `/api/*`,
  `X-Robots-Tag: noindex` en la API.
- **Contenedores endurecidos:** sistema de archivos de solo lectura, usuario sin privilegios,
  `no-new-privileges`.
- **Tokens de EVE** (dueño, visitantes, personaje de servicio) cifrados en reposo; nunca se envían al frontend
  ni se escriben en logs.
- **Visitantes:** la identidad sale solo del JWT firmado por CCP; permisos mínimos; borrado de datos a pedido.
- **Cadena de suministro:** imágenes base fijadas por digest, escaneo Trivy de la imagen y auditoría de
  dependencias en CI.

## 10. Despliegue

Push a `main` → CI (pytest + ruff, lint y build del frontend, Trivy) → build de la imagen multi-arquitectura
y push a GHCR → SSH a la VM: `git pull`, `docker compose pull`, `up -d api` → health check contra
`/api/summary`. Los motores usan la imagen nueva en su siguiente ejecución. Las migraciones de esquema se
aplican solas al arrancar (`init_db`). Detalles y rollback: CONTRIBUTING.md.

## 11. Configuración

Variables principales del `.env` (plantilla en `.env.example`; los valores reales nunca se versionan):

| Variable | Uso |
|---|---|
| `DB_PATH` | Ruta de `market.db` (`users.db` va al lado). |
| `ESI_BASE_URL`, `ESI_USER_AGENT` | Acceso a la ESI. |
| `MAX_INGEST_WORKERS`, `ESI_ORDERS_WORKERS` | Paralelismo de descarga. |
| `SNAPSHOT_RETENTION_HOURS` | Retención de las fotos del libro. |
| `ESI_SSO_*`, `ESI_REFRESH_TOKEN_PATH` | App SSO del dueño (wallet, órdenes, personaje de servicio). |
| `EVE_LOGIN_*`, `USERS_ENC_KEYS` | Inicio de sesión de visitantes y cifrado de sus tokens. |
| `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`, `TELEGRAM_NOTIFY_OPPORTUNITIES` | Avisos. |
| `ORACLE_BACKUP_PAR_URL` | Destino de los backups. |
| `POSITION_SIZE_PCT_OF_WALLET` | Tamaño de posición en el modo local. |

## 12. Desarrollo local

```bash
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt -r requirements-dev.txt
copy .env.example .env
python -m storage.init_db
python -m scheduler.run --backfill        # primera vez: histórico completo
python -m scheduler.run --prices-only     # ciclo de precios
python -m scheduler.run --rescreen-only   # recalcula sin llamar a la ESI
python -m scheduler.orders_run            # motor de posiciones
uvicorn backend.api.main:app --port 8001  # API
npm --prefix frontend/app install
npm --prefix frontend/app run dev         # PWA en localhost:5173 con proxy a :8001
```

Para leer el wallet propio en local: registrar una app en developers.eveonline.com con callback
`http://localhost:8765/callback`, poner `ESI_SSO_CLIENT_ID`/`ESI_SSO_CLIENT_SECRET` y correr
`scripts/authorize.py` (el inicio de sesión lo hace el propio jugador en la página de CCP).

El modo local de Windows (Programador de Tareas, `scripts/setup_task_scheduler.ps1`) está desactivado desde que
producción corre en la VM; ver OPERATIONS.md antes de reactivarlo, porque duplica los avisos.

## 13. Verificación

```bash
python -m pytest tests/ -q
python -m ruff check .
python -m pip_audit -r requirements.txt
npm --prefix frontend/app run lint
npm --prefix frontend/app run build
npm --prefix frontend/app audit --audit-level=high
```

Además hay pruebas de mutación por módulo (`scripts/*_mutation_check.py`) y auditorías de solo lectura sobre
producción (`scripts/audit_classification.py`, `scripts/audit_recommendation.py`).

## 14. Arbitraje: agregar una estación

Las estaciones están en la tabla `arbitrage_stations`, no en el código:

1. **ID de la estación.** NPC: `POST /universe/ids/` con el nombre (campo `stations`) y
   `GET /universe/stations/{id}/` para `system_id`. Estructura: el ID del enlace dentro del juego.
2. **Región y seguridad:** `GET /universe/systems/{system_id}/` y `GET /universe/constellations/{id}/`. Las
   estaciones NPC solo se calculan si su región es un mercado que se descarga.
3. **Estructuras:** hace falta el personaje de servicio con acceso de docking y de mercado
   (`docker compose run --rm engine-market python scripts/service_character.py login`, luego `check <id>`),
   `kind = 'structure'`, `requires_auth = 1` y un `broker_fee_override` obligatorio.
4. **Rol:** `source`, `destination` o `both`.
5. Insertar la fila; se aplica en el siguiente ciclo y `enabled = 0` la retira.

Diseño completo y limitaciones: [ARBITRAJE_ESTACIONES_Y_ESTRUCTURAS.md](ARBITRAJE_ESTACIONES_Y_ESTRUCTURAS.md).
