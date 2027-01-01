//! Comentarios de los videos. Python los lee, prepara las respuestas y las envía (src/comments.py); aquí se enseñan, se anota lo que
//! decide el usuario y, si ha encendido el interruptor, se pide una ronda cada hora. No ocupan ningún puesto de trabajo.
use std::collections::HashMap;
use std::path::PathBuf;
use std::sync::Mutex;
use std::time::{Duration, Instant, SystemTime};

use serde_json::{Value, json};

use crate::library;
use crate::util::{Res, read_json, utc_ago, work_dir, write_json};

const LONGEST: usize = 500;
const ROUND: Duration = Duration::from_secs(3600);
/// Cuántas de las ya contestadas se enseñan.
const SHOWN: usize = 200;

fn file() -> PathBuf {
    work_dir().join("cache/comentarios.json")
}

/// El interruptor de contestar sola. Python lo mira antes de cada respuesta.
fn switch() -> PathBuf {
    work_dir().join("cache/respuestas_solas.json")
}

fn is_alone() -> bool {
    read_json(&switch())["on"] == true
}

/// Qué se está haciendo («leyendo», «respondiendo», «contestando» sola o nada) y por qué falló lo último.
static NOW: Mutex<(&str, String)> = Mutex::new(("", String::new()));

fn now() -> (&'static str, String) {
    NOW.lock().unwrap_or_else(|e| e.into_inner()).clone()
}

fn begin(what: &'static str, order: &'static str) -> Res<()> {
    let mut now = NOW.lock().unwrap_or_else(|e| e.into_inner());
    if !now.0.is_empty() {
        return Err(if now.0 == "leyendo" { "Se están leyendo los comentarios. Espera un momento." } else { "Se están enviando respuestas. Espera a que terminen." }.into());
    }
    *now = (what, String::new());
    std::thread::spawn(move || {
        let done = library::order(&[order]);
        *NOW.lock().unwrap_or_else(|e| e.into_inner()) = ("", done.err().map_or_else(String::new, |e| e.to_string()));
    });
    Ok(())
}

pub fn list() -> Value {
    let (saved, all) = (read_json(&file()), library::library());
    let cards: HashMap<&str, &Value> = all["jobs"].as_array().into_iter().flatten().filter_map(|j| Some((j["id"].as_str()?, j))).collect();
    let items: Vec<&Value> = saved["items"].as_array().into_iter().flatten().collect();
    let count = |test: &dyn Fn(&Value) -> bool| items.iter().filter(|i| test(i)).count();
    let shown: Vec<Value> = items
        .iter()
        .filter(|i| !matches!(i["kind"].as_str(), None | Some("" | "nada")) && !matches!(i["state"].as_str(), Some("sent" | "skipped")))
        .map(|i| {
            let mut item = (*i).clone();
            if let Some(card) = i["job"].as_str().and_then(|j| cards.get(j)) {
                item["title"] = card["title"].clone();
                item["poster"] = card["poster"].clone();
            }
            item
        })
        .collect();
    let (busy, error) = now();
    json!({
        "at": saved["at"], "items": shown, "busy": busy, "error": error, "alone": is_alone(), "done": answered(&items),
        "sent": count(&|i| i["state"] == "sent"), "quiet": count(&|i| i["kind"] == "nada"), "unread": count(&|i| i["kind"] == "" && i["state"] == ""),
    })
}

/// Lo que ya se contestó desde la aplicación, lo último primero: se habló en nombre del usuario y debe poder leerlo.
fn answered(items: &[&Value]) -> Vec<Value> {
    let mut done: Vec<&Value> = items.iter().copied().filter(|i| i["state"] == "sent" && i["sent_at"].is_string()).collect();
    done.sort_by(|a, b| b["sent_at"].as_str().cmp(&a["sent_at"].as_str()));
    done.into_iter().take(SHOWN).cloned().collect()
}

/// Los cambios van de uno en uno.
fn change(edit: impl FnOnce(&mut Vec<Value>) -> Res<()>) -> Res<()> {
    static TURN: Mutex<()> = Mutex::new(());
    let _turn = TURN.lock().unwrap_or_else(|e| e.into_inner());
    let mut saved = read_json(&file());
    edit(saved["items"].as_array_mut().ok_or("No hay comentarios.")?)?;
    write_json(&file(), &saved)
}

fn find<'a>(items: &'a mut [Value], id: &str) -> Res<&'a mut Value> {
    items.iter_mut().find(|i| i["id"] == id).ok_or_else(|| "Ese comentario ya no está.".into())
}

/// No contestar a alguien, o volver a ponerlo en la lista.
pub fn skip(id: &str, away: bool) -> Res<()> {
    change(|items| {
        let item = find(items, id)?;
        if matches!(item["state"].as_str(), Some("sent" | "sending")) {
            return Err("Ese comentario ya está contestado.".into());
        }
        item["state"] = if away { "skipped" } else { "" }.into();
        Ok(())
    })
}

/// El usuario se queda con una respuesta que iba a salir sola.
pub fn take(id: &str) -> Res<()> {
    change(|items| take_from(items, id))
}

fn take_from(items: &mut [Value], id: &str) -> Res<()> {
    let item = find(items, id)?;
    if matches!(item["state"].as_str(), Some("sent" | "sending")) {
        return Err("Esa respuesta ya ha salido.".into());
    }
    item["auto"] = false.into();
    item["why"] = "".into();
    Ok(())
}

