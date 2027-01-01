//! Trabajos en disco vistos desde la aplicación: listado, detalle, cambios del usuario y comprobaciones del equipo.
use std::collections::HashSet;
use std::fs;
use std::path::{Path, PathBuf};
use std::sync::Mutex;
use std::time::{Duration, SystemTime};

use serde_json::{Value, json};

use crate::job::{Edits, photo_file, place_and_date};
use crate::server::media_url;
use crate::tasks::explain;
use crate::util::{Res, command, env_file, fold, free_gb, jobs_dir, python, read_json, root, run, stamp, utc_now, work_dir, write_atomic, write_json};

/// Un identificador es el nombre de su carpeta; nada de rutas.
pub fn folder(id: &str) -> Res<PathBuf> {
    let clean = !id.is_empty() && id.len() < 160 && id.chars().all(|c| c.is_ascii_alphanumeric() || matches!(c, '_' | '-'));
    let dir = jobs_dir().join(id);
    if clean && dir.is_dir() { Ok(dir) } else { Err("Ese video ya no existe.".into()) }
}

fn list<'a>(v: &'a Value, key: &str) -> impl Iterator<Item = &'a Value> {
    v[key].as_array().into_iter().flatten()
}

/// Sin etiquetas ni emojis: aquí es el nombre del video, no el texto para las redes.
fn clean_title(text: &str) -> String {
    let plain: String = text.chars().filter(|c| (*c as u32) < 0x2600 || (0x3000..0xFE00).contains(&(*c as u32))).collect();
    plain.split_whitespace().filter(|w| !w.starts_with('#') && *w != "|").collect::<Vec<_>>().join(" ")
}

fn published(publication: &Value) -> Option<&'static str> {
    let states: Vec<&str> = publication["platforms"].as_object()?.values().map(|p| p["status"].as_str().unwrap_or("")).collect();
    let sent = states.iter().filter(|s| matches!(**s, "success" | "scheduled")).count();
    match sent {
        _ if states.is_empty() => None,
        0 => Some("publish_failed"),
        n if n < states.len() => Some("partial"),
        _ if states.contains(&"scheduled") => Some("scheduled"),
        _ => Some("published"),
    }
}

struct Files {
    dir: PathBuf,
    report: Value,
    publication: Value,
    script: Value,
    request: Value, // lo que se pidió: existe aunque el trabajo fallara al empezar
}

impl Files {
    fn read(dir: PathBuf) -> Files {
        let script = [dir.join("aligned_scenes.json"), dir.join("script.json")].into_iter().find(|p| p.is_file()).map_or(Value::Null, |p| read_json(&p));
        Files { report: read_json(&dir.join("quality_report.json")), publication: read_json(&dir.join("publication.json")), request: read_json(&dir.join("request.json")), script, dir }
    }
    fn video(&self) -> Option<PathBuf> {
        self.report["video_path"].as_str().map(PathBuf::from).filter(|p| p.is_file())
    }
    fn status(&self) -> &str {
        let own = self.report["status"].as_str().unwrap_or("");
        if own == "discarded" || self.request["discarded"] == true {
            return "discarded";
        }
        published(&self.publication).unwrap_or(match (own, self.video()) {
            // Con el guion escrito no hay que empezar de cero, se parara a propósito o por un fallo.
            ("", _) if self.request["topic"].is_string() && self.dir.join("script.json").is_file() => "script",
            ("", _) | (_, None) => "draft",
            _ if self.report["pending_render"] == true => "stale",
            _ => own,
        })
    }
    /// Lo que anotó el revisor final (src/final_review.py). Vale para el video que miró o mientras se corrige lo que señaló.
    fn review(&self) -> Value {
        let found = read_json(&self.dir.join("revision_final.json"));
        let same = found["master"].is_string() && found["master"] == self.report["master_sha256"];
        if same || self.report["pending_render"] == true { found } else { Value::Null }
    }
    fn topic(&self) -> Option<&str> {
        [&self.report["topic"], &self.script["topic"], &self.request["topic"]].into_iter().find_map(Value::as_str).filter(|t| !t.is_empty())
    }
    /// Tipo de video. Los trabajos anteriores a los tipos son todos historias.
    fn format(&self) -> &str {
        [&self.script["format"], &self.request["format"]].into_iter().find_map(Value::as_str).unwrap_or(KINDS[0])
    }
    fn title(&self) -> String {
        [&self.report["title"], &self.script["metadata"]["title"], &self.report["topic"], &self.request["topic"]]
            .into_iter()
            .filter_map(Value::as_str)
            .map(clean_title)
            .find(|t| !t.is_empty())
            .unwrap_or_else(|| self.dir.file_name().unwrap_or_default().to_string_lossy().replace('_', " "))
    }
    fn seconds(&self) -> Option<f64> {
        self.report["media_report"]["duration_s"].as_f64().or_else(|| list(&self.script, "scenes").last()?["end_time"].as_f64())
    }
    fn tall(&self) -> bool {
        let manifest = read_json(&self.dir.join("images/image_manifest.json"));
        [&manifest["aspect_ratio"], &self.request["aspect_ratio"]].into_iter().find_map(Value::as_str).map_or(!self.dir.to_string_lossy().contains("16x9"), |a| a != "16:9")
    }
    fn created(&self) -> String {
        // La carpeta termina en AAAAMMDD_HHMMSS; sirve también si el trabajo no llegó a tener informe.
        let name = self.dir.file_name().unwrap_or_default().to_string_lossy().into_owned();
        let digits: String = name.chars().rev().filter(char::is_ascii_digit).take(14).collect::<Vec<_>>().into_iter().rev().collect();
        match self.report["created_at"].as_str() {
            Some(date) => date.into(),
            None if digits.len() == 14 => format!("{}-{}-{}T{}:{}:{}", &digits[..4], &digits[4..6], &digits[6..8], &digits[8..10], &digits[10..12], &digits[12..]),
            None => String::new(),
        }
    }
    fn platforms(&self) -> Value {
        let mut all = self.publication["platforms"].clone();
        for info in all.as_object_mut().into_iter().flat_map(|m| m.values_mut()) {
            if info["status"] == "error" || info["status"] == "not_connected" {
                info["message"] = explain(info["message"].as_str().unwrap_or("No hubo respuesta.")).into();
            }
        }
        all
    }
}

