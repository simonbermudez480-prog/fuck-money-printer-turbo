# fuck-money-printer-turbo

**Documentales cortos de historia que comprueban los datos antes de abrir la boca.**

[English](README.md) · Español

![Fragmentos de tres videos: una historia, un «¿Quién soy?» y un «Mito o verdad»](docs/sample.webp)

Aplicación de escritorio para Windows que convierte un tema en un video documental listo para Shorts, Reels y TikTok (o en horizontal para YouTube). Escribes de qué va, pulsas un botón y lo revisas antes de publicarlo.

## Por qué se llama así

No me gustó MoneyPrinterTurbo, así que hice el mío.

Para ser justos: [MoneyPrinterTurbo](https://github.com/harry0703/MoneyPrinterTurbo) funciona en Windows, macOS y Linux, habla muchos idiomas y se conecta con muchas más cosas. Si quieres un video de cualquier tema en minutos, usa ese. Este hace una sola cosa: documentales verticales a partir de un artículo de enciclopedia y fotos de archivo reales. No comparte código con él ni tiene relación con sus autores.

## Instalarla

1. Descarga el ZIP de [Releases](https://github.com/simonbermudez480-prog/fuck-money-printer-turbo/releases/latest) y descomprímelo en una ruta corta, como `C:\docs`.
2. Doble clic en `instalar.bat`: instala Python si no lo tienes, las librerías y FFmpeg. Ocupa unos 3 GB.
3. Consigue gratis una [clave de Gemini](https://aistudio.google.com/apikey) y pégala en el archivo `.env`, después de `GEMINI_API_KEY=`. Las demás claves son opcionales y están explicadas ahí mismo.
4. Abre *Videos Educativos*.

Windows avisará de que el programa no está firmado. También puedes compilarlo tú, como se explica más abajo.

## Usar la aplicación

1. Abre **`Videos Educativos.exe`** (o `Abrir_Videos_Educativos.bat`).
2. **Crear:** elige el tipo de video, escribe el tema, elige formato y duración, y pulsa *Crear video*. Lo que tarda depende sobre todo de lo ocupados que estén los servicios gratuitos: en las pruebas, un video de un minuto salió en unos 11 minutos.
   - **Tipos de video:** *Historia* (un giro y una pregunta final), *¿Quién soy?* (pistas de la más difícil a la más fácil; la cara y el nombre salen al final), *Mito o verdad* (preguntas con su veredicto) y *Ranking* (cuenta atrás hasta el número 1, de 3 a 7 puestos). Cada uno tiene su voz, su música y su color.
   - Con *Leer y corregir el guion antes de grabarlo*, se para con el guion escrito. Ves lo que el verificador cambió o no encontró en el artículo y las frases en las que un **espectador de prueba** se habría ido, corriges lo que quieras y pulsas *Grabar y montar*. Si no lo revisas, esas frases se quitan solas mientras el video no quede demasiado corto.
   - Si ya hay un video en marcha, el siguiente se añade a la **cola**. Se crean de uno en uno y la cola se guarda aunque cierres la aplicación; se detiene sola si fallan dos seguidos.
   - *Buscar ideas para mi canal* propone temas parecidos a tus videos más vistos, sin repetir y con artículo y fotos comprobados.
   - *Buscar gente de allí* propone personas del siglo XX que en su estado aún se recuerdan, para videos de 2 min 30.
3. Al terminar se abre el video con su **vista previa inmediata**. Desde ahí puedes:
   - cambiar el titular, la música y el color;
   - pulsar una escena para saltar a ella y cambiar su imagen: buscar una foto o un video, crearla con IA, usar una foto o un video tuyos o contarla sin imagen;
   - cambiar lo que dice la voz en una escena o **el tono** con que lo dice (grave, con tensión, con ironía…): se regraba solo esa frase, con la misma voz;
   - elegir entre **tres comienzos** con distinta frase, titular e imagen. Se ven dibujados como quedarían; pasa el ratón por encima para verlos en marcha;
   - cambiar o quitar los **sonidos de fondo**: campanas, caballos, lluvia, un tren… Los pone la aplicación donde se oirían de verdad;
   - crear el MP4 de nuevo si has cambiado algo;
   - **publicar** en YouTube, Instagram y TikTok, al momento o en la fecha y hora que elijas. Nada se publica sin que lo pulses.
   - ver lo que señala el **revisor**, que mira cada video terminado: fotos que no encajan con la frase, marcas de agua y faltas de ortografía. Cada aviso lleva su arreglo al lado. También se equivoca: mira el video entero antes de publicarlo;
   - quitar una a una las fotos y los videos de una escena, o *Buscar más fotos y videos* para que se repitan menos;
   - en los de tipo Historia, *Crear otro comienzo*: otra versión con otra primera frase y otro titular. Publica las dos como prueba en Instagram, que las enseña primero a quien no te sigue, y quédate con la que retiene más;
   - ver **dónde se va la gente**: el tiempo medio en cada red y, con YouTube conectado, en qué escena se pierde más público.
4. **Hoy:** elige cuántos videos quieres (de 1 a 3) y pulsa *Crear*. La aplicación busca los temas y los tipos sin repetir, los crea y le da a cada uno su mejor hora según tus resultados. Mira cada video, marca *Visto bueno* y pulsa *Programar*: salen solos, aunque apagues el equipo. Puedes cambiar la hora o el tema, y añadir videos que ya tenías hechos.
5. **Comentarios:** la aplicación lee los de tus videos, aparta los que merecen respuesta (corrigen un dato, lo vivieron, preguntan, piden más o proponen un tema) y te prepara una con lo que dice el artículo. Corrígela, marca *Visto bueno* y pulsa *Responder*.
   - Con **Respuestas automáticas** encendido, contesta ella mientras está abierta: cada hora lee lo nuevo y responde a 10 personas como mucho, una vez a cada una en cada video. Una IA escribe, otra lo revisa, y lo delicado (muertes, familia, enfados, datos que no cuadran) te lo deja a ti con el motivo. Viene apagado. Al apagarlo se detiene al momento, y *Ya contestadas* guarda todo lo que se dijo en tu nombre.
6. **Biblioteca:** todos los videos, con sus enlaces. **Resultados:** vistas, parte vista y compartidos de cada video en cada red, los que no llegaron y, cuando publiques más de un tipo, cuál funciona mejor. **Ajustes:** conexión con YouTube y Facebook, claves, espacio en disco y aspecto claro u oscuro.

Mientras se crea un video puedes retocar y publicar los que ya están hechos.

## Cómo se hace un video

| Paso | Dónde | Qué ocurre |
|---|---|---|
| Documentación | `src/research.py` | Artículo de Wikipedia completo y fotos con licencia libre |
| Tipo de video | `src/formats.py` | Escaleta, reglas de escritura, revisión, voz y tono de cada tipo |
| Guion | `src/script_generator.py`, `src/script_review.py` | Primero el ángulo y la escaleta, luego el guion; cada frase se contrasta con la referencia y se corrige |
| Espectador de prueba | `src/viewer.py` | Lee el borrador sin conocer la historia y dice dónde se iría. El guionista corrige con sus notas |
| Tono y sonidos | `src/direction.py`, `assets/sonidos/` | Cómo se dice cada escena y qué se oye de fondo. Se elige de dos listas cortas; un sonido no aparece antes de que existiera |
| Voz y subtítulos | `src/voice_synthesizer.py`, `src/audio_processor.py` | Gemini TTS con un tono por tramo y sincronización por palabra con Whisper |
| Imágenes | `src/image_generator.py`, `src/quality_gate.py` | Archivo, stock o IA. Una imagen que no corresponde no se enseña nunca |
| Más fotos | `src/more_photos.py` | Dos o tres por escena cuando las hay y caben, con la misma revisión y sus créditos |
| Clips de video | `src/clips.py`, `src/filmoteca.json` | Películas de dominio público rodadas en Venezuela, con su lugar y su año en pantalla, y clips de stock para lo que se ve igual hoy que entonces |
| Montaje | `estudio/` (Rust) | Cámara 3D, mapas de satélite, rótulos, música, efectos y MP4 |
| Revisor final | `src/final_review.py`, `src/spelling.py` | Mira un fotograma de cada foto del video terminado y relee los textos. Avisa; no bloquea |
| Videos del día | `src/daily.py` | Temas, tipos y horas. Las horas salen de los resultados y cambian con ellos |
| Publicación | `src/youtube_uploader.py`, `src/buffer_publisher.py`, `src/social_copywriter.py` | Textos y envío: YouTube con su propia API; Instagram, TikTok y Facebook por Buffer |
| Comienzos | `src/variants.py` | Tres maneras de empezar para elegir una, o una segunda versión para probar las dos en Instagram |
| Comentarios | `src/comments.py`, `src/openrouter.py` | Los lee, los clasifica y prepara respuestas. Una segunda IA (OpenRouter) decide cuáles pueden salir solas. Se envían con pausas |
| Resultados | `src/results.py`, `src/audience.py`, `src/topic_ideas.py` | Si cada red publicó el video de verdad, sus cifras y las ideas para los siguientes |

### El motor (`estudio/`)

Un solo ejecutable en Rust que es a la vez la aplicación y el motor de video. La vista previa y el MP4 salen del mismo código, así que lo que ves es lo que se publica.

- `vision.rs` mide la profundidad de cada foto (Depth Anything V2 Small, en tu equipo) para mover la cámara dentro de ella.
- `director.rs` corta en planos de 2 a 3 segundos y decide cámara, rótulos y transiciones. Si una escena no tiene foto fiable, la cuenta con un mapa, una cifra o la propia frase. No rotula un lugar o una fecha que la foto no respalde y avisa de las imágenes creadas con IA.
- `geo.rs` localiza los lugares y baja las imágenes de satélite de la NASA.
- El video **enlaza con su principio**: los últimos segundos vuelven a la imagen con la que abre y el último fotograma es el primero, para que al repetirse no se note el corte.
- `sound.rs` compone la música y los efectos, coloca los sonidos de fondo unos 15 dB por debajo de la voz y mezcla a -14 LUFS. Para usar los tuyos, deja archivos en `assets/music/<tono>/` o `assets/sfx/<efecto>.wav`.
- `ui/engine.js` y `ui/shaders.js` dibujan cada fotograma con la tarjeta gráfica. `ui/app.js` es la interfaz.

Para recompilar tras un cambio (hace falta [Rust](https://rustup.rs)):

```powershell
powershell -ExecutionPolicy Bypass -File estudio/compilar.ps1
```

Para retocar la interfaz sin recompilar, abre la aplicación con la variable `ESTUDIO_UI` apuntando a `estudio/ui`. Para probar sin tocar tus videos, `ESTUDIO_WORK_DIR` le da otra carpeta de trabajo a la aplicación y a Python.

## Desde la terminal

```bash
python main.py --topic "Simón Rodríguez, el maestro de Bolívar"              # vertical, un minuto
python main.py --topic "El Vasa" --aspect-ratio 16:9 --duration-minutes 2.6   # horizontal
python main.py --topics-file temas.txt                                        # varios seguidos
python main.py --reassemble-job CARPETA                                       # volver a montar
python main.py --topic "5 inventos venezolanos" --format ranking              # otros tipos: quien, mito
python main.py --topic "El Vasa" --review-script                              # parar con el guion escrito
python main.py --continue-job CARPETA                                         # grabar y montar ese guion
python main.py --rewrite-scene CARPETA 3 --text "La frase nueva."             # regrabar una sola frase
python main.py --rewrite-scene CARPETA 3 --text "La misma." --tone grave       # la misma frase con otro tono
python main.py --more-starts CARPETA                                           # otras dos maneras de empezar un video hecho
python main.py --add-sounds CARPETA                                            # sonidos de fondo en un video hecho
python main.py --publish-job CARPETA --publish-at 2027-01-05T18:00            # programar
python main.py --sync-results                                                 # estado y cifras de lo publicado
python main.py --day plan 2                                                    # temas, tipos y horas de hoy
python main.py --publish-day --publish-platforms instagram tiktok              # programar los que tienen el visto bueno
python main.py --more-photos CARPETA                                           # más fotos y clips en un video hecho
python main.py --search-scene CARPETA 3 --query "mercado de Caracas" --clip    # un clip para una escena
python main.py --new-opening CARPETA                                           # otra versión con otro comienzo
python main.py --sync-comments                                                 # leer comentarios y preparar respuestas
python main.py --answer-comments                                               # una ronda automática, si está encendido en la aplicación
python main.py --review-video CARPETA                                          # que el revisor mire un video terminado
python main.py --suggest-topics                                               # ideas según tus resultados
python main.py --suggest-topics --state Zulia                                  # personas que allí aún se recuerdan
```

Para añadir otra película de dominio público a la filmoteca, `python catalogar_pelicula.py --help`. Separa sus planos, los describe y deja una hoja con el principio, la mitad y el final de cada uno: compruébala a ojo y borra del archivo los que no valgan. El lugar solo se anota si lo dice la película.

Los sonidos de fondo están en `assets/sonidos/catalogo.json`, con su autor, su licencia y su página. Son grabaciones reales de [Work With Sounds](https://commons.wikimedia.org/wiki/Category:Work_With_Sounds) (CC BY 4.0), del Servicio de Parques Nacionales de Estados Unidos (dominio público) y de Wikimedia Commons (dominio público o CC0). Los que piden crédito se añaden solos al texto de cada publicación.

`--render-engine` admite también los motores anteriores, `motion_html` y `ffmpeg`.

## Pruebas

```bash
python -m unittest discover -s tests
cargo test --release --manifest-path estudio/Cargo.toml
```

Las pruebas no necesitan claves ni internet. Todas las opciones de la terminal: `python main.py --help`.

## Conectar YouTube (una sola vez)

Desde el 28 de diciembre de 2026, el plan gratuito de Buffer no publica en YouTube. Con tu propia clave, los videos salen directamente. Los pasos están en *Ajustes*, con sus botones:

1. En el [modo personal de Google](https://console.cloud.google.com/auth/overview/personal), con la cuenta de tu canal, elige **Desktop app**, acepta las condiciones y descarga el JSON. En este modo el permiso no caduca a los siete días ni aparece el aviso de aplicación sin verificar.
2. En ese mismo proyecto, activa [YouTube Data API v3](https://console.cloud.google.com/apis/library/youtube.googleapis.com) y [YouTube Analytics API](https://console.cloud.google.com/apis/library/youtubeanalytics.googleapis.com), que dice en qué segundo se va la gente.
3. Elige el archivo descargado en *Ajustes*. Se guarda como `client_secrets.json`, que Git ignora.
4. Pulsa *Conectar mi canal* y acepta los tres permisos: subir videos, ver sus datos y ver sus estadísticas.

## Licencia

[MIT](LICENSE). Las fuentes, los sonidos, las películas y las fotos de la muestra son de sus autores: [CREDITS.md](CREDITS.md).
