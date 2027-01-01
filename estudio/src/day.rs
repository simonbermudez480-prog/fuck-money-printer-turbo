//! Los videos del día. Python elige temas, tipos y horas (src/daily.py) y los deja en un archivo; aquí se juntan con lo que pasa en
//! la cola y en la biblioteca, y se anota lo que decide el usuario.
use std::path::PathBuf;
use std::sync::{Mutex, MutexGuard};

use serde_json::{Value, json};

use crate::library;
use crate::tasks;
use crate::util::{Res, read_json, work_dir, write_json};

const MINUTES: f64 = 1.15;

fn file() -> PathBuf {
    work_dir().join("cache/plan_del_dia.json")
}

/// Los cambios van de uno en uno: Python y la aplicación escriben en el mismo archivo.
fn turn() -> MutexGuard<'static, ()> {
    static TURN: Mutex<()> = Mutex::new(());
    TURN.lock().unwrap_or_else(|e| e.into_inner())
}

/// Lo que se le ha pedido a Python y aún no ha contestado: elegir los temas tarda uno o dos minutos.
static ASKING: Mutex<&str> = Mutex::new("");

fn asking(order: Option<&'static str>) -> &'static str {
    let mut now = ASKING.lock().unwrap_or_else(|e| e.into_inner());
    let before = *now;
    *now = order.unwrap_or(before);
    before
}

/// Cómo va un video del plan, según su tarea y su ficha en la biblioteca.
fn state(task: Option<&'static str>, status: Option<&str>) -> &'static str {
    match (task, status) {
        (Some(doing), _) => doing,
        (None, None | Some("discarded")) => "idle",
        (None, Some("published" | "scheduled" | "partial")) => "sent",
        (None, Some("passed" | "needs_review" | "publish_failed")) => "ready",
        (None, Some("stale")) => "stale",
        _ => "failed",
    }
}

pub fn day() -> Value {
    let (plan, all, working) = (read_json(&file()), library::library(), tasks::planned());
    let jobs: Vec<&Value> = all["jobs"].as_array().into_iter().flatten().collect();
    let mut used: Vec<&Value> = Vec::new();
    let items: Vec<Value> = plan["items"]
        .as_array()
        .into_iter()
        .flatten()
        .map(|item| {
            let id = item["id"].as_str().unwrap_or("");
            // La biblioteca va de lo más nuevo a lo más viejo: si se repitió, vale el último.
            let card = jobs.iter().copied().find(|j| item["job"].as_str().map_or(j["plan"] == id, |job| j["id"] == job));
            let task = working.iter().find(|w| w.plan.as_deref() == Some(id) || w.job.is_some() && w.job.as_deref() == card.and_then(|c| c["id"].as_str())).map(|w| w.state);
            let state = state(task, card.and_then(|c| c["status"].as_str()));
            let mut view = item.clone();
            if let Some(card) = card {
                used.push(&card["id"]);
                let film = card["id"].as_str().and_then(|id| library::screening(id).ok()).unwrap_or(Value::Null);
                view["approved"] = (state == "ready" && item["ok"].is_string() && item["ok"] == film["sha"]).into();
                view["card"] = card.clone();
                view["film"] = film;
            }
            view["state"] = state.into();
            view
        })
        .collect();
    // Solo se ofrecen los que pasaron el control; lo que está por revisar se añade después de verlo.
    let spare: Vec<&Value> = jobs.iter().copied().filter(|j| j["status"] == "passed" && !used.contains(&&j["id"])).take(8).collect();
    json!({"items": items, "asking": asking(None), "day": plan["day"], "slots": plan["slots"], "spare": spare, "youtube": library::youtube()["connected"], "facebook": library::in_buffer("facebook")})
}

fn ids() -> Vec<String> {
    read_json(&file())["items"].as_array().into_iter().flatten().filter_map(|i| i["id"].as_str().map(str::to_owned)).collect()
}

/// Pide algo a Python y encarga los videos que haya añadido al plan.
fn ask(order: &[&str]) -> Res<()> {
    let before = {
        let _turn = turn();
        let before = ids();
        library::order(&[&["--day"], order].concat())?;
        before
    };
    let plan = read_json(&file());
    for item in plan["items"].as_array().into_iter().flatten() {
        let (id, topic) = (item["id"].as_str().unwrap_or(""), item["topic"].as_str().unwrap_or(""));
        if item["job"].is_null() && !before.iter().any(|b| b == id) {
            tasks::create(topic, item["kind"].as_str().unwrap_or(""), true, minutes(item), false, Some(id))?;
        }
    }
    Ok(())
}

/// Los personajes que la gente conoció se cuentan en videos más largos (src/topic_ideas.py).
fn minutes(item: &Value) -> f64 {
    item["minutes"].as_f64().unwrap_or(MINUTES)
}

/// Elegir temas no se puede pedir dos veces a la vez: saldrían el doble de videos.
fn choose(order: &[&str]) -> Res<()> {
    if !asking(Some("plan")).is_empty() {
        return Err("Ya se están eligiendo los temas. Espera un momento.".into());
    }
    let done = ask(order);
    asking(Some(""));
    done
}

pub fn plan(count: u64) -> Res<()> {
    choose(&["plan", &count.clamp(1, 3).to_string()])
}

/// Otro tema para ese hueco. Si el anterior esperaba en la cola, se quita.
pub fn swap(id: &str) -> Res<()> {
    if tasks::planned().iter().any(|w| w.plan.as_deref() == Some(id) && w.state == "making") {
        return Err("Ese video ya se está creando. Detenlo antes de cambiarle el tema.".into());
    }
    choose(&["swap", id])?;
    tasks::forget_plan(id);
    Ok(())
}

pub fn add(job: &str) -> Res<()> {
    let detail = library::detail(job)?;
    if detail["current"] != true {
        return Err("Ese video tiene cambios sin montar. Crea su MP4 antes de añadirlo.".into());
    }
    ask(&["add", &library::folder(job)?.to_string_lossy()])
}

/// Horas que ya pasaron y resultados nuevos.
pub fn refresh() -> Res<()> {
    ask(&["retime"])
}

/// Vuelve a intentar uno que falló o que se quitó de la cola. Con el guion ya escrito, sigue desde ahí.
pub fn make(id: &str) -> Res<bool> {
    let day = day();
    let item = day["items"].as_array().into_iter().flatten().find(|i| i["id"] == id).ok_or("Ese video ya no está en el plan.")?;
    let topic = item["topic"].as_str().unwrap_or("");
    match (item["state"].as_str(), item["card"]["status"].as_str(), item["card"]["id"].as_str()) {
        (Some("failed"), Some("script"), Some(job)) => tasks::record(topic, job),
        (Some("failed" | "idle"), _, _) => tasks::create(topic, item["kind"].as_str().unwrap_or(""), true, minutes(item), false, Some(id)),
        _ => Err("Ese video ya está hecho o en marcha.".into()),
    }
}

fn change(id: &str, apply: impl FnOnce(&mut Value)) -> Res<()> {
    let _turn = turn();
    let mut plan = read_json(&file());
    let items = plan["items"].as_array_mut().ok_or("Todavía no hay plan.")?;
    apply(items.iter_mut().find(|i| i["id"] == id).ok_or("Ese video ya no está en el plan.")?);
    items.sort_by(|a, b| a["at"].as_str().cmp(&b["at"].as_str()));
    write_json(&file(), &plan)
}

/// El visto bueno queda atado al archivo que se ha visto: si el video cambia, hay que volver a darlo.
pub fn approve(id: &str, ok: bool) -> Res<()> {
    let day = day();
    let item = day["items"].as_array().into_iter().flatten().find(|i| i["id"] == id).ok_or("Ese video ya no está en el plan.")?;
    if ok && (item["state"] != "ready" || !item["film"]["sha"].is_string()) {
        return Err("Ese video todavía no está listo.".into());
    }
    let seen = if ok { item["film"]["sha"].clone() } else { Value::Null };
    change(id, |i| i["ok"] = seen)
}

pub fn hour(id: &str, at: &str) -> Res<()> {
    let shape =
        at.len() == 16 && at.bytes().enumerate().all(|(n, b)| if let Some(mark) = [(4, b'-'), (7, b'-'), (10, b'T'), (13, b':')].iter().find(|m| m.0 == n) { b == mark.1 } else { b.is_ascii_digit() });
    if !shape {
        return Err("Esa hora no es válida.".into());
    }
    change(id, |i| i["at"] = at.into())
}

pub fn drop(id: &str) -> Res<()> {
    tasks::forget_plan(id);
    let _turn = turn();
    let mut plan = read_json(&file());
    if let Some(items) = plan["items"].as_array_mut() {
        items.retain(|i| i["id"] != id);
    }
    write_json(&file(), &plan)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn each_video_says_where_it_is() {
        for (task, status, expected) in [
            (Some("making"), Some("draft"), "making"),
            (Some("waiting"), None, "waiting"),
            (None, None, "idle"),
            (None, Some("draft"), "failed"),
            (None, Some("script"), "failed"),
            (None, Some("needs_review"), "ready"),
            (None, Some("publish_failed"), "ready"),
            (None, Some("stale"), "stale"),
            (None, Some("scheduled"), "sent"),
        ] {
            assert_eq!(state(task, status), expected, "{task:?} {status:?}");
        }
    }

    #[test]
    fn topics_are_chosen_once_at_a_time() {
        asking(Some("plan"));
        assert!(plan(2).unwrap_err().to_string().contains("Ya se están eligiendo"));
        assert_eq!(asking(Some("")), "plan");
    }

    #[test]
    fn an_hour_is_a_date_and_nothing_else() {
        for bad in ["", "18:30", "2026-12-30", "2026-12-30 18:30", "2026-12-30T18:30; del", "2026/12/30T18:30"] {
            assert!(hour("no", bad).unwrap_err().to_string().contains("no es válida"), "{bad}");
        }
    }
}