pub fn library() -> Value {
    let mut jobs: Vec<(String, Value)> = fs::read_dir(jobs_dir())
        .into_iter()
        .flatten()
        .flatten()
        .filter(|d| d.path().is_dir())
        .map(|d| Files::read(d.path()))
        .filter(|f| f.report.is_object() || f.publication.is_object() || f.request.is_object())
        .map(|f| {
            let created = f.created();
            let id = f.dir.file_name().unwrap_or_default().to_string_lossy().into_owned();
            let poster = f.video().map_or_else(|| stamp(&f.dir.join("images/image_manifest.json")), |v| stamp(&v));
            let entry = json!({"id": id, "title": f.title(), "status": f.status(), "created": created, "seconds": f.seconds(), "tall": f.tall(), "format": f.format(), "sent": f.publication["published_at"], "plan": f.request["plan"], "variant": f.request["variant_of"].is_string(),
                "platforms": f.platforms(), "poster": format!("/poster?id={id}&v={poster}")});
            (created, entry)
        })
        .collect();
    jobs.sort_by(|a, b| b.0.cmp(&a.0));
    json!({"jobs": jobs.into_iter().map(|j| j.1).collect::<Vec<_>>(), "queue": queue().len(), "free_gb": free_gb(work_dir()), "synced": read_json(&synced())["at"]})
}

fn synced() -> PathBuf {
    work_dir().join("cache/resultados.json")
}

/// Última comprobación con las redes: cuándo fue y qué envíos fallaron.
pub fn news() -> Value {
    let last = read_json(&synced());
    json!({"at": last["at"], "failed": last["failed"]})
}

/// Pregunta a las redes qué pasó con lo publicado. Tarda unos segundos y no ocupa ningún puesto de trabajo.
pub fn sync() -> Res<()> {
    static TURN: Mutex<()> = Mutex::new(());
    let _turn = TURN.lock().unwrap_or_else(|e| e.into_inner());
    order(&["--sync-results"])
}

/// Una orden corta a Python; si falla, su motivo en lenguaje llano.
pub fn order(args: &[&str]) -> Res<()> {
    let out = python().arg("main.py").args(args).output().map_err(|e| format!("No se pudo abrir Python: {e}. Ejecuta instalar.bat."))?;
    if out.status.success() {
        return Ok(());
    }
    let log = String::from_utf8_lossy(&out.stderr);
    let last = log.lines().rev().find_map(|l| l.split_once("| ERROR").or_else(|| l.split_once("| CRITICAL")).and_then(|(_, r)| r.split_once(" - ")).map(|(_, m)| m.trim()));
    Err(explain(last.unwrap_or("La orden no se pudo completar.").trim_start_matches("Error crítico durante la ejecución del pipeline: ")).into())
}

/// ¿Hay algo enviado que la red aún no haya confirmado, o programado cuya hora ya pasó?
fn on_the_way(publication: &Value, now: &str) -> bool {
    publication["platforms"].as_object().into_iter().flat_map(|m| m.values()).any(|p| match p["status"].as_str() {
        Some("success") => p["confirmed"] != true && (p["post_id"].is_string() || p["video_id"].is_string()),
        Some("scheduled") => p["due_at"].as_str().is_some_and(|due| due.get(..19).is_some_and(|due| due < now)),
        _ => false,
    })
}

