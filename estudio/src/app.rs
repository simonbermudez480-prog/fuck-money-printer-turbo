//! Ventana de la aplicación y las órdenes que admite la interfaz. La página no toca el disco: pide verbos concretos.
use std::fs;
use std::path::Path;
use std::sync::Mutex;

use serde_json::{Value, json};
use tao::dpi::LogicalSize;
use tao::event::{Event, WindowEvent};
use tao::event_loop::{ControlFlow, EventLoopBuilder, EventLoopProxy};
use tao::window::{Icon, WindowBuilder};
use wry::http::{Method, Request, StatusCode};
use wry::{NewWindowResponse, WebContext, WebViewBuilder, WebViewBuilderExtWindows};

use crate::comments;
use crate::day;
use crate::job::{Edits, Job, photo_file};
use crate::library;
use crate::render::{self, BROWSER_ARGS};
use crate::server::{self, ORIGIN, Reply, media_url, query};
use crate::tasks;
use crate::util::{Res, command, jobs_dir, read_json, work_dir, write_atomic};

enum Signal {
    Quit,
}

fn text<'a>(v: &'a Value, key: &str) -> Res<&'a str> {
    v[key].as_str().map(str::trim).filter(|s| !s.is_empty()).ok_or_else(|| format!("Falta «{key}».").into())
}

fn args(list: &[&str]) -> Vec<String> {
    list.iter().map(|s| s.to_string()).collect()
}

fn networks(body: &Value) -> Res<Vec<&str>> {
    let chosen: Vec<&str> = body["platforms"].as_array().into_iter().flatten().filter_map(Value::as_str).filter(|p| ["youtube", "instagram", "tiktok", "facebook"].contains(p)).collect();
    if chosen.is_empty() { Err("Elige al menos una red.".into()) } else { Ok(chosen) }
}

/// Dirige y mezcla de uno en uno: medir la profundidad ocupa toda la CPU.
fn planning<T>(work: impl FnOnce() -> Res<T>) -> Res<T> {
    static TURN: Mutex<()> = Mutex::new(());
    let _turn = TURN.lock().unwrap_or_else(|e| e.into_inner());
    work()
}

