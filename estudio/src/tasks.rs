//! Tareas largas en procesos de Python aparte, con su avance contado en lenguaje llano. Hay dos puestos de trabajo: en uno
//! se crean los videos, uno detrás de otro; en el otro se retoca y se publica lo que ya está hecho, sin esperar al primero.
use std::fs::File;
use std::io::{BufRead, BufReader, Read};
use std::process::Stdio;
use std::sync::{Mutex, MutexGuard};
use std::time::{Duration, Instant};

use serde::{Deserialize, Serialize};
use serde_json::{Value, json};

use crate::library::KINDS;
use crate::util::{Res, claim, command, jobs_dir, python, read_json, work_dir, write_json};

const MAX_WAITING: usize = 20;

#[derive(Clone, Copy, PartialEq, Debug)]
pub enum Desk {
    Make,
    Finish,
}

impl Desk {
    fn of(kind: &str) -> Desk {
        if matches!(kind, "create" | "script" | "record") { Desk::Make } else { Desk::Finish }
    }
}

/// Un encargo, en marcha o en la cola. La cola se guarda en disco: cerrar la aplicación no la pierde.
#[derive(Clone, Serialize, Deserialize)]
struct Order {
    id: u64,
    kind: String,
    title: String,
    job: Option<String>,
    args: Vec<String>,
}

struct Task {
    order: Order,
    started: Instant,
    ended: Option<Duration>,
    step: usize,
    step_at: Instant,
    part: f32, // avance dentro del paso, si se conoce
    note: String,
    error: String,
    lines: Vec<String>,
    code: Option<i32>,
    cancelled: bool,
    pid: u32,
    lock: Option<File>, // otra ventana abierta tampoco puede usar este puesto
}

struct Board {
    desks: [Option<Task>; 2],
    waiting: Vec<Order>,
    paused: String,      // por qué no avanza la cola; vacío si avanza
    failures: u32,       // creaciones fallidas seguidas
    endings: Vec<Value>, // las últimas terminadas: la interfaz avisa aunque ya haya empezado la siguiente
    last: u64,
}

static BOARD: Mutex<Board> = Mutex::new(Board { desks: [None, None], waiting: Vec::new(), paused: String::new(), failures: 0, endings: Vec::new(), last: 0 });

fn board() -> MutexGuard<'static, Board> {
    BOARD.lock().unwrap_or_else(|e| e.into_inner())
}

fn file() -> std::path::PathBuf {
    if cfg!(test) { std::env::temp_dir().join("cola_de_prueba.json") } else { work_dir().join("cache/cola.json") }
}

impl Board {
    fn busy(&self, desk: Desk) -> bool {
        self.desks[desk as usize].as_ref().is_some_and(|t| t.code.is_none())
    }
    fn save(&self) {
        // Si no se puede guardar, la cola sigue en memoria.
        let _ = write_json(&file(), &json!({"waiting": self.waiting}));
    }

    /// Empieza ahora o, si se está creando otro video, espera su turno. Devuelve si ha empezado.
    fn take(&mut self, order: Order) -> Res<bool> {
        let desk = Desk::of(&order.kind);
        let queue = desk == Desk::Make && (self.busy(desk) || (!self.waiting.is_empty() && self.paused.is_empty()));
        if !queue {
            if self.busy(desk) {
                return Err("Ya hay una tarea en marcha. Espera a que termine o detenla.".into());
            }
            return self.launch(order).map(|()| true);
        }
        let running = self.desks[desk as usize].iter().filter(|t| t.code.is_none()).map(|t| &t.order);
        if running.chain(&self.waiting).any(|o| if order.job.is_some() { o.job == order.job } else { o.kind == order.kind && o.args == order.args }) {
            return Err("Ese video ya está en la cola.".into());
        }
        if self.waiting.len() >= MAX_WAITING {
            return Err(format!("La cola admite {MAX_WAITING} videos. Espera a que termine alguno.").into());
        }
        self.waiting.push(order);
        self.save();
        Ok(false)
    }