/// Mientras la aplicación está abierta, comprueba lo que está en camino a los pocos minutos y las cifras cada pocas horas.
pub fn follow() {
    const SOON: Duration = Duration::from_secs(120);
    const CALM: Duration = Duration::from_secs(4 * 3600);
    let mut wait = SOON;
    loop {
        std::thread::sleep(Duration::from_secs(20));
        let now = utc_now();
        let publications = || fs::read_dir(jobs_dir()).into_iter().flatten().flatten().map(|d| d.path().join("publication.json")).filter(|p| p.is_file());
        if publications().next().is_none() || env_file().get("BUFFER_ACCESS_TOKEN").is_none_or(|t| t.is_empty()) {
            continue;
        }
        crate::comments::go_round();
        let pending = publications().any(|p| on_the_way(&read_json(&p), &now));
        let age = fs::metadata(synced()).and_then(|m| m.modified()).ok().and_then(|t| SystemTime::now().duration_since(t).ok()).unwrap_or(CALM);
        wait = if pending { wait } else { SOON };
        if age >= if pending { wait } else { CALM } {
            // Buffer admite 3.000 consultas al mes: si algo no llega, se pregunta cada vez menos.
            wait = (wait * 2).min(CALM);
            if sync().is_err() {
                std::thread::sleep(Duration::from_secs(600));
            }
            crate::comments::keep_fresh();
        }
    }
}

/// Lo necesario para ver un video y decidir si sale: el archivo, sus avisos y la huella de lo que se está viendo.
pub fn screening(id: &str) -> Res<Value> {
    let f = Files::read(folder(id)?);
    Ok(json!({"video": f.video().as_deref().map(media_url), "sha": f.report["master_sha256"], "reasons": f.report["reasons"], "review": f.review()}))
}

/// ¿Está esa red conectada en Buffer? Se apunta al comprobar los resultados (src/results.py).
pub fn in_buffer(service: &str) -> bool {
    list(&read_json(&work_dir().join("cache/canales.json")), "services").any(|s| s == service)
}

/// La otra versión de un video con dos comienzos: su copia o su original.
fn twin(id: &str, request: &Value) -> Value {
    let original = request["variant_of"].as_str().and_then(|o| folder(o).ok());
    let copy = || {
        let mut found: Vec<PathBuf> = fs::read_dir(jobs_dir()).into_iter().flatten().flatten().map(|d| d.path()).filter(|d| read_json(&d.join("request.json"))["variant_of"] == id).collect();
        found.sort();
        found.into_iter().rev().find(|d| Files::read(d.clone()).status() != "discarded")
    };
    let is_copy = original.is_some();
    let Some(dir) = original.or_else(copy) else { return Value::Null };
    let f = Files::read(dir);
    let name = f.dir.file_name().unwrap_or_default().to_string_lossy().into_owned();
    let poster = f.video().map(|v| format!("/poster?id={name}&v={}", stamp(&v)));
    json!({"id": name, "copy": !is_copy, "line": f.script["scenes"][0]["narration_text"], "poster": poster, "seconds": f.seconds(), "platforms": f.platforms(), "current": f.video().is_some() && f.report["pending_render"] != true})
}