fn read(request: &Request<Vec<u8>>, proxy: &EventLoopProxy<Signal>) -> Res<Value> {
    let id = || query(request, "id").unwrap_or_default();
    let number = |key: &str| query(request, key).and_then(|v| v.parse::<usize>().ok());
    let body: Value = if request.method() == Method::POST { serde_json::from_slice(request.body()).unwrap_or(Value::Null) } else { Value::Null };
    let folder = |id: &str| library::folder(id).map(|d| d.to_string_lossy().into_owned());
    let path = request.uri().path();
    if request.method() == Method::GET {
        return match path {
            "/api/library" => Ok(library::library()),
            "/api/job" => library::detail(&id()),
            "/api/work" => {
                let seen = |key: &str| query(request, key).and_then(|v| v.split_once('.').map(|(id, line)| (id.parse().unwrap_or(0), line.parse().unwrap_or(0)))).unwrap_or((0, 0));
                let mut work = tasks::work([seen("make"), seen("finish")]);
                work["news"] = library::news();
                Ok(work)
            }
            "/api/ideas" => Ok(library::ideas()),
            "/api/day" => Ok(day::day()),
            "/api/comments" => Ok(comments::list()),
            "/api/checks" => Ok(library::checks()),
            "/api/plan" => planning(|| Ok(render::plan(&Job::load(&library::folder(&id())?)?, |_, _, _| {})?.json)),
            // Los primeros segundos con otro titular y otra foto, sin cambiar nada en el video.
            "/api/start" => planning(|| {
                let dir = library::folder(&id())?;
                let saved = Edits::load(&dir);
                let edits = Edits { hook: query(request, "hook"), opening: query(request, "photo").filter(|p| library::is_photo(p)).or(saved.opening.clone()), ..saved };
                Ok(render::sketch(&Job::load_as(&dir, edits)?, |_, _, _| {})?.json)
            }),
            "/api/mix" => planning(|| {
                let job = Job::load(&library::folder(&id())?)?;
                let score = render::plan(&job, |_, _, _| {})?;
                Ok(json!({"audio": media_url(&render::mix(&job, &score, job.music)?)}))
            }),
            _ => Err("Orden desconocida".into()),
        };
    }
    match path {
        "/api/create" => {
            let topic = text(&body, "topic")?.split_whitespace().collect::<Vec<_>>().join(" ");
            if topic.chars().count() > 300 {
                return Err("Resume el tema en menos de 300 letras.".into());
            }
            let started = tasks::create(&topic, body["format"].as_str().unwrap_or(""), body["tall"] != false, body["minutes"].as_f64().unwrap_or(1.15), body["review"] == true, None)?;
            return Ok(json!({"started": started}));
        }
        // Un guion ya escrito se graba y se monta en su misma carpeta.
        "/api/record" => {
            let id = text(&body, "id")?;
            let detail = library::detail(id)?;
            if detail["status"] != "script" {
                return Err("Ese guion ya está grabado.".into());
            }
            return Ok(json!({"started": tasks::record(detail["topic"].as_str().unwrap_or("Video"), id)?}));
        }
        // Los videos del día (day.rs). Cada orden devuelve cómo queda el plan.
        path if path.starts_with("/api/day") => {
            let id = || text(&body, "id");
            match path {
                "/api/day" => day::plan(body["count"].as_u64().unwrap_or(2))?,
                "/api/day/swap" => day::swap(id()?)?,
                "/api/day/add" => day::add(id()?)?,
                "/api/day/drop" => day::drop(id()?)?,
                "/api/day/make" => drop(day::make(id()?)?),
                "/api/day/hour" => day::hour(id()?, text(&body, "at")?)?,
                "/api/day/ok" => day::approve(id()?, body["ok"] == true)?,
                "/api/day/refresh" => day::refresh()?,
                "/api/day/launch" => {
                    let networks = networks(&body)?;
                    let list = [vec!["main.py", "--publish-day", "--publish-platforms"], networks].concat();
                    tasks::start("day", "Programando los videos del día", None, &args(&list))?;
                }
                _ => return Err("Orden desconocida".into()),
            }
            return Ok(day::day());
        }
        // Comentarios (comments.rs): se leen, se descartan o se contestan, con el visto bueno del usuario o solos si lo ha encendido.
        "/api/comments" | "/api/comments/skip" | "/api/comments/send" | "/api/comments/take" | "/api/comments/alone" => {
            match path {
                "/api/comments/take" => comments::take(text(&body, "id")?)?,
                "/api/comments/alone" => comments::alone(body["on"] == true)?,
                "/api/comments/skip" => comments::skip(text(&body, "id")?, body["away"] != false)?,
                "/api/comments/send" => comments::send(&body["answers"])?,
                _ => comments::refresh()?,
            }
            return Ok(comments::list());
        }
        "/api/idea" => {
            library::order(&["--add-idea", text(&body, "topic")?, text(&body, "reason")?])?;
            return Ok(library::ideas());
        }
        "/api/script" => library::revise(text(&body, "id")?, &body["lines"])?,
        "/api/cancel" => tasks::cancel(body["task"].as_u64()),
        "/api/queue/resume" => tasks::resume(),
        "/api/queue/remove" => tasks::forget(body["task"].as_u64().ok_or("Falta el video")?),
        "/api/sync" => {
            library::sync()?;
            return Ok(library::library());
        }
        "/api/ideas" => {
            match body["state"].as_str().filter(|s| !s.is_empty()) {
                Some(state) => library::order(&["--suggest-topics", "--state", state])?,
                None => library::order(&["--suggest-topics"])?,
            }
            return Ok(library::ideas());
        }
        // Qué redes hay en Buffer, tras conectar o quitar una.
        "/api/channels" => {
            library::order(&["--sync-channels"])?;
            return Ok(library::checks());
        }
        // Otra versión del video con otro comienzo y su prueba en Instagram (src/variants.py).
        "/api/variant" => {
            let id = text(&body, "id")?;
            tasks::start("variant", "Creando otro comienzo", Some(id), &args(&["main.py", "--new-opening", &folder(id)?]))?;
        }
        "/api/trial" => {
            let id = text(&body, "id")?;
            let (this, other) = (library::detail(id)?, library::detail(id)?["twin"]["id"].as_str().ok_or("Este video no tiene otro comienzo.")?.to_string());
            if body["confirmed"] != true {
                return Err("Confirma que has visto los dos y que tu Instagram admite Reels de prueba.".into());
            }
            if this["current"] != true || this["twin"]["current"] != true {
                return Err("Uno de los dos tiene cambios sin montar. Crea su MP4 antes de publicarlos.".into());
            }
            tasks::start("publish", "Publicando la prueba", Some(id), &args(&["main.py", "--publish-trial", &folder(id)?, &folder(&other)?]))?;
        }
        "/api/youtube/key" => library::save_google_key(request.body())?,
        "/api/youtube/connect" => {
            tasks::start("connect", "Conectando YouTube", None, &args(&["main.py", "--connect-youtube"]))?;
        }
        "/api/unschedule" => library::order(&["--cancel-post", &folder(text(&body, "id")?)?, text(&body, "platform")?])?,
        "/api/scene/rewrite" => {
            let (id, n) = (text(&body, "id")?, body["n"].as_u64().unwrap_or(0));
            let line = library::sentence(text(&body, "text")?)?;
            let mut list = args(&["main.py", "--rewrite-scene", &folder(id)?, &n.to_string(), &format!("--text={line}")]);
            if let Some(tone) = body["tone"].as_str().filter(|t| t.chars().all(|c| c.is_ascii_lowercase())) {
                list.push(format!("--tone={tone}"));
            }
            if body["again"] == true {
                list.push("--again".into());
            }
            tasks::start("scene", "Regrabando la frase", Some(id), &list)?;
        }
        // Empezar el video de otra manera. Con la misma frase basta con volver a montarlo; con otra, se graba solo esa.
        "/api/start" => {
            let (id, hook, photo) = (text(&body, "id")?, text(&body, "hook")?, body["photo"].as_str().unwrap_or(""));
            let line = library::sentence(text(&body, "line")?)?;
            if !photo.is_empty() && !library::is_photo(photo) {
                return Err("Esa foto no existe.".into());
            }
            tasks::start("scene", "Cambiando el comienzo", Some(id), &args(&["main.py", "--use-start", &folder(id)?, &format!("--text={line}"), &format!("--hook={hook}"), &format!("--photo={photo}")]))?;
        }
        "/api/start/more" => {
            let id = text(&body, "id")?;
            tasks::start("starts", "Escribiendo otros comienzos", Some(id), &args(&["main.py", "--more-starts", &folder(id)?]))?;
        }
        "/api/sounds" => {
            let id = text(&body, "id")?;
            tasks::start("scene", "Eligiendo sonidos de fondo", Some(id), &args(&["main.py", "--add-sounds", &folder(id)?]))?;
        }
        "/api/edit" => library::edit(text(&body, "id")?, &body)?,
        "/api/discard" => library::discard(text(&body, "id")?, body["away"] != false)?,
        "/api/scene/file" => {
            let (id, n) = (id(), number("n").unwrap_or(0));
            if request.body().len() < 1000 {
                return Err("Ese archivo no parece una imagen ni un video.".into());
            }
            let kind = query(request, "name")
                .and_then(|n| n.rsplit_once('.').map(|(_, e)| e.to_lowercase()))
                .filter(|e| ["jpg", "jpeg", "png", "webp", "bmp", "tif", "tiff", "mp4", "mov", "m4v", "webm", "mkv", "avi"].contains(&e.as_str()))
                .ok_or("Usa una imagen JPG, PNG o WebP, o un video MP4 o MOV.")?;
            let file = work_dir().join(format!("cache/subidas/imagen_propia.{kind}"));
            write_atomic(&file, request.body())?;
            tasks::start("scene", "Cambiando la imagen", Some(&id), &args(&["main.py", "--replace-scene", &folder(&id)?, &n.to_string(), "--image-file", &file.to_string_lossy()]))?;
        }
        // El usuario ha mirado la imagen y la da por buena: queda registrada como elección suya.
        "/api/scene/accept" => {
            let (id, n) = (text(&body, "id")?, body["n"].as_u64().unwrap_or(0));
            let dir = library::folder(id)?;
            if read_json(&dir.join("images/image_manifest.json"))["scenes"][n.to_string()]["source"] == "procedural" {
                return Err("Esa escena no tiene ninguna imagen que aceptar.".into());
            }
            let image = dir.join(format!("images/scene_{n:03}.png"));
            tasks::start("scene", "Aceptando la imagen", Some(id), &args(&["main.py", "--replace-scene", &folder(id)?, &n.to_string(), "--image-file", &image.to_string_lossy()]))?;
        }
        "/api/scene/search" => {
            let (id, wanted, n) = (text(&body, "id")?, text(&body, "query")?, body["n"].as_u64().unwrap_or(0).to_string());
            let mut list = args(&["main.py", "--search-scene", &folder(id)?, &n, "--query", wanted]);
            let title = match (body["ai"] == true, body["clip"] == true) {
                (true, _) => {
                    list.push("--use-ai".into());
                    "Creando la imagen"
                }
                (_, true) => {
                    list.push("--clip".into());
                    "Buscando un video"
                }
                _ => "Buscando otra imagen",
            };
            tasks::start("scene", title, Some(id), &list)?;
        }
        // El revisor final: volver a mirar el video o corregir las faltas que encontró.
        "/api/review" => {
            let id = text(&body, "id")?;
            tasks::start("review", "Revisando el video", Some(id), &args(&["main.py", "--review-video", &folder(id)?]))?;
        }
        "/api/spelling" => {
            let id = text(&body, "id")?;
            tasks::start("scene", "Corrigiendo los textos", Some(id), &args(&["main.py", "--fix-spelling", &folder(id)?]))?;
        }
        "/api/scene/more" => {
            let id = text(&body, "id")?;
            tasks::start("scene", "Buscando más fotos y videos", Some(id), &args(&["main.py", "--more-photos", &folder(id)?]))?;
        }
        "/api/repair" => {
            let id = text(&body, "id")?;
            tasks::start("repair", "Buscando las imágenes que faltan", Some(id), &args(&["main.py", "--repair-job", &folder(id)?, "--render-engine", "estudio"]))?;
        }
        "/api/export" => {
            let id = text(&body, "id")?;
            tasks::start("export", "Montando el video", Some(id), &args(&["main.py", "--reassemble-job", &folder(id)?, "--render-engine", "estudio"]))?;
        }
        "/api/publish" => {
            let id = text(&body, "id")?;
            let networks = networks(&body)?;
            let detail = library::detail(id)?;
            if detail["current"] != true {
                return Err("El video cambió desde el último montaje. Vuelve a crear el MP4 antes de publicarlo.".into());
            }
            let mut list = args(&["main.py", "--publish-job", &folder(id)?, "--publish-platforms"]);
            list.extend(networks.iter().map(|n| n.to_string()));
            let at = body["at"].as_str().filter(|at| !at.is_empty());
            if let Some(at) = at {
                if at.len() > 19 || !at.chars().all(|c| c.is_ascii_digit() || matches!(c, '-' | ':' | 'T')) {
                    return Err("Esa fecha no es válida.".into());
                }
                list.extend(args(&["--publish-at", at]));
            }
            if detail["reasons"].as_array().is_some_and(|r| !r.is_empty()) || detail["status"] == "needs_review" {
                if body["confirmed"] != true {
                    return Err("Confirma que has visto el video completo.".into());
                }
                list.push("--publish-unreviewed".into());
            }
            tasks::start(if at.is_some() { "schedule" } else { "publish" }, if at.is_some() { "Programando la publicación" } else { "Publicando" }, Some(id), &list)?;
        }
        "/api/web" => {
            let id = text(&body, "id")?;
            tasks::start("web", "Escribiendo la crónica web", Some(id), &args(&["exportar_historias_web.py", "--expand-job", &folder(id)?, "--deploy"]))?;
        }
        "/api/queue" => {
            tasks::start("queue", "Publicando los videos pendientes de revisión", None, &args(&["main.py", "--process-queue", "--no-approval"]))?;
        }
        "/api/open" => {
            let dir = library::folder(text(&body, "id")?)?;
            let video = read_json(&dir.join("quality_report.json"))["video_path"].as_str().map(|p| p.replace('/', "\\")).filter(|p| Path::new(p).is_file());
            let mut explorer = std::process::Command::new("explorer.exe");
            match (video, body["what"] == "video") {
                (Some(video), true) => explorer.arg(video),
                (Some(video), false) => explorer.arg(format!("/select,{video}")),
                _ => explorer.arg(dir),
            };
            explorer.spawn()?;
        }
        "/api/browse" => {
            let url = text(&body, "url")?;
            if !library::is_known_site(url) {
                return Err("Ese enlace no es de un sitio conocido.".into());
            }
            std::process::Command::new("explorer.exe").arg(url).spawn()?;
        }
        "/api/quit" => {
            tasks::cancel(None);
            let _ = proxy.send_event(Signal::Quit);
        }
        _ => return Err("Orden desconocida".into()),
    }
    Ok(json!({}))
}

