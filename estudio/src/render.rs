//! Del trabajo al MP4. La película se dibuja en una ventana oculta con la GPU, el chip de video la codifica y FFmpeg une el sonido.
use std::collections::HashMap;
use std::io::Write;
use std::path::PathBuf;
use std::process::Stdio;
use std::sync::{Arc, Mutex, mpsc};
use std::time::{Duration, Instant};

use serde_json::{Value, json};
use tao::event::Event;
use tao::event_loop::{ControlFlow, EventLoopBuilder};
use tao::platform::run_return::EventLoopExtRunReturn;
use tao::platform::windows::{EventLoopBuilderExtWindows, WindowBuilderExtWindows};
use tao::window::WindowBuilder;
use wry::http::StatusCode;
use wry::{WebContext, WebViewBuilder, WebViewBuilderExtWindows};

use crate::director::{self, Flight, Score};
use crate::geo::{self, Spot};
use crate::job::{Job, place_and_date};
use crate::server::{self, ORIGIN, media_url};
use crate::sound;
use crate::util::{Res, claim, command, fold, stamp, work_dir, write_json};
use crate::vision;

pub const FPS: u32 = 30;
/// Sin esto, Chromium frena las páginas que no están a la vista.
pub const BROWSER_ARGS: &str = "--disable-features=msWebOOUI,msPdfOOUI,msSmartScreenProtection,CalculateNativeWinOcclusion --disable-background-timer-throttling --disable-renderer-backgrounding --disable-backgrounding-occluded-windows --autoplay-policy=no-user-gesture-required";

/// Avisa del avance por la salida estándar, una línea JSON por paso.
pub fn tell(step: &str, done: usize, total: usize) {
    println!("{}", json!({"paso": step, "hecho": done, "total": total}));
}

/// Estudia las fotos, busca los lugares y dirige la película. Todo queda guardado en `estudio/`.
pub fn plan(job: &Job, tell: impl FnMut(&str, usize, usize)) -> Res<Score> {
    let score = sketch(job, tell)?;
    write_json(&job.studio().join("partitura.json"), &score.json)?;
    Ok(score)
}

/// Lo mismo sin guardarlo: para enseñar cómo quedaría otro comienzo.
pub fn sketch(job: &Job, mut tell: impl FnMut(&str, usize, usize)) -> Res<Score> {
    let looks = vision::looks(job, |n, total| tell("camara3d", n, total))?;
    let context = format!("{} {} {}", job.topic, job.era, job.scenes.iter().map(|s| s.text.as_str()).collect::<Vec<_>>().join(" "));
    let named: Vec<(String, String)> = job
        .scenes
        .iter()
        .map(|scene| {
            let (name, _) = place_and_date(&scene.tag, &scene.text);
            (if scene.place.is_empty() { name.clone() } else { scene.place.clone() }, name)
        })
        .collect();
    let mut places: Vec<String> = named.iter().map(|(place, _)| place.clone()).filter(|p| !p.is_empty()).collect();
    places.sort();
    places.dedup();
    let found = geo::locate(&places, &context);
    let spots: Vec<Option<Spot>> =
        named.iter().map(|(place, name)| found.get(place).cloned().map(|s| Spot { name: if fold(name) == fold(&s.name) { name.clone() } else { s.name.clone() }, ..s })).collect();
    let chosen = director::choose_flights(job, &spots);
    let mut flights: HashMap<usize, Flight> = HashMap::new();
    let mut last: Option<Spot> = None;
    for (n, i) in chosen.iter().enumerate() {
        tell("mapas", n, chosen.len());
        let Some(spot) = spots[*i].clone() else { continue };
        // Cuanto más lejos queda el lugar anterior, desde más alto se sale.
        let start = last.as_ref().map_or(2.6, |l| (13.4 - spot.km(l).max(20.0).log2()).clamp(2.6, 7.0)).min(spot.zoom - 2.0);
        let from = start.floor().max(2.0) as u32;
        match geo::sheets(&spot, from, spot.zoom.floor() as u32, job.tall, Instant::now() + Duration::from_secs(40)) {
            Ok(sheets) => {
                let outline = geo::outline(&spot);
                flights.insert(*i, Flight { sheets: sheets.iter().map(|p| media_url(p)).collect(), from, outline, spot: spot.clone() });
                last = Some(spot);
            }
            Err(e) => eprintln!("Sin mapa de {}: {e}", spot.name),
        }
    }
    Ok(director::direct(job, &looks, &flights, media_url))
}