pub fn detail(id: &str) -> Res<Value> {
    let f = Files::read(folder(id)?);
    let manifest = read_json(&f.dir.join("images/image_manifest.json"));
    let edits = Edits::load(&f.dir);
    let changes = read_json(&f.dir.join(REVISION));
    let failing: Vec<usize> = list(&f.report, "failing_scenes").filter_map(Value::as_u64).map(|n| n as usize).collect();
    let scenes: Vec<Value> = list(&f.script, "scenes")
        .enumerate()
        .map(|(i, s)| {
            let n = i + 1;
            let entry = &manifest["scenes"][n.to_string()];
            let image = f.dir.join(format!("images/scene_{n:03}.png"));
            let (place, date) = place_and_date(s["location_date_tag"].as_str().unwrap_or(""), s["narration_text"].as_str().unwrap_or(""));
            let credit = &entry["credit"];
            let name = [&credit["label"], &credit["title"]].into_iter().filter_map(Value::as_str).find(|t| !t.is_empty()).map(|t| t.trim_start_matches("Archivo:").trim_start_matches("File:"));
            let photo = |id: &str, e: &Value| {
                let file = f.dir.join(format!("images/{}.png", photo_file(id)));
                let name =
                    [&e["credit"]["label"], &e["credit"]["title"]].into_iter().filter_map(Value::as_str).find(|t| !t.is_empty()).map(|t| t.trim_start_matches("Archivo:").trim_start_matches("File:"));
                file.is_file().then(
                    || json!({"id": id, "image": media_url(&file), "credit": name, "license": e["credit"]["license"], "clip": e["clip"].is_object(), "dropped": edits.without.iter().any(|w| w == id)}),
                )
            };
            let more: Vec<Value> = list(entry, "more").filter_map(|m| photo(m["id"].as_str()?, m)).collect();
            let line = changes["lines"][n.to_string()].as_str().or(s["narration_text"].as_str()).unwrap_or("");
            let remark = list(&f.script, "remarks").find(|r| r["line"] == s["narration_text"]);
            let leaves = list(&f.script["viewer"], "left").find(|l| l["line"] == s["narration_text"]);
            json!({
                "n": n, "text": line, "written": s["narration_text"], "part": s["part"], "remark": remark, "a": s["start_time"], "b": s["end_time"], "place": place, "date": date,
                "image": image.is_file().then(|| media_url(&image)),
                "source": entry["source"], "audit": entry["audit"], "reason": entry["reason"], "clip": entry["clip"].is_object(),
                "failing": failing.contains(&n), "hidden": edits.hidden.contains(&n), "dropped": edits.without.iter().any(|w| *w == n.to_string()), "more": more,
                "credit": name, "license": credit["license"],
                "query": list(s, "archive_queries").next(), "leaves": leaves.map(|l| &l["why"]), "tone": s["tone"],
                "sound": edits.sounds.get(&n.to_string()).map(String::as_str).or(s["sound"].as_str()).unwrap_or(""),
            })
        })
        .collect();
    let video = f.video();
    let ready = f.dir.join("aligned_scenes.json").is_file() && f.dir.join("audio/narration.mp3").is_file();
    let hook = edits.hook.clone().or_else(|| f.script["hook_text"].as_str().map(str::to_owned));
    let mood = edits.mood.clone().or_else(|| f.script["visual_contract"]["music_mood"].as_str().map(str::to_owned));
    Ok(json!({
        "id": id, "title": f.title(), "topic": f.topic(), "minutes": f.request["minutes"], "status": f.status(), "created": f.created(), "seconds": f.seconds(),
        "tall": f.tall(), "format": f.format(), "hook": hook, "mood": mood, "silent": edits.silent, "question": f.script["closing_question"],
        "youtube": youtube()["connected"], "facebook": in_buffer("facebook"), "twin": twin(id, &f.request), "starts": starts(&f, &json!(hook)), "openings": f.script["openings"], "viewer": f.script["viewer"], "sounds": sounds(), "quiet": edits.quiet, "acts": f.report["voice_report"]["voice"]["provider"] == "gemini", "writer": f.script["written_by"], "unchecked": list(&f.script, "unverified").any(|n| n.as_str().is_some_and(|n| n.contains("no se pudieron contrastar"))),
        "reasons": f.report["reasons"], "review": f.review(), "plan": f.request["plan"], "reviewed": f.report.is_object(), "previewable": ready && !scenes.is_empty() && f.report.is_object(),
        "voice": media_url(&f.dir.join("audio/narration.mp3")), "video": video.as_deref().map(media_url), "megabytes": video.as_deref().and_then(|v| v.metadata().ok()).map(|m| m.len() as f64 / 1048576.0),
        "current": video.is_some() && f.report["pending_render"] != true, "platforms": f.platforms(), "copy": f.publication["copy_source"], "scenes": scenes,
    }))
}

/// Sonidos de fondo que se pueden elegir, con el nombre que se enseña.
fn sounds() -> Value {
    let all = read_json(&crate::sound::background("x").with_file_name("catalogo.json"));
    all.as_object().into_iter().flatten().map(|(key, sound)| (key.clone(), sound["name"].clone())).collect::<serde_json::Map<_, _>>().into()
}

/// La escena, sin contar la primera, que más palabras comparte con una frase, o 0: su foto es la que mejor la enseña.
fn closest(line: &str, scenes: &[&str]) -> usize {
    let words = |t: &str| fold(t).split(|c: char| !c.is_alphanumeric()).filter(|w| w.len() > 3).map(str::to_owned).collect::<HashSet<_>>();
    let said = words(line);
    let shared = scenes.iter().enumerate().skip(1).map(|(n, s)| (words(s).intersection(&said).count(), std::cmp::Reverse(n + 1)));
    shared.max().filter(|(k, _)| *k > 0).map_or(0, |(_, n)| n.0)
}

