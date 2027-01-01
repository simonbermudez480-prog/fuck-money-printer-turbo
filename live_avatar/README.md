# El Cronista IA · Directos Interactivos 9:16 en TikTok LIVE

Sistema interactivo **«Trivia y Duelos Históricos»** impulsado por **Gemini Live Audio** (`gemini-2.5-flash-native-audio-latest`), **TikTokLive**, **Wikipedia + Cloudflare AI** y tu catálogo histórico — diseñado para ejecutarse directo en **TikTok LIVE Studio** sin necesidad de OBS, VTube Studio ni cables virtuales.

---

## Seguridad de audio: tu micrófono NO se escucha

- La aplicación **nunca accede ni graba el micrófono de tu PC**.
- Todo el sonido (voz de El Cronista IA, música ambiental suave con *ducking* y efectos de regalo) se reproduce únicamente dentro de la pestaña web `/stage`.
- **En TikTok LIVE Studio**: silencia (*Mute*) el micrófono de tu PC en el mezclador y captura el navegador donde está abierto `/stage` (como fuente de **Enlace / Navegador** o captura de ventana).

---

## Arranque rápido

### 0. Instalar lo que necesita (una vez, después de `instalar.bat`)
```bash
.venv\Scripts\python -m pip install -r live_avatar/requirements.txt
```

### 1. Abrir la sala de control y el escenario
Haz doble clic en **`Abrir_Live_IA.bat`** o ejecuta en consola:
```bash
python -m live_avatar.live_bridge --open-control
```

Esto inicia el servidor local con dos páginas:
- **Escenario `9:16` (para capturar en vivo)**: `http://127.0.0.1:8765/stage`
- **Panel de Control + Simulador Local**: `http://127.0.0.1:8765/control`

### 2. Probar ANTES de transmitir (Simulador)
En `/control`, usa la sección **3. Simulador Local** para probar:
- Comentarios y votos (`A`, `B`, `C`, o `1` / `2` en Duelos)
- Pedidos del Oráculo (`!tema Simón Bolívar`)
- Regalos (`Rosa 1💎`, `Corazón 10💎`, `Galaxia 1000💎`)
- Botón de emergencia **`SILENCIAR IA (PANIC)`**

### 3. Configurar TikTok LIVE Studio (`1080 × 1920`)
1. Abre **TikTok LIVE Studio** en formato **Vertical (9:16)**.
2. En **Fuentes**, agrega **Enlace / Navegador** apuntando a:
   `http://127.0.0.1:8765/stage`
   con resolución `1080 × 1920` (el escenario respeta las zonas seguras superior e inferior para el encabezado y chat nativo de TikTok).
3. En el **Mezclador de audio**, silencia tu **Micrófono** físico.
4. Inicia tu directo en TikTok y en `/control` escribe tu `@usuario` y pulsa **Conectar Chat**.
