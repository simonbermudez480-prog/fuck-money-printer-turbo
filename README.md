# fuck-money-printer-turbo

**Short history documentaries that check their facts before they open their mouth.**

English · [Español](README.es.md) · [![tests](https://github.com/simonbermudez480-prog/fuck-money-printer-turbo/actions/workflows/tests.yml/badge.svg)](https://github.com/simonbermudez480-prog/fuck-money-printer-turbo/actions/workflows/tests.yml)

![Excerpts from three videos: a story, a "Who am I?" riddle and a "Myth or true" verdict](docs/sample.webp)

<sub>Excerpts from three videos made with it: a story, a "Who am I?" riddle and a "Myth or true" round. The pictures are real archive material, except the blurred silhouette, which is AI. The narration is in Spanish.</sub>

## Why the name

I didn't like MoneyPrinterTurbo, so I built my own.

To be fair: [MoneyPrinterTurbo](https://github.com/harry0703/MoneyPrinterTurbo) runs on Windows, macOS and Linux, speaks many languages and has far more integrations. If you want a video about anything, use it.

This one does a single thing. You give it a person, a place or an event, and it makes a vertical documentary from an encyclopedia article and real archive photos. This project shares no code with MoneyPrinterTurbo and is not affiliated with it.

## What it does

- **Reads before it writes.** The script starts from the Wikipedia article. A second pass checks every sentence against it, and what the article doesn't support is rewritten or removed.
- **Shows the real thing.** Photos come from Wikimedia Commons, with author and license in the video description. A vision model rejects the ones that don't match the sentence. With no honest picture, it draws a map, a number or the sentence itself. AI images say so on screen.
- **Fights filler.** A "test viewer" reads the draft and marks where people would leave. You pick one of three openings, and the ending returns to the first picture, so it loops.
- **Renders with its own engine.** One Rust program: depth-based 3D camera on old photos, NASA satellite maps, word-by-word captions, synthesized music and recorded ambient sound. The preview and the MP4 come from the same code.
- **Lets you fix one sentence.** Change a line or its tone and only that line is recorded again, with the same voice.
- **Publishes when you say so.** YouTube directly; Instagram, TikTok and Facebook through Buffer. Nothing goes out until you press the button.

Four formats: *Historia* (story), *¿Quién soy?* (who am I?), *Mito o verdad* (myth or true) and *Ranking*.

![The editor: preview on the left, title, sounds and three openings on the right](docs/app.webp)

## Try it on Windows 10 or 11

1. Download the ZIP from [Releases](https://github.com/simonbermudez480-prog/fuck-money-printer-turbo/releases/latest) and unzip it somewhere with a short path, like `C:\docs`.
2. Double-click `instalar.bat`. It installs Python 3.12 if you don't have it, the libraries and FFmpeg. It needs about 3 GB.
3. Get a free [Gemini API key](https://aistudio.google.com/apikey) and paste it in the `.env` file, after `GEMINI_API_KEY=`.
4. Open *Videos Educativos*, type a topic and press *Crear video*.

Windows will warn you that the program isn't signed. If you'd rather not trust it, build it yourself (below).

A one-minute video took between 9 and 16 minutes in my tests, most of it waiting for free APIs.

Gemini is the only key you need, and its free tier is enough for two or three videos a day. The others, all optional, go in the same `.env` file:

- **Publishing** to Instagram, TikTok and Facebook, and reading comments: `BUFFER_ACCESS_TOKEN`.
- **AI images** when there is no photo: `CLOUDFLARE_ACCOUNT_ID` and `CLOUDFLARE_API_TOKEN`.
- **More stock photos and clips:** `PEXELS_API_KEY`.
- **A second AI** that reviews automatic replies: `OPENROUTER_API_KEY`.

YouTube is connected from the app's settings with your own Google credentials.

## Before you get excited

- **Windows only.** The interface, the voice and the prompts are in Spanish.
- **Its film library is Venezuelan:** 141 shots from public-domain films of 1929, 1956 and 1961, because that's what my channel is about. You can add your own with `catalogar_pelicula.py`.
- **It gets things wrong.** The fact-checker and the image reviewer are AIs too. Watch the whole video before you publish it.
- **Automatic replies to comments** exist and are off by default. A second AI reviews each one, and anything delicate is left for you.

## Build it and test it

```powershell
git clone --depth 1 https://github.com/simonbermudez480-prog/fuck-money-printer-turbo.git
cd fuck-money-printer-turbo
.\instalar.bat                                                # Python, libraries, FFmpeg
powershell -ExecutionPolicy Bypass -File estudio\compilar.ps1  # the Rust app (needs https://rustup.rs)
```

```powershell
.venv\Scripts\python -m unittest discover -s tests              # no keys or internet needed
cargo test --release --manifest-path estudio\Cargo.toml
.venv\Scripts\python main.py --topic "El Vasa" --format historia # it also works from the terminal
```

| Step | Where |
|---|---|
| Research: article, photos, licenses | `src/research.py`, `src/wiki_media.py` |
| Script, fact-check, test viewer | `src/script_generator.py`, `src/script_review.py`, `src/viewer.py` |
| Voice and word timing | `src/voice_synthesizer.py`, `src/audio_processor.py` |
| Pictures, clips and their review | `src/image_generator.py`, `src/clips.py`, `src/quality_gate.py` |
| Directing, sound, rendering, desktop app | `estudio/` (Rust and WebGL) |
| Final review of the finished video | `src/final_review.py` |
| Publishing, results, comments | `src/youtube_uploader.py`, `src/buffer_publisher.py`, `src/comments.py` |

`live_avatar/` is a separate experiment: an AI host for history quizzes on TikTok LIVE.

## License

[MIT](LICENSE). Fonts, sounds, films and sample pictures belong to their authors: see [CREDITS.md](CREDITS.md).