    fn launch(&mut self, order: Order) -> Res<()> {
        let desk = Desk::of(&order.kind);
        self.desks[desk as usize] = None; // suelta lo que quedara de la anterior
        let lock = claim(&format!("puesto{}.lock", desk as usize)).map_err(|_| "Otra ventana de Videos Educativos está trabajando. Espera a que termine.")?;
        let mut child = python().args(&order.args).stdout(Stdio::piped()).stderr(Stdio::piped()).spawn().map_err(|e| format!("No se pudo abrir Python: {e}. Ejecuta instalar.bat."))?;
        let pipes: [Option<Box<dyn Read + Send>>; 2] = [child.stdout.take().map(|p| Box::new(p) as _), child.stderr.take().map(|p| Box::new(p) as _)];
        self.desks[desk as usize] = Some(Task {
            order,
            started: Instant::now(),
            ended: None,
            step: 0,
            step_at: Instant::now(),
            part: 0.0,
            note: String::new(),
            error: String::new(),
            lines: Vec::new(),
            code: None,
            cancelled: false,
            pid: child.id(),
            lock: Some(lock),
        });
        std::thread::spawn(move || {
            let readers: Vec<_> = pipes
                .into_iter()
                .flatten()
                .map(|pipe| {
                    std::thread::spawn(move || {
                        for line in BufReader::new(pipe).split(b'\n').map_while(Result::ok) {
                            if let Some(t) = board().desks[desk as usize].as_mut() {
                                absorb(t, String::from_utf8_lossy(&line).trim_end());
                            }
                        }
                    })
                })
                .collect();
            readers.into_iter().for_each(|r| drop(r.join()));
            let code = child.wait().ok().and_then(|s| s.code()).unwrap_or(-1);
            board().finish(desk, code);
        });
        Ok(())
    }

    fn finish(&mut self, desk: Desk, code: i32) {
        let Some(t) = self.desks[desk as usize].as_mut() else { return };
        t.code = Some(code);
        t.ended = Some(t.started.elapsed());
        t.lock = None;
        let (ok, cancelled) = (matches!(code, 0 | 2), t.cancelled);
        let ending = json!({"id": t.order.id, "kind": t.order.kind, "title": t.order.title, "job": t.order.job, "code": code, "cancelled": cancelled, "error": reason(t)});
        self.endings.push(ending);
        if self.endings.len() > 8 {
            self.endings.remove(0);
        }
        if desk == Desk::Make {
            self.follow(ok, cancelled);
            self.advance();
        }
    }

    /// Tras un video, decide si la cola sigue. Dos fallos seguidos suelen tener la misma causa: no se gastan todos los temas.
    fn follow(&mut self, ok: bool, cancelled: bool) {
        self.failures = if ok || cancelled { 0 } else { self.failures + 1 };
        if self.waiting.is_empty() {
            self.paused.clear();
        } else if cancelled {
            self.paused = "Has detenido un video.".into();
        } else if self.failures >= 2 {
            self.failures = 0;
            self.paused = "Han fallado dos videos seguidos. Mira el motivo antes de seguir.".into();
        }
    }

    fn advance(&mut self) {
        if self.busy(Desk::Make) || !self.paused.is_empty() || self.waiting.is_empty() {
            return;
        }
        let order = self.waiting.remove(0);
        if let Err(e) = self.launch(order.clone()) {
            self.waiting.insert(0, order);
            self.paused = e.to_string();
        }
        self.save();
    }
}

/// Encarga un video nuevo. `plan`: a cuál de los videos del día corresponde (day.rs).
pub fn create(topic: &str, kind: &str, tall: bool, minutes: f64, review: bool, plan: Option<&str>) -> Res<bool> {
    let minutes = minutes.clamp(0.5, 6.0).to_string();
    let mut args = vec!["main.py", "--topic", topic, "--aspect-ratio", if tall { "9:16" } else { "16:9" }, "--duration-minutes", &minutes, "--render-engine", "estudio", "--no-social-pack"];
    if let Some(kind) = KINDS.iter().find(|k| **k == kind) {
        args.extend(["--format", kind]);
    }
    if let Some(id) = plan {
        args.extend([PLAN_ITEM, id]);
    }
    if review {
        args.push("--review-script");
    }
    start(if review { "script" } else { "create" }, topic, None, &args.into_iter().map(str::to_owned).collect::<Vec<_>>())
}

