# Manzana NBA Picks

App de picks NBA By Camilo Urrego. Datos: ESPN. Separada de manzanabasket.com (que no tiene apuestas). +18.

## Proyecciones (`proyecciones.html`)

Panel con proyecciones por jugador ajustadas al rival, líneas reales de DraftKings (vía ESPN), simulaciones de 10.000 partidos, defensa del rival por posición, cara a cara de equipos y lesiones.

- `scripts/build_data.py` descarga de ESPN los box scores de la temporada (caché en `data/boxes.json`), las cuotas, los props y las lesiones, y genera `data/hoy.json`. Solo usa Python estándar.
- `.github/workflows/datos.yml` lo corre varias veces al día y guarda los datos (los horarios solo se activan en la rama principal; también se puede lanzar a mano desde Actions).
- Modelo: ritmo por minuto del jugador (con más peso a lo reciente) × minutos proyectados, ajustado por defensa del rival vs su posición, ritmo del partido y local/visita. La simulación mezcla una binomial negativa con el remuestreo de sus propios partidos, y la proyección final se combina con lo que implica la cuota (el modelo pesa hasta 60% según los partidos jugados).
