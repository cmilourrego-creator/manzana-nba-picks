# Manzana NBA Picks

Análisis de props de la NBA con datos reales: líneas de DraftKings, estadísticas de ESPN, proyecciones por jugador y simulación de 10.000 partidos.

## Página (`index.html`)

- **Inicio**: lo más probable del día, rachas fuertes y partidos con su probabilidad de victoria.
- **Props**: todas las líneas con filtros por mercado, partido, lado, estilo (racha, constancia, tendencia) y orden.
- **Partidos**: ficha de cada juego (simulación del marcador, cara a cara, jugadores) y lesiones.
- **Mis picks**: picks guardados en el navegador; se califican solos con el resultado real.
- **Rendimiento**: historial público de cada estrategia y calibración de las probabilidades.

Las probabilidades salen de la cuota sin comisión, porque en las pruebas es lo que mejor acierta. El modelo propio (minutos, ritmo, defensa del rival por posición) se muestra como análisis. No se usa para marcar "valor" mientras no demuestre ventaja con datos fuera de muestra.

## Datos (`scripts/build_data.py`)

Es un script en Python sin dependencias que ejecuta la acción `.github/workflows/datos.yml` varias veces al día. Genera estos archivos:

- `data/d/AAAAMMDD.json`: el día con partidos, jugadores, líneas, proyecciones y resultados (se guardan 45 días).
- `data/hoy.json`, `data/fechas.json` y `data/rendimiento.json`.
- `data/boxes.json`: caché de box scores.

Cada día se proyecta solo con partidos anteriores a esa fecha. Cuando un partido empieza, se congelan las cuotas de antes del juego.

Para regenerar los datos localmente: `python3 scripts/build_data.py --backfill 3`.