/// Encender empieza una ronda al momento; apagar corta la que haya antes de la siguiente respuesta.
pub fn alone(on: bool) -> Res<()> {
    write_json(&switch(), &json!({"on": on}))?;
    if on && now().0.is_empty() { begin("contestando", "--answer-comments") } else { Ok(()) }
}

/// ¿Toca ronda? Una por hora desde la última lectura. Tras un fallo también se espera: sin conexión se intentaría a cada momento.
fn is_due(read: Option<&str>, hour_ago: &str, tried: Option<Duration>) -> bool {
    read.is_none_or(|at| at.get(..19).is_none_or(|at| at <= hour_ago)) && tried.is_none_or(|age| age >= ROUND)
}

/// Se llama a menudo mientras la aplicación está abierta.
pub fn go_round() {
    static TRIED: Mutex<Option<Instant>> = Mutex::new(None);
    if !is_alone() || !now().0.is_empty() {
        return;
    }
    let mut tried = TRIED.lock().unwrap_or_else(|e| e.into_inner());
    if is_due(read_json(&file())["at"].as_str(), &utc_ago(ROUND), tried.map(|t| t.elapsed())) {
        *tried = Some(Instant::now());
        let _ = begin("contestando", "--answer-comments");
    }
}

/// Respuestas con el visto bueno del usuario, tal como las dejó escritas.
pub fn send(answers: &Value) -> Res<()> {
    let answers: Vec<(&str, String)> =
        answers.as_array().into_iter().flatten().filter_map(|a| Some((a["id"].as_str()?, a["text"].as_str()?.split_whitespace().collect::<Vec<_>>().join(" ")))).collect();
    if answers.is_empty() {
        return Err("Marca al menos una respuesta.".into());
    }
    if answers.iter().any(|(_, text)| text.is_empty() || text.chars().count() > LONGEST) {
        return Err(format!("Una respuesta está vacía o pasa de {LONGEST} letras.").into());
    }
    if !now().0.is_empty() {
        return Err("Espera a que termine lo que está en marcha.".into());
    }
    change(|items| {
        for (id, text) in &answers {
            let item = find(items, id)?;
            if item["state"] != "sent" {
                item["state"] = "approved".into();
                item["reply"] = text.as_str().into();
                item["error"] = "".into();
            }
        }
        Ok(())
    })?;
    begin("respondiendo", "--reply-comments")
}

pub fn refresh() -> Res<()> {
    begin("leyendo", "--sync-comments")
}

/// Quien ya usa esta página los encuentra al día al abrirla.
pub fn keep_fresh() {
    let age = std::fs::metadata(file()).and_then(|m| m.modified()).ok().and_then(|t| SystemTime::now().duration_since(t).ok());
    if age.is_some_and(|a| a > Duration::from_secs(12 * 3600)) {
        let _ = refresh();
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn an_answer_needs_words() {
        assert!(send(&json!([])).is_err());
        assert!(send(&json!([{"id": "a", "text": "   "}])).is_err());
        assert!(send(&json!([{"id": "a", "text": "x".repeat(LONGEST + 1)}])).is_err());
    }

    #[test]
    fn one_round_an_hour_and_no_hurry_after_a_failure() {
        let (hour_ago, minute, hour) = ("2026-12-31T20:00:00", Duration::from_secs(60), ROUND);
        assert!(is_due(None, hour_ago, None), "nunca se han leído");
        assert!(is_due(Some("2026-12-31T19:59:00+00:00"), hour_ago, None));
        assert!(!is_due(Some("2026-12-31T20:01:00+00:00"), hour_ago, None), "se acaban de leer");
        assert!(!is_due(Some("2026-12-31T19:00:00+00:00"), hour_ago, Some(minute)), "la ronda anterior falló");
        assert!(is_due(Some("2026-12-31T19:00:00+00:00"), hour_ago, Some(hour)));
    }

    #[test]
    fn what_was_said_for_the_user_is_shown_newest_first() {
        let (old, new) = (json!({"id": "a", "state": "sent", "sent_at": "2026-12-30T10:00:00+00:00"}), json!({"id": "b", "state": "sent", "sent_at": "2026-12-31T10:00:00+00:00"}));
        let (waiting, by_phone) = (json!({"id": "c", "state": ""}), json!({"id": "d", "state": "sent"}));
        assert_eq!(answered(&[&old, &waiting, &new, &by_phone]).iter().map(|i| i["id"].as_str().unwrap()).collect::<Vec<_>>(), ["b", "a"]);
    }

    #[test]
    fn the_user_can_keep_an_answer_until_it_leaves() {
        let mut items = vec![json!({"id": "a", "state": "", "auto": true}), json!({"id": "b", "state": "sending", "auto": true})];
        take_from(&mut items, "a").unwrap();
        assert_eq!(items[0]["auto"], false);
        assert!(take_from(&mut items, "b").is_err());
    }

    #[test]
    fn a_comment_is_found_by_its_id() {
        let mut items = vec![json!({"id": "a"}), json!({"id": "b", "state": ""})];
        find(&mut items, "b").unwrap()["state"] = "skipped".into();
        assert_eq!(items[1]["state"], "skipped");
        assert!(find(&mut items, "c").is_err());
    }
}