/// Maneras de empezar el video: la actual y las otras, que se pidieron después o dejó escritas el guionista (src/variants.py). De estas
/// últimas, solo las que el video cuenta: al corregir el guion se pudo quitar aquello de lo que hablaban.
fn starts(f: &Files, hook: &Value) -> Vec<Value> {
    let now = f.script["scenes"][0]["narration_text"].as_str().unwrap_or("");
    let asked = read_json(&f.dir.join("estudio/comienzos.json"));
    let written = || list(&f.script, "openings").zip(list(&f.script, "hooks")).map(|(line, hook)| json!({"line": line, "hook": hook})).collect::<Vec<_>>();
    let others = asked.as_array().cloned().unwrap_or_else(written).into_iter().filter(|s| s["line"].as_str().is_some_and(|l| !l.trim().is_empty() && l.trim() != now) && s["hook"].as_str().is_some_and(|h| !h.is_empty()));
    let scenes: Vec<&str> = list(&f.script, "scenes").map(|s| s["narration_text"].as_str().unwrap_or("")).collect();
    let others = others.map(|s| json!({"line": s["line"], "hook": s["hook"], "scene": closest(s["line"].as_str().unwrap_or(""), &scenes)})).filter(|s| asked.is_array() || s["scene"] != 0);
    std::iter::once(json!({"line": now, "hook": hook})).chain(others.take(2)).collect()
}

const REVISION: &str = "revision.json";

/// Frases que el usuario cambia al leer el guion. Se guardan aparte y Python las incorpora al grabar; vacía, quita la escena.
pub fn revise(id: &str, lines: &Value) -> Res<()> {
    let f = Files::read(folder(id)?);
    if f.status() != "script" {
        return Err("Ese guion ya está grabado. Cambia la frase desde su escena.".into());
    }
    let written: Vec<&str> = list(&f.script, "scenes").map(|s| s["narration_text"].as_str().unwrap_or("")).collect();
    let path = f.dir.join(REVISION);
    let mut all = Some(read_json(&path)).filter(|v| v["lines"].is_object()).unwrap_or_else(|| json!({"lines": {}}));
    for (n, text) in lines.as_object().into_iter().flatten() {
        let old = n.parse::<usize>().ok().and_then(|n| written.get(n.wrapping_sub(1))).ok_or("Esa escena ya no existe.")?;
        let text = sentence(text.as_str().unwrap_or(""))?;
        let kept = all["lines"].as_object_mut().ok_or("Cambios ilegibles")?;
        if text == **old {
            kept.shift_remove(n);
        } else {
            kept.insert(n.clone(), text.into());
        }
    }
    write_json(&path, &all)
}

/// Una frase para la voz: en una línea y de un tamaño que se pueda decir en una escena.
pub fn sentence(text: &str) -> Res<String> {
    let text = text.split_whitespace().collect::<Vec<_>>().join(" ");
    if text.chars().count() > 320 { Err("Esa frase es demasiado larga para una escena: máximo 320 letras.".into()) } else { Ok(text) }
}

/// Guarda la clave descargada de Google tras comprobar que es de una aplicación de escritorio.
pub fn save_google_key(bytes: &[u8]) -> Res<()> {
    let key: Value = serde_json::from_slice(bytes).map_err(|_| "Ese archivo no es la clave de Google. Es un .json que empieza por «client_secret».")?;
    let has = |name: &str| key["installed"][name].as_str().is_some_and(|v| !v.is_empty());
    if !has("client_id") || !has("client_secret") {
        return Err(if key["web"].is_object() {
            "Esa clave es de tipo «Web». Crea otra eligiendo «Desktop app»."
        } else {
            "Ese archivo no es la clave de Google. Es un .json que empieza por «client_secret»."
        }
        .into());
    }
    write_json(&root().join(env_file().get("YOUTUBE_CLIENT_SECRET_FILE").map_or("client_secrets.json", String::as_str)), &key)
}

/// Qué falta para publicar en YouTube sin intermediarios.
pub fn youtube() -> Value {
    let file = |key: &str, usual: &str| root().join(env_file().get(key).filter(|v| !v.is_empty()).map_or(usual, String::as_str)).is_file();
    json!({"key": file("YOUTUBE_CLIENT_SECRET_FILE", "client_secrets.json"), "connected": file("YOUTUBE_TOKEN_FILE", "token.json"), "channel": read_json(&work_dir().join("cache/youtube.json"))["channel"]})
}

/// Las ideas guardadas, sin las que ya se han encargado.
pub fn ideas() -> Value {
    let mut found = read_json(&work_dir().join("cache/ideas.json"));
    let asked: Vec<Value> = fs::read_dir(jobs_dir()).into_iter().flatten().flatten().map(|d| read_json(&d.path().join("request.json"))["topic"].take()).collect();
    if let Some(ideas) = found["ideas"].as_array_mut() {
        ideas.retain(|i| !asked.contains(&i["topic"]));
        ideas.truncate(12);
    }
    found
}