/// Un guion ya escrito se graba y se monta en su misma carpeta.
pub fn record(title: &str, job: &str) -> Res<bool> {
    let folder = jobs_dir().join(job).to_string_lossy().into_owned();
    start("record", title, Some(job), &["main.py", "--continue-job", &folder, "--render-engine", "estudio", "--no-social-pack"].map(str::to_owned))
}

/// Un video del día que se está creando o que espera su turno.
pub struct Planned {
    pub plan: Option<String>,
    pub job: Option<String>,
    pub state: &'static str,
}

const PLAN_ITEM: &str = "--plan-item";

fn plan_of(order: &Order) -> Option<&str> {
    order.args.iter().position(|a| a == PLAN_ITEM).and_then(|n| order.args.get(n + 1)).map(String::as_str)
}

pub fn planned() -> Vec<Planned> {
    let board = board();
    let of = |o: &Order, state| Planned { plan: plan_of(o).map(str::to_owned), job: o.job.clone(), state };
    let making = board.desks[Desk::Make as usize].iter().filter(|t| t.code.is_none()).map(|t| of(&t.order, "making"));
    making.chain(board.waiting.iter().map(|o| of(o, "waiting"))).collect()
}

pub fn forget_plan(id: &str) {
    let gone: Vec<u64> = board().waiting.iter().filter(|o| plan_of(o) == Some(id)).map(|o| o.id).collect();
    gone.into_iter().for_each(forget);
}

/// Encarga `python <args>`. Devuelve si ha empezado ya; si no, espera en la cola.
pub fn start(kind: &str, title: &str, job: Option<&str>, args: &[String]) -> Res<bool> {
    let mut board = board();
    board.last += 1;
    let order = Order { id: board.last, kind: kind.into(), title: title.into(), job: job.map(str::to_owned), args: args.to_vec() };
    board.take(order)
}

pub fn running() -> bool {
    let board = board();
    board.busy(Desk::Make) || board.busy(Desk::Finish)
}

/// Lo que esperaba al cerrar la aplicación vuelve en pausa: seguir es decisión del usuario.
pub fn restore() {
    let mut board = board();
    board.waiting = serde_json::from_value(read_json(&file())["waiting"].take()).unwrap_or_default();
    board.last = board.waiting.iter().map(|o| o.id).max().unwrap_or(0);
    if !board.waiting.is_empty() {
        board.paused = "La aplicación se cerró con videos en espera.".into();
    }
}

pub fn resume() {
    let mut board = board();
    board.paused.clear();
    board.failures = 0;
    board.advance();
}

pub fn forget(id: u64) {
    let mut board = board();
    board.waiting.retain(|o| o.id != id);
    if board.waiting.is_empty() {
        board.paused.clear();
    }
    board.save();
}

/// Detiene una tarea, o todas si no se dice cuál, con sus hijos: FFmpeg y el motor de montaje cuelgan de Python.
pub fn cancel(id: Option<u64>) {
    let pids: Vec<u32> = board()
        .desks
        .iter_mut()
        .flatten()
        .filter(|t| t.code.is_none() && id.is_none_or(|id| id == t.order.id))
        .map(|t| {
            t.cancelled = true;
            t.pid
        })
        .collect();
    for pid in pids {
        let _ = command("taskkill").args(["/PID", &pid.to_string(), "/T", "/F"]).output();
    }
}

fn strip_colours(line: &str) -> String {
    let mut out = String::with_capacity(line.len());
    let mut chars = line.chars();
    while let Some(c) = chars.next() {
        if c == '\u{1b}' {
            chars.by_ref().find(|c| c.is_ascii_alphabetic());
        } else {
            out.push(c);
        }
    }
    out
}

/// «2026-12-27 02:52:58.123 | INFO | src.x:f:12 - Texto» → nivel y texto.
fn parse(line: &str) -> Option<(&str, &str)> {
    let mut parts = line.splitn(3, " | ");
    let (_, level, rest) = (parts.next()?, parts.next()?.trim(), parts.next()?);
    Some((level, rest.split_once(" - ")?.1.trim()))
}