/// Mezcla de sonido del trabajo. Se reutiliza mientras no cambien la voz ni el montaje.
pub fn mix(job: &Job, score: &Score, music: bool) -> Res<PathBuf> {
    let beds = job.beds();
    let heard: String = beds.iter().map(|(key, ..)| stamp(&sound::background(key))).collect();
    let key = vision::tag(&format!("{}{}{:?}{:?}{:?}{heard}{}{music}", stamp(&job.narration), job.mood, score.cues, score.acts, beds, env!("CARGO_PKG_VERSION")));
    let path = job.studio().join(format!("mezcla_{key}.wav"));
    if !path.is_file() {
        for old in std::fs::read_dir(job.studio())?.flatten().filter(|f| f.file_name().to_string_lossy().starts_with("mezcla_")) {
            let _ = std::fs::remove_file(old.path());
        }
        sound::mixdown(&job.narration, score, &job.mood, job.duration(), music, &beds, &path)?;
    }
    Ok(path)
}

pub struct Options {
    pub out: PathBuf,
    pub music: bool,
    pub captions: bool,
    pub from: f32,
    pub to: Option<f32>,
    pub scale: f32,
    pub bitrate: u32,
    pub frames: Vec<f32>, // instantes sueltos en JPEG en lugar de video
}

enum Signal {
    Done,
    Failed(String),
}

/// Un solo montaje a la vez en el equipo: dos juntos agotan la memoria y la tarjeta gráfica.
fn wait_turn() -> Res<std::fs::File> {
    for second in 0..1800 {
        match claim("montaje.lock") {
            Ok(turn) => return Ok(turn),
            Err(_) if second == 0 => tell("espera", 0, 1),
            Err(_) => {}
        }
        std::thread::sleep(Duration::from_secs(1));
    }
    Err("Otro montaje lleva media hora en marcha. Ciérralo y vuelve a intentarlo.".into())
}

pub fn render(job: &Job, options: &Options) -> Res<()> {
    let _turn = wait_turn()?;
    let started = Instant::now();
    let mut score = plan(job, tell)?;
    if !options.captions {
        score.json["captions"] = json!([]);
    }
    let total = options.to.unwrap_or(job.duration()).min(job.duration());
    let order = json!({"score": score.json, "fps": FPS, "bitrate": options.bitrate, "from": options.from, "to": total, "scale": options.scale, "frames": options.frames});
    if let Some(folder) = options.out.parent() {
        std::fs::create_dir_all(folder)?;
    }
    if !options.frames.is_empty() {
        std::fs::create_dir_all(&options.out)?;
        return draw(order, Sink::Frames(options.out.clone()), 120.0);
    }
    tell("sonido", 0, 1);
    let audio = mix(job, &score, options.music && job.music)?;
    let mut encoder = command("ffmpeg")
        .args(["-y", "-v", "error", "-f", "h264", "-framerate", &FPS.to_string(), "-i", "-", "-ss", &options.from.to_string(), "-t", &(total - options.from).to_string(), "-i"])
        .arg(&audio)
        .args(["-map", "0:v:0", "-map", "1:a:0", "-c:v", "copy", "-bsf:v", "h264_metadata=video_full_range_flag=0:colour_primaries=1:transfer_characteristics=1:matrix_coefficients=1"])
        .args(["-c:a", "aac", "-aac_pns", "0", "-ar", "48000", "-b:a", "192k", "-movflags", "+faststart"])
        .arg(&options.out)
        .stdin(Stdio::piped())
        .stdout(Stdio::null())
        .stderr(Stdio::piped())
        .spawn()
        .map_err(|e| format!("No se pudo abrir FFmpeg: {e}"))?;
    let pipe = encoder.stdin.take().ok_or("FFmpeg no acepta datos")?;
    let drawn = draw(order, Sink::Video(pipe), (total - options.from) as f64 * 12.0 + 180.0);
    if let Err(e) = drawn {
        let _ = encoder.kill();
        let _ = encoder.wait();
        let _ = std::fs::remove_file(&options.out);
        return Err(e);
    }
    let end = encoder.wait_with_output()?;
    if !end.status.success() {
        return Err(format!("FFmpeg no pudo cerrar el video: {}", String::from_utf8_lossy(&end.stderr).trim()).into());
    }
    println!("{}", json!({"paso": "listo", "segundos": started.elapsed().as_secs_f32(), "duracion": total - options.from, "planos": score.shots.len()}));
    Ok(())
}