/// El máster deja de valer en cuanto algo cambia: no se puede publicar hasta volver a montarlo.
fn outdate(dir: &Path) -> Res<()> {
    let path = dir.join("quality_report.json");
    let mut report = read_json(&path);
    if report.is_object() {
        report["pending_render"] = true.into();
        report["status"] = "needs_review".into();
        write_json(&path, &report)?;
    }
    Ok(())
}

pub const MOODS: [&str; 7] = ["epic_history", "mystery_intrigue", "tragic_drama", "science_wonder", "riddle", "verdict", "countdown"];
/// Tipos de video, como en src/formats.py.
pub const KINDS: [&str; 4] = ["historia", "quien", "mito", "ranking"];

pub fn edit(id: &str, change: &Value) -> Res<()> {
    let dir = folder(id)?;
    let before = Edits::load(&dir);
    let mut edits = before.clone();
    if let Some(hook) = change["hook"].as_str() {
        let hook = hook.split_whitespace().collect::<Vec<_>>().join(" ");
        if hook.chars().count() > 70 {
            return Err("El titular es demasiado largo: máximo 70 letras.".into());
        }
        edits.hook = Some(hook);
    }
    if let Some(mood) = change["mood"].as_str() {
        edits.silent = mood == "none";
        if MOODS.contains(&mood) {
            edits.mood = Some(mood.into());
        }
    }
    if let (Some(n), Some(hide)) = (change["scene"].as_u64(), change["hidden"].as_bool()) {
        edits.hidden.retain(|h| *h != n as usize);
        if hide {
            edits.hidden.push(n as usize);
            edits.hidden.sort_unstable();
        }
    }
    if let (Some(n), Some(sound)) = (change["scene"].as_u64(), change["sound"].as_str()) {
        if !sound.is_empty() && !crate::sound::background(sound).is_file() {
            return Err("Ese sonido no está en la aplicación.".into());
        }
        edits.sounds.insert(n.to_string(), sound.into());
        edits.quiet = false;
    }
    if let Some(quiet) = change["quiet"].as_bool() {
        edits.quiet = quiet;
    }
    if let Some(photo) = change["opening"].as_str() {
        if !is_photo(photo) {
            return Err("Esa foto no existe.".into());
        }
        edits.opening = Some(photo.into());
    }
    if let (Some(photo), Some(drop)) = (change["photo"].as_str(), change["drop"].as_bool()) {
        if !is_photo(photo) {
            return Err("Esa foto no existe.".into());
        }
        edits.without.retain(|w| w != photo);
        if drop {
            edits.without.push(photo.into());
            edits.without.sort_unstable();
        }
    }
    if edits != before {
        edits.save(&dir)?;
        outdate(&dir)?;
    }
    Ok(())
}

/// Nombre de una foto: número de escena y, si acompaña a otra, una letra.
pub fn is_photo(id: &str) -> bool {
    let digits = id.trim_end_matches(['b', 'c', 'v']);
    (1..=3).contains(&digits.len()) && digits.chars().all(|c| c.is_ascii_digit()) && id.len() - digits.len() <= 1
}

pub fn discard(id: &str, away: bool) -> Res<()> {
    let dir = folder(id)?;
    let path = dir.join("quality_report.json");
    let mut report = read_json(&path);
    if report.is_object() {
        report["status"] = if away { "discarded" } else { "needs_review" }.into();
        return write_json(&path, &report);
    }
    let path = dir.join("request.json");
    let mut request = Some(read_json(&path)).filter(Value::is_object).unwrap_or_else(|| json!({}));
    request["discarded"] = away.into();
    write_json(&path, &request)
}

/// Portada del video: un fotograma del máster o, si aún no existe, su primera imagen aprobada.
pub fn poster(id: &str) -> Res<Vec<u8>> {
    static TURN: Mutex<()> = Mutex::new(());
    let f = Files::read(folder(id)?);
    let Some(video) = f.video() else {
        let manifest = read_json(&f.dir.join("images/image_manifest.json"));
        let scenes = manifest["scenes"].as_object().ok_or("Sin imágenes")?;
        let shown = scenes.iter().find(|(_, s)| s["audit"] == "approved").or_else(|| scenes.iter().find(|(_, s)| s["source"] != "procedural"));
        let n = shown.map(|(n, _)| n.clone()).ok_or("Sin imágenes")?;
        return thumb(&f.dir.join(format!("images/scene_{:03}.png", n.parse::<usize>()?)), 540);
    };
    let path = work_dir().join(format!("cache/miniaturas/{}.jpg", stamp(&video)));
    if !path.is_file() {
        let _turn = TURN.lock().unwrap_or_else(|e| e.into_inner());
        fs::create_dir_all(path.parent().unwrap_or(&path))?;
        run(command("ffmpeg").args(["-y", "-v", "error", "-ss", "0.9", "-i"]).arg(&video).args(["-frames:v", "1", "-vf", "scale=540:-2", "-q:v", "3"]).arg(&path))?;
    }
    Ok(fs::read(path)?)
}