fn absorb(t: &mut Task, raw: &str) {
    let line = strip_colours(raw);
    if line.trim().is_empty() {
        return;
    }
    if t.lines.len() == 4000 {
        t.lines.remove(0);
    }
    t.lines.push(line.clone());
    let (level, text) = match parse(&line) {
        Some(found) => found,
        // Los títulos de paso empiezan en una línea nueva, sin cabecera.
        None => ("", line.trim()),
    };
    if let Some(n) = text.split_once("[PASO ").and_then(|(_, r)| r.chars().next()).and_then(|c| c.to_digit(10)) {
        t.step = n as usize;
        t.step_at = Instant::now();
        t.part = 0.0;
        t.note = match n {
            1 if text.contains("Recuperando") => "Preparando el guion",
            1 => "Leyendo la documentación",
            2 => "Grabando la voz",
            3 => "Sincronizando los subtítulos",
            _ => "",
        }
        .into();
    } else if let Some(name) = text.strip_prefix("Espacio de trabajo aislado: ") {
        t.order.job = Some(name.trim().into());
    } else if let Some(rest) = text.strip_prefix("[Estudio] ") {
        if t.step < 5 {
            t.step = 5;
            t.step_at = Instant::now();
        }
        if let Some((what, share)) = rest.split_once(" (") {
            t.note = what.into();
            // El montaje se lleva casi todo el tiempo; lo anterior son preparativos.
            let share = share.split(' ').next().and_then(|n| n.parse::<f32>().ok()).unwrap_or(0.0) / 100.0;
            t.part = if what == "Montando" { 0.15 + 0.85 * share } else { t.part.max(0.15 * share) };
        }
    } else if let Some(note) = explain_step(text) {
        t.note = note;
    }
    if matches!(level, "ERROR" | "CRITICAL") {
        t.error = text.trim_start_matches("Error crítico durante la ejecución del pipeline: ").chars().take(400).collect();
    }
}

fn explain_step(text: &str) -> Option<String> {
    let has = |s: &str| text.contains(s);
    Some(if has("está saturado") || has("Alta demanda") {
        "Gemini está saturado; probando otro modelo".into()
    } else if let Some((_, note)) = [
        ("ángulo", "Buscando qué hace única esta historia"),
        ("pistas", "Eligiendo las pistas"),
        ("preguntas", "Buscando mitos y verdades"),
        ("candidatos", "Buscando qué entra en la lista"),
        ("orden del", "Ordenando la lista"),
        ("ortografía", "Repasando la ortografía"),
        ("fotos para", "Eligiendo más fotos para cada escena"),
        ("espectador", "Un espectador de prueba lee el guion"),
        ("tono y sonidos", "Eligiendo el tono de la voz y los sonidos de fondo"),
        ("otro comienzo", "Buscando otra forma de empezar"),
    ]
    .iter()
    .find(|(task, _)| has(&format!("Solicitando {task}")))
    {
        (*note).into()
    } else if let Some(angle) = text.strip_prefix("Ángulo: ") {
        angle.split(" | Apertura").next()?.into()
    } else if has("Solicitando guion a") {
        "Escribiendo el guion".into()
    } else if text.starts_with("Guion ") && has("observaci") {
        "Corrigiendo el guion".into()
    } else if text.starts_with("Referencia «") {
        "Leyendo la documentación".into()
    } else if has("Buscando candidato para Escena") {
        "Buscando imágenes en archivos históricos".into()
    } else if has("[QA Lote]") {
        "Comprobando que cada imagen corresponda a la historia".into()
    } else if has("Cloudflare Workers AI") {
        "Creando con IA las imágenes que faltan".into()
    } else if has("Enviando el video completo") || has("Alojando video") || has("Subiendo a YouTube") {
        "Subiendo el video".into()
    } else if let Some((_, share)) = text.split_once("Progreso de envío a Buffer: ").or_else(|| text.split_once("Progreso de subida a YouTube: ")) {
        format!("Subiendo el video ({share})")
    } else if has("Abriendo el navegador") {
        "Da permiso en el navegador que se ha abierto".into()
    } else if has("[Revisión] Mirando") {
        "Revisando el video terminado".into()
    } else if has("Regrabando la escena") {
        "Grabando la frase nueva".into()
    } else if has("Copies listos") {
        "Textos listos; enviando a las redes".into()
    } else {
        return None;
    })
}