fn picture(found: Res<Vec<u8>>) -> Reply {
    match found {
        Ok(jpeg) => {
            let mut reply = server::reply(StatusCode::OK, "image/jpeg", jpeg);
            reply.headers_mut().insert("cache-control", "max-age=86400, immutable".parse().expect("cabecera válida"));
            reply
        }
        Err(_) => server::failure(StatusCode::NOT_FOUND, "Sin imagen"),
    }
}

fn answer(request: &Request<Vec<u8>>, proxy: &EventLoopProxy<Signal>) -> Reply {
    match request.uri().path() {
        path if path.starts_with("/api/") => match read(request, proxy) {
            Ok(value) => server::json(&value),
            Err(e) => server::failure(StatusCode::BAD_REQUEST, &e.to_string()),
        },
        "/media" => server::media(request),
        "/poster" => picture(library::poster(&query(request, "id").unwrap_or_default())),
        "/thumb" => {
            let n = query(request, "n").filter(|n| library::is_photo(n)).unwrap_or_default();
            picture(library::folder(&query(request, "id").unwrap_or_default()).and_then(|d| library::thumb(&d.join(format!("images/{}.png", photo_file(&n))), 200)))
        }
        path => server::asset(path),
    }
}

pub fn open() -> Res<()> {
    fs::create_dir_all(jobs_dir())?;
    tasks::restore();
    std::thread::spawn(library::follow);
    let events = EventLoopBuilder::<Signal>::with_user_event().build();
    let icon = image::load_from_memory(include_bytes!("../assets/icono.png"))?.into_rgba8();
    let (w, h) = icon.dimensions();
    let window = WindowBuilder::new()
        .with_title("Videos Educativos")
        .with_inner_size(LogicalSize::new(1320.0, 860.0))
        .with_min_inner_size(LogicalSize::new(720.0, 600.0))
        .with_window_icon(Some(Icon::from_rgba(icon.into_raw(), w, h)?))
        .build(&events)?;
    // Solo para las capturas de prueba: abre el puerto de depuración si se pide, con su propio perfil para convivir con la aplicación.
    let debug = std::env::var("ESTUDIO_DEBUG_PORT").map(|p| format!(" --remote-debugging-port={p}")).unwrap_or_default();
    let data = work_dir().join(if debug.is_empty() { "cache/aplicacion" } else { "cache/aplicacion_prueba" });
    fs::create_dir_all(&data)?;
    let mut context = WebContext::new(Some(data));
    let proxy = events.create_proxy();
    let webview = WebViewBuilder::new_with_web_context(&mut context)
        .with_asynchronous_custom_protocol("estudio".into(), move |_, request, responder| {
            let proxy = proxy.clone();
            std::thread::spawn(move || responder.respond(answer(&request, &proxy)));
        })
        .with_additional_browser_args(format!("{BROWSER_ARGS}{debug}"))
        .with_background_color((11, 12, 14, 255))
        .with_default_context_menus(false)
        .with_browser_accelerator_keys(false)
        .with_navigation_handler(|url| url.starts_with(ORIGIN))
        .with_new_window_req_handler(|_, _| NewWindowResponse::Deny)
        .with_url(format!("{ORIGIN}/"))
        .build(&window)?;
    let _ = command("cmd"); // resuelve las rutas de herramientas antes de la primera orden
    events.run(move |event, _, flow| {
        *flow = ControlFlow::Wait;
        match event {
            Event::UserEvent(Signal::Quit) => *flow = ControlFlow::Exit,
            Event::WindowEvent { event: WindowEvent::CloseRequested, .. } => {
                if tasks::running() {
                    let _ = webview.evaluate_script("window.askToClose()");
                } else {
                    *flow = ControlFlow::Exit;
                }
            }
            _ => {}
        }
    })
}