/// Miniatura en JPEG, calculada una vez por versión del archivo.
pub fn thumb(source: &Path, width: u32) -> Res<Vec<u8>> {
    let path = work_dir().join(format!("cache/miniaturas/{}_{width}.jpg", stamp(source)));
    if let Ok(ready) = fs::read(&path) {
        return Ok(ready);
    }
    let photo = image::open(source)?;
    let small = photo.thumbnail(width, width * 3).to_rgb8();
    let mut jpeg = Vec::new();
    image::codecs::jpeg::JpegEncoder::new_with_quality(&mut jpeg, 84).encode_image(&small)?;
    write_atomic(&path, &jpeg)?;
    Ok(jpeg)
}

fn queue() -> Vec<Value> {
    let folder = match work_dir() {
        work if work == root() => root().join("output/queue"),
        work => work.join("output/queue"),
    };
    let files = fs::read_dir(folder).into_iter().flatten().flatten().map(|f| f.path()).filter(|p| p.extension().is_some_and(|e| e == "json"));
    files.map(|p| read_json(&p)).filter(Value::is_object).collect()
}

/// Lo necesario para funcionar, con lo que hay que hacer si falta.
pub fn checks() -> Value {
    let env = env_file();
    let has = |key: &str| env.get(key).is_some_and(|v| !v.is_empty() && !v.starts_with("tu_"));
    let works = |cmd: &mut std::process::Command| cmd.output().is_ok_and(|o| o.status.success());
    let github = env.get("GITHUB_CDN_TOKEN").filter(|_| has("GITHUB_CDN_TOKEN")).and_then(|token| {
        let repo = env.get("GITHUB_CDN_REPO").filter(|r| !r.is_empty()).map_or("simonbermudez480-prog/video-assets", String::as_str);
        crate::util::status(&format!("https://api.github.com/repos/{repo}"), token)
    });
    let session = works(command("gh").args(["auth", "status"]));
    let mut items = Vec::new();
    let mut add = |name: &str, ok: bool, needed: bool, fix: &str| items.push(json!({"name": name, "ok": ok, "needed": needed, "fix": if ok { "" } else { fix }}));
    add("Python", works(python().arg("--version")), true, "Ejecuta instalar.bat para volver a instalarlo.");
    add("FFmpeg", works(command("ffmpeg").arg("-version")), true, "Ejecuta instalar.bat para volver a instalarlo.");
    add("Gemini: guion, voz y revisión", has("GEMINI_API_KEY"), true, "Añade GEMINI_API_KEY al archivo .env.");
    add("Buffer: publicar en redes", has("BUFFER_ACCESS_TOKEN"), true, "Añade BUFFER_ACCESS_TOKEN al archivo .env.");
    add("OpenRouter: otra IA revisa las respuestas a los comentarios", has("OPENROUTER_API_KEY"), false, "Opcional. Añade OPENROUTER_API_KEY al archivo .env. Sin ella, las revisa también Google.");
    add("GitHub: alojamiento de reserva", session || github == Some(200), false, "Opcional. Solo hace falta si falla el envío directo a Buffer: renueva GITHUB_CDN_TOKEN o ejecuta «gh auth login».");
    add(
        "Cloudflare: imágenes con IA",
        has("CLOUDFLARE_ACCOUNT_ID") && has("CLOUDFLARE_API_TOKEN"),
        false,
        "Opcional. Añade CLOUDFLARE_ACCOUNT_ID y CLOUDFLARE_API_TOKEN para crear las imágenes que falten.",
    );
    add("Pexels: fotos de stock", has("PEXELS_API_KEY"), false, "Opcional. Añade PEXELS_API_KEY para tener más fotos donde elegir.");
    add("Videos fuera de OneDrive", !work_dir().to_string_lossy().to_lowercase().contains("onedrive"), false, "Recomendado. Ejecuta mover_carpeta_trabajo.py para no llenar OneDrive.");
    json!({
        "items": items, "youtube": youtube(), "facebook": in_buffer("facebook"), "youtube_in_buffer": in_buffer("youtube"), "free_gb": free_gb(work_dir()), "work": work_dir().to_string_lossy(),
        "queue": queue().iter().map(|q| json!({"topic": q["topic"], "since": q["queued_at"], "attempts": q["attempts"], "error": q["last_error"].as_str().map(explain)})).collect::<Vec<_>>(),
    })
}