/// Motivo del fallo con lo que se puede hacer al respecto.
pub fn explain(message: &str) -> String {
    let m = message.to_lowercase();
    let has = |words: &[&str]| words.iter().any(|w| m.contains(w));
    let known = if m.contains("not accessible by personal access token") || (m.contains("403") && m.contains("github")) {
        "El token GITHUB_CDN_TOKEN no puede escribir en video-assets. Actívale «Contents: Read and write» en GitHub o ejecuta «gh auth login»."
    } else if has(&["bad credentials", "github_cdn_token"]) || (m.contains("401") && has(&["github", "cdn"])) {
        "El token GITHUB_CDN_TOKEN venció. Renuévalo en GitHub o ejecuta «gh auth login»."
    } else if m.contains("not available on the free plan") {
        "Buffer ya no publica en YouTube con su plan gratuito. Conecta YouTube en Ajustes y lo publica esta aplicación."
    } else if has(&["maximum number of posts", "allows in a day", "daily posting limit"]) {
        "Buffer ya había enviado el máximo de videos de ese día a este canal. Vuelve a publicarlo."
    } else if m.contains("could not be read from its url") {
        "Buffer no pudo leer el video. Revisa tu conexión y vuelve a intentarlo."
    } else if has(&["not_connected", "no conectad"]) {
        "Esa cuenta no está conectada en Buffer. Conéctala en buffer.com y reinténtalo."
    } else if m.contains("no fue posible alojar") {
        "No se pudo subir el video. Revisa la conexión y el token de GitHub."
    } else if m.contains("redactar los textos") {
        "No se pudieron redactar los textos. Revisa la conexión y la clave de Gemini."
    } else if m.contains("limit") && has(&["reach", "límite"]) {
        "Buffer alcanzó el límite del plan gratuito. Libera su cola o espera a mañana."
    } else if m.contains("unauthorized") || m.contains("401") {
        "Buffer rechazó la clave. Revisa BUFFER_ACCESS_TOKEN en el archivo .env."
    } else if has(&["resource_exhausted", "quota", "cuota"]) {
        "Se agotó la cuota gratuita de Gemini por hoy. Se renueva cada día; vuelve a intentarlo más tarde."
    } else if has(&["getaddrinfo", "connection", "conexión", "internet", "timed out"]) {
        "No hay conexión o un servicio no respondió. Revisa internet y vuelve a intentarlo."
    } else if has(&["no space left", "espacio en disco"]) {
        "El disco está lleno. Libera espacio y vuelve a intentarlo."
    } else {
        ""
    };
    if known.is_empty() { message.trim().to_string() } else { known.into() }
}

fn reason(t: &Task) -> String {
    if t.code.is_some_and(|c| c != 0) && !t.cancelled { explain(&t.error) } else { String::new() }
}

fn snapshot(t: &Task, seen: (u64, usize)) -> Value {
    let from = if seen.0 == t.order.id { seen.1.min(t.lines.len()) } else { 0 };
    json!({
        "id": t.order.id, "kind": t.order.kind, "title": t.order.title, "job": t.order.job, "step": t.step, "part": t.part, "step_seconds": t.step_at.elapsed().as_secs(),
        "note": t.note, "seconds": t.ended.unwrap_or_else(|| t.started.elapsed()).as_secs(), "done": t.code.is_some(), "code": t.code, "cancelled": t.cancelled,
        "error": reason(t), "lines": &t.lines[from..], "next": t.lines.len(),
    })
}