enum Sink {
    Video(std::process::ChildStdin),
    Frames(PathBuf),
}

/// Abre la página del motor en una ventana que no se ve y espera a que entregue todo.
fn draw(order: Value, sink: Sink, limit: f64) -> Res<()> {
    let mut events = EventLoopBuilder::<Signal>::with_user_event().with_any_thread(true).build();
    let window = WindowBuilder::new().with_visible(false).with_skip_taskbar(true).with_title("Montaje").build(&events)?;
    let data = work_dir().join("cache/montaje");
    std::fs::create_dir_all(&data)?;
    let mut context = WebContext::new(Some(data));
    let (order, sink) = (Arc::new(order.to_string().into_bytes()), Arc::new(Mutex::new(Some(sink))));
    let proxy = events.create_proxy();
    let hold = sink.clone();
    let (jobs, inbox) = mpsc::channel::<(wry::http::Request<Vec<u8>>, wry::RequestAsyncResponder)>();
    // Un hilo aparte escribe hacia FFmpeg; la ventana nunca se queda esperando al disco.
    std::thread::spawn(move || {
        for (request, responder) in inbox {
            let path = request.uri().path().to_string();
            let ok = || server::json(&json!({}));
            let answer = match path.as_str() {
                "/order" => server::reply(StatusCode::OK, "application/json", order.as_ref().clone()),
                "/chunk" => match hold.lock().unwrap_or_else(|e| e.into_inner()).as_mut() {
                    Some(Sink::Video(pipe)) => match pipe.write_all(request.body()) {
                        Ok(()) => ok(),
                        Err(e) => server::failure(StatusCode::INTERNAL_SERVER_ERROR, &format!("FFmpeg cerró la entrada: {e}")),
                    },
                    _ => server::failure(StatusCode::CONFLICT, "El video ya está cerrado"),
                },
                "/frame" => match hold.lock().unwrap_or_else(|e| e.into_inner()).as_ref() {
                    Some(Sink::Frames(folder)) => {
                        let name = server::query(&request, "t").unwrap_or_default().replace(['/', '\\', ':'], "");
                        match std::fs::write(folder.join(format!("{name}.jpg")), request.body()) {
                            Ok(()) => ok(),
                            Err(e) => server::failure(StatusCode::INTERNAL_SERVER_ERROR, &e.to_string()),
                        }
                    }
                    _ => server::failure(StatusCode::CONFLICT, "No se piden fotogramas"),
                },
                "/progress" => {
                    tell("montaje", server::query(&request, "p").and_then(|p| p.parse::<f32>().ok()).map_or(0, |p| (p * 100.0) as usize), 100);
                    ok()
                }
                "/done" => {
                    let _ = proxy.send_event(Signal::Done);
                    ok()
                }
                "/fail" => {
                    let _ = proxy.send_event(Signal::Failed(String::from_utf8_lossy(request.body()).into_owned()));
                    ok()
                }
                "/media" => server::media(&request),
                other => server::asset(other),
            };
            responder.respond(answer);
        }
    });
    let webview = WebViewBuilder::new_with_web_context(&mut context)
        .with_asynchronous_custom_protocol("estudio".into(), move |_, request, responder| {
            // Las fotos se leen en paralelo; el video, en orden.
            if request.uri().path() == "/media" {
                std::thread::spawn(move || responder.respond(server::media(&request)));
            } else {
                let _ = jobs.send((request, responder));
            }
        })
        .with_additional_browser_args(BROWSER_ARGS)
        .with_url(format!("{ORIGIN}/render.html"))
        .build(&window)?;

    let mut result: Res<()> = Err("El montaje se cerró antes de terminar.".into());
    let deadline = Instant::now() + Duration::from_secs_f64(limit);
    events.run_return(|event, _, flow| {
        *flow = ControlFlow::WaitUntil(Instant::now() + Duration::from_secs(1));
        match event {
            Event::UserEvent(Signal::Done) => {
                result = Ok(());
                *flow = ControlFlow::Exit;
            }
            Event::UserEvent(Signal::Failed(why)) => {
                result = Err(why.into());
                *flow = ControlFlow::Exit;
            }
            _ if Instant::now() > deadline => {
                result = Err("El montaje tardó demasiado y se detuvo.".into());
                *flow = ControlFlow::Exit;
            }
            _ => {}
        }
    });
    drop(webview);
    // Cerrar la tubería es lo que le dice a FFmpeg que ya no hay más imagen.
    sink.lock().unwrap_or_else(|e| e.into_inner()).take();
    result
}