/// Páginas que la aplicación puede abrir en el navegador: las redes y la consola donde se crea la clave de YouTube.
pub fn is_known_site(url: &str) -> bool {
    let Some(host) = url.strip_prefix("https://").and_then(|r| r.split(['/', '?', '#']).next()) else { return false };
    ["youtube.com", "youtu.be", "instagram.com", "tiktok.com", "facebook.com", "buffer.com", "console.cloud.google.com"].iter().any(|site| host == *site || host.ends_with(&format!(".{site}")))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn an_id_is_never_a_path() {
        for bad in ["", "..", "../secreto", "C:/Windows", "a/b", "a\\b", "no_existe_este_trabajo"] {
            assert!(folder(bad).is_err(), "{bad}");
        }
    }

    #[test]
    fn a_start_is_shown_with_the_picture_of_what_it_says() {
        let scenes = ["Las velas provocaron un incendio.", "Introdujo el microscopio en Venezuela.", "Lo llevaron al Hospital Vargas que él equipó. No había ningún médico.", "León XIV lo canonizó en la Plaza de San Pedro."];
        assert_eq!(closest("Llegó moribundo al hospital que equipó y no había médicos.", &scenes), 3);
        assert_eq!(closest("León XIV canonizó al científico que trajo el microscopio.", &scenes), 4);
        assert_eq!(closest("Nadie lo esperaba.", &scenes), 0);
    }

    #[test]
    fn a_video_offers_its_start_and_the_other_two() {
        let dir = std::env::temp_dir().join("estudio_comienzos");
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(dir.join("estudio")).unwrap();
        let script = json!({"scenes": [{"narration_text": "Uno."}, {"narration_text": "Curó enfermos, cuidó vecinos y crió caballos."}],
            "openings": ["Uno.", "Enfermos.", "Una tumba ardió.", "Vecinos.", "Caballos."], "hooks": ["A", "B", "X", "C", "D"]});
        write_json(&dir.join("aligned_scenes.json"), &script).unwrap();
        let lines = |hook: &str| starts(&Files::read(dir.clone()), &json!(hook)).iter().map(|s| format!("{} {}", s["line"].as_str().unwrap(), s["hook"].as_str().unwrap())).collect::<Vec<_>>();
        assert_eq!(lines("Mío"), ["Uno. Mío", "Enfermos. B", "Vecinos. C"], "el titular que eligió el usuario manda en el actual, y nadie promete lo que no se cuenta");
        write_json(&dir.join("estudio/comienzos.json"), &json!([{"line": "Caballos.", "hook": "Z"}])).unwrap();
        assert_eq!(lines("Mío"), ["Uno. Mío", "Caballos. Z"]);
    }

    #[test]
    fn titles_lose_tags_and_emoji() {
        assert_eq!(clean_title("#Shorts El inventor 🚀 que construyó su motor | #Historia"), "El inventor que construyó su motor");
    }

    #[test]
    fn only_known_sites_open_in_the_browser() {
        assert!(is_known_site("https://www.youtube.com/shorts/abc") && is_known_site("https://youtu.be/abc") && is_known_site("https://console.cloud.google.com/auth/overview/personal"));
        assert!(!is_known_site("https://youtube.com.malo.net/") && !is_known_site("file:///C:/x") && !is_known_site("http://youtube.com") && !is_known_site("https://google.com"));
    }

    #[test]
    fn publication_state_sums_up_every_network() {
        let of = |states: &[&str]| published(&json!({"platforms": states.iter().enumerate().map(|(i, s)| (i.to_string(), json!({"status": s}))).collect::<serde_json::Map<_, _>>()}));
        assert_eq!((of(&["success", "success"]), of(&["success", "error"]), of(&["error"]), of(&[])), (Some("published"), Some("partial"), Some("publish_failed"), None));
        assert_eq!((of(&["success", "scheduled"]), of(&["scheduled", "error"])), (Some("scheduled"), Some("partial")));
    }

    #[test]
    fn what_is_still_on_its_way_is_checked_soon() {
        let of = |p: Value| on_the_way(&json!({"platforms": {"tiktok": p}}), "2026-12-30T12:00:00");
        assert!(of(json!({"status": "success", "post_id": "a"})) && of(json!({"status": "scheduled", "due_at": "2026-12-30T11:59:00.000Z"})));
        assert!(!of(json!({"status": "success", "post_id": "a", "confirmed": true})) && !of(json!({"status": "scheduled", "due_at": "2026-12-30T18:00:00+00:00"})));
        assert!(!of(json!({"status": "error", "post_id": "a"})) && !of(json!({"status": "success"})));
    }

    #[test]
    fn a_sentence_is_one_line_that_fits_in_a_scene() {
        assert_eq!(
            sentence(
                "  Uno
 dos "
            )
            .unwrap(),
            "Uno dos"
        );
        assert!(sentence(&"a".repeat(321)).is_err());
    }
}