/// Los dos puestos y la cola. `seen`: tarea y líneas de registro que la interfaz ya tiene de cada puesto.
pub fn work(seen: [(u64, usize); 2]) -> Value {
    let board = board();
    let desk = |d: Desk| board.desks[d as usize].as_ref().map(|t| snapshot(t, seen[d as usize]));
    json!({
        "make": desk(Desk::Make), "finish": desk(Desk::Finish), "paused": board.paused, "endings": board.endings,
        "waiting": board.waiting.iter().map(|o| json!({"id": o.id, "kind": o.kind, "title": o.title, "job": o.job})).collect::<Vec<_>>(),
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    fn order(id: u64, topic: &str) -> Order {
        Order { id, kind: "create".into(), title: topic.into(), job: None, args: vec![topic.into()] }
    }

    fn task(order: Order) -> Task {
        let now = Instant::now();
        Task { order, started: now, ended: None, step: 0, step_at: now, part: 0.0, note: String::new(), error: String::new(), lines: vec![], code: None, cancelled: false, pid: 0, lock: None }
    }

    fn busy_board() -> Board {
        Board { desks: [Some(task(order(1, "Uno"))), None], waiting: vec![], paused: String::new(), failures: 0, endings: vec![], last: 1 }
    }

    #[test]
    fn the_log_becomes_progress() {
        let mut t = task(order(1, "x"));
        absorb(
            &mut t,
            "\u{1b}[32m2026-12-27 02:52:58\u{1b}[0m | \u{1b}[1mINFO    \u{1b}[0m | \u{1b}[36mmain\u{1b}[0m:\u{1b}[36mx\u{1b}[0m:\u{1b}[36m9\u{1b}[0m - \u{1b}[1mEspacio de trabajo aislado: tema_9x16\u{1b}[0m",
        );
        assert_eq!(t.order.job.as_deref(), Some("tema_9x16"));
        absorb(&mut t, ">>> [1/1] [PASO 4/6] Generando imágenes...");
        assert_eq!(t.step, 4);
        absorb(&mut t, "2026-12-27 02:52:58.1 | INFO     | src.studio_engine:f:1 - [Estudio] Montando (50 %)...");
        assert_eq!((t.step, t.note.as_str()), (5, "Montando"));
        assert!((t.part - 0.575).abs() < 1e-4);
        absorb(&mut t, "2026-12-27 02:52:58.1 | ERROR    | main:f:1 - 429 RESOURCE_EXHAUSTED");
        assert!(explain(&t.error).contains("cuota gratuita"));
    }

    #[test]
    fn unknown_errors_are_shown_as_they_are() {
        assert_eq!(explain("Falta evidencia en la escena 2."), "Falta evidencia en la escena 2.");
    }

    #[test]
    fn a_youtube_failure_says_what_to_do() {
        assert!(explain("Automatic publishing to YouTube is not available on the Free plan right now.").contains("Ajustes"));
        assert!(explain("This post would go over this channel's daily posting limit").contains("Vuelve a publicarlo"));
    }

    #[test]
    fn videos_wait_their_turn_and_are_not_repeated() {
        let mut b = busy_board();
        assert!(!b.take(order(2, "Dos")).unwrap());
        assert!(b.take(order(3, "Dos")).is_err() && b.take(order(4, "Uno")).is_err());
        assert_eq!(b.waiting.iter().map(|o| o.title.as_str()).collect::<Vec<_>>(), ["Dos"]);
    }

    #[test]
    fn finished_videos_can_be_published_while_another_is_made() {
        assert_eq!((Desk::of("create"), Desk::of("record"), Desk::of("publish"), Desk::of("export")), (Desk::Make, Desk::Make, Desk::Finish, Desk::Finish));
        assert!(!busy_board().busy(Desk::Finish));
    }

    #[test]
    fn the_queue_stops_after_two_failures_or_when_the_user_stops_it() {
        let mut b = busy_board();
        b.waiting = vec![order(2, "Dos"), order(3, "Tres")];
        b.follow(false, false);
        assert!(b.paused.is_empty(), "un fallo suelto no para la cola");
        b.follow(true, false);
        b.follow(false, false);
        assert!(b.paused.is_empty(), "no eran seguidos");
        b.follow(false, false);
        assert!(b.paused.contains("dos videos"));
        b.paused.clear();
        b.follow(false, true);
        assert!(b.paused.contains("detenido"));
        b.waiting.clear();
        b.follow(true, false);
        assert!(b.paused.is_empty());
    }

    #[test]
    fn a_new_task_sends_its_log_from_the_start() {
        let mut t = task(order(7, "x"));
        t.lines = vec!["a".into(), "b".into()];
        assert_eq!(snapshot(&t, (6, 2))["lines"].as_array().unwrap().len(), 2);
        assert_eq!(snapshot(&t, (7, 1))["lines"].as_array().unwrap().len(), 1);
    }
}
