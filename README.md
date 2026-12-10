# EveMarket Screener

**Encuentra en minutos qué comprar y qué vender en los mercados de EVE Online.**

EveMarket Screener es una herramienta web gratuita para jugadores de EVE Online que comercian en los
grandes centros de comercio del juego (Jita, Amarr, Dodixie, Rens y Hek). Revisa todo el mercado cada
pocos minutos y señala qué productos dejan margen de verdad, después de comisiones e impuestos, y
cuáles conviene evitar.

Sitio: **https://evemarket-analyzer.online** · disponible en inglés, español, alemán, francés e italiano.

---

## El problema que resuelve

En EVE Online hay decenas de miles de productos y millones de órdenes de compra y venta. Ganar dinero
comerciando (lo que el juego llama *station trading*) significa comprar barato y vender caro en la misma
estación, pero hacerlo a mano tiene tres trampas:

- **Hay demasiado que mirar.** Nadie puede revisar a mano miles de productos varias veces al día.
- **Un margen grande puede ser falso.** Las comisiones e impuestos se comen buena parte de la ganancia, y a
  veces un precio está distorsionado por una sola orden absurda o por un producto que casi nadie compra.
- **El mercado cambia todo el tiempo.** Una oportunidad de hace una hora puede no existir ya.

EveMarket Screener hace ese trabajo de forma automática y muestra solo lo que tiene sentido.

## Qué ofrece

- **Screener de oportunidades.** Una lista de todos los productos de cada centro de comercio, clasificados
  en cuatro grupos fáciles de leer:
  - **Potencial**: el margen y la actividad del mercado acompañan.
  - **Potencial sin órdenes**: el margen existe, pero casi nadie lo está comprando todavía.
  - **En observación**: está en el límite; conviene esperar.
  - **Descartado**: hoy no vale la pena.
- **Puntaje de 0 a 100** para comparar oportunidades entre sí, con una explicación de por qué cada producto
  obtiene ese puntaje.
- **Ficha de cada producto**, con su precio en los cinco centros de comercio, la tendencia de la última semana
  y cuánto se opera al día.
- **Arbitraje entre estaciones.** Qué comprar en una estación para venderlo en otra, cuántos saltos hay que
  recorrer, cuánta ganancia deja cada salto y si la ruta pasa por zonas peligrosas.
- **Cálculo personalizado.** Cada jugador puede indicar sus habilidades y su capital, o conectar su personaje de
  EVE, para que las ganancias se calculen con sus comisiones reales.
- **Simulador financiero** para comparar escenarios de compra y venta antes de arriesgar dinero en el juego.
- **Uso desde el teléfono.** El sitio se puede instalar en la pantalla de inicio como si fuera una app.

## Cómo funciona

```
   Datos oficiales de EVE Online
              │
              ▼
   ┌──────────────────────────┐
   │  Motor de mercado        │   cada 5 minutos: precios y órdenes de los 5 centros
   │  (recolecta y analiza)   │   cada día: historial de ventas de cada producto
   └──────────────────────────┘
              │
              ▼
   ┌──────────────────────────┐
   │  Análisis                │   margen real tras comisiones, actividad del mercado,
   │                          │   tendencia, puntaje y clasificación
   └──────────────────────────┘
              │
              ▼
   ┌──────────────────────────┐
   │  Sitio web               │   Screener, fichas de producto, arbitraje y simulador
   └──────────────────────────┘
```

1. **Recolección.** Cada pocos minutos, el sistema descarga de la fuente oficial de EVE Online los precios y
   las órdenes de compra y venta de los cinco centros de comercio. Una vez al día descarga también el historial
   de ventas de cada producto.
2. **Análisis.** Para cada producto calcula cuánto quedaría de ganancia después de pagar comisiones e
   impuestos, cuánto se opera realmente, si el precio sube o baja, y si alguna orden extraña está distorsionando
   los números.
3. **Clasificación.** Con todo eso asigna el grupo (Potencial, En observación, etc.) y el puntaje. Cada producto
   se vuelve a evaluar en cada ciclo, así que nunca se muestra información vieja.
4. **Publicación.** Los resultados aparecen al momento en el sitio web, en el idioma de cada visitante.

Los datos vienen solo de la fuente oficial que el creador del juego pone a disposición del público; no se
copian datos de otros sitios.

## Arquitectura en pocas palabras

El proyecto tiene cuatro piezas que trabajan juntas:

| Pieza | Qué hace |
|---|---|
| **Motores automáticos** | Recolectan los datos del juego a intervalos fijos y ejecutan el análisis. |
| **Base de datos** | Guarda precios, historial, resultados del análisis y las preferencias de los jugadores conectados. |
| **Servidor del sitio** | Entrega los resultados al sitio web y genera una página por producto para los buscadores. |
| **Sitio web** | Lo que ve el jugador: Screener, fichas, arbitraje, simulador y su perfil. |

Todo corre en un único servidor en la nube, protegido detrás de un servicio de seguridad que filtra el tráfico.
Cada cambio en el proyecto pasa por pruebas automáticas antes de publicarse, y un vigilante revisa cada pocos
minutos que los motores sigan funcionando y avisa si algo falla.

## Requisitos

**Para usarlo:** solo un navegador web, en computadora o teléfono. No hace falta registrarse.

**Para conectar tu personaje (opcional):** una cuenta de EVE Online. El inicio de sesión se hace en la página
oficial del juego; el sitio nunca ve tu contraseña y solo pide permiso para leer lo necesario (habilidades
de comercio, reputación con las facciones y saldo).

**Para instalar el proyecto en un servidor propio:** un servidor con conexión a internet y una aplicación
registrada en el portal de desarrolladores de EVE Online si se quieren usar las funciones con personaje. Los
detalles están en la documentación técnica.

## Privacidad

- El Screener, las fichas y el arbitraje funcionan sin cuenta y sin datos personales.
- Las métricas de uso solo se recogen si el visitante las acepta en el aviso del sitio.
- Quien conecta su personaje puede desconectarlo y borrar sus datos en cualquier momento desde su perfil.

## Aviso

EveMarket Screener es un proyecto independiente, sin relación con CCP Games. EVE Online es una marca de
CCP hf. La información es orientativa y no constituye una recomendación de inversión.

## Documentación

- [Índice de la documentación](docs/README.md): guía técnica, operación, flujo de trabajo y documentos de
  diseño de cada módulo.
