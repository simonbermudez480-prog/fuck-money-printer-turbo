//! Un trabajo en disco: guion alineado, imágenes con su ficha, voz y subtítulos por palabra.
use std::collections::BTreeMap;
use std::path::{Path, PathBuf};

use serde::{Deserialize, Serialize};
use serde_json::Value;

use crate::util::{Res, bare, fold, read_json, write_json};

#[derive(Clone, Debug, PartialEq)]
pub enum Kind {
    Archive,
    Stock,
    Ai,
}

/// Video de una escena: H.264 sin envolver, a un ritmo fijo de fotogramas (src/clips.py).
#[derive(Clone, Debug)]
pub struct Clip {
    pub path: PathBuf,
    pub frames: u32,
    pub fps: f32,
    pub tag: String, // qué es y de cuándo: «Caracas, 1929»
}

impl Clip {
    pub fn seconds(&self) -> f32 {
        self.frames as f32 / self.fps
    }
}

#[derive(Clone, Debug)]
pub struct Picture {
    pub id: String, // «3», la foto de la escena 3; «3b», una de las que la acompañan
    pub path: PathBuf,
    pub size: (u32, u32),
    pub kind: Kind,
    pub title: String,
    pub label: String,
    pub article: String,
    pub description: String,
    pub impact: i64,
    pub own: bool,         // del artículo del propio protagonista
    pub year: Option<i32>, // cuándo se hizo, si la ficha lo dice
    pub clip: Option<Clip>,
}

#[derive(Clone, Debug)]
pub struct Word {
    pub text: String,
    pub a: f32,
    pub b: f32,
    pub key: bool,
}

#[derive(Clone, Debug)]
pub struct Block {
    pub a: f32,
    pub b: f32,
    pub words: Vec<Word>,
}

#[derive(Clone, Debug)]
pub struct Scene {
    pub text: String,
    pub a: f32,
    pub b: f32,
    pub tag: String,
    pub place: String, // lugar completo para el mapa: «Bailadores, Mérida, Venezuela»
    pub stat: String,
    pub beat: String,
    pub part: String, // papel en los tipos con estructura propia: «pista 2», «veredicto 1», «puesto 5»
    pub sound: String, // qué se oye de fondo: una clave de assets/sonidos/catalogo.json
    pub words: Vec<Word>,
    pub picture: Option<Picture>,
}

/// Lo que el usuario cambia desde la aplicación. Va aparte: el guion y la voz están sellados y no se tocan.
#[derive(Clone, Debug, Default, Serialize, Deserialize, PartialEq)]
#[serde(default)]
pub struct Edits {
    pub hook: Option<String>,
    pub mood: Option<String>,
    pub silent: bool,         // sin música
    pub hidden: Vec<usize>,   // escenas que se cuentan sin fotos, desde 1
    pub without: Vec<String>, // fotos quitadas una a una, por su nombre: «3», «3b»
    pub opening: Option<String>, // foto con la que abre el video
    pub sounds: BTreeMap<String, String>, // sonido de fondo elegido para una escena; vacío, ninguno
    pub quiet: bool, // sin sonidos de fondo
}

impl Edits {
    pub fn path(dir: &Path) -> PathBuf {
        dir.join("estudio/ajustes.json")
    }
    pub fn load(dir: &Path) -> Edits {
        serde_json::from_value(read_json(&Self::path(dir))).unwrap_or_default()
    }
    pub fn save(&self, dir: &Path) -> Res<()> {
        write_json(&Self::path(dir), &serde_json::to_value(self)?)
    }
}

pub struct Job {
    pub music: bool,
    pub dir: PathBuf,
    pub topic: String,
    pub format: String,      // tipo de video (src/formats.py)
    pub secret: String,      // la respuesta de un acertijo
    pub places: Vec<String>, // nombre de cada puesto, del último al primero
    pub hook: String,
    pub opening: Option<String>,
    pub mood: String,
    pub era: String,
    pub tall: bool,
    pub narration: PathBuf,
    pub scenes: Vec<Scene>,
    pub more: Vec<(usize, Picture)>, // fotos que acompañan a la de cada escena (src/more_photos.py)
    pub blocks: Vec<Block>,
}

/// Archivo de una foto: «3» → «scene_003»; «3b» → «scene_003b».
pub fn photo_file(id: &str) -> String {
    let digits = id.trim_end_matches(|c: char| c.is_ascii_lowercase());
    format!("scene_{digits:0>3}{}", &id[digits.len()..])
}

fn text(v: &Value, key: &str) -> String {
    v[key].as_str().unwrap_or_default().trim().to_string()
}

fn picture(dir: &Path, id: &str, entry: &Value) -> Option<Picture> {
    // Lo que quedó sin revisar por falta de cuota se enseña y se avisa; lo rechazado, nunca.
    if !matches!(entry["audit"].as_str(), Some("approved" | "disabled" | "unaudited")) {
        return None;
    }
    let kind = match entry["source"].as_str()? {
        "pexels" | "pexels_video" => Kind::Stock,
        "cloudflare_ai" | "fal" | "imagen" | "pollinations" => Kind::Ai,
        "procedural" => return None,
        _ => Kind::Archive,
    };
    // El original, sin las bandas que se añaden para encajarlo en vertical.
    let name = photo_file(id);
    let raw = dir.join(format!("{name}_raw.jpg"));
    let path = if raw.metadata().is_ok_and(|m| m.len() > 10_000) { raw } else { dir.join(format!("{name}.png")) };
    let size = image::image_dimensions(&path).ok()?;
    let credit = &entry["credit"];
    let film = dir.join(format!("{name}.h264"));
    let clip = entry["clip"]["frames"].as_u64().filter(|n| *n > 0 && film.is_file()).map(|n| Clip {
        path: film,
        frames: n as u32,
        fps: entry["clip"]["fps"].as_f64().unwrap_or(30.0) as f32,
        tag: text(&entry["clip"], "tag"),
    });
    Some(Picture {
        id: id.into(),
        path,
        size,
        kind,
        title: text(credit, "title"),
        label: text(credit, "label"),
        article: text(credit, "article_title"),
        description: text(credit, "description"),
        impact: entry["impact"].as_i64().unwrap_or(0),
        year: credit["year"].as_str().and_then(year).or_else(|| credit["year"].as_i64().map(|y| y as i32)),
        own: credit["code"].as_str().is_some_and(|c| c.starts_with('A')),
        clip,
    })
}

impl Job {
    pub fn load(dir: &Path) -> Res<Job> {
        Job::load_as(dir, Edits::load(dir))
    }

    /// El trabajo como quedaría con esos ajustes, sin guardarlos.
    pub fn load_as(dir: &Path, edits: Edits) -> Res<Job> {
        let aligned = dir.join("aligned_scenes.json");
        let script = read_json(if aligned.is_file() { &aligned } else { return Err("El trabajo no tiene la voz alineada todavía.".into()) });
        let manifest = read_json(&dir.join("images/image_manifest.json"));
        let report = read_json(&dir.join("quality_report.json"));
        let narration = dir.join("audio/narration.mp3");
        if !narration.is_file() {
            return Err("Falta la locución del trabajo.".into());
        }
        let failing: Vec<i64> = report["failing_scenes"].as_array().into_iter().flatten().filter_map(Value::as_i64).collect();
        let blocks = read_json(&dir.join("subtitles/subtitles.blocks.json"));
        let mut blocks: Vec<Block> = blocks
            .as_array()
            .into_iter()
            .flatten()
            .map(|b| Block {
                a: b["start"].as_f64().unwrap_or(0.0) as f32,
                b: b["end"].as_f64().unwrap_or(0.0) as f32,
                words: b["words"]
                    .as_array()
                    .into_iter()
                    .flatten()
                    .map(|w| Word { text: text(w, "text"), a: w["start"].as_f64().unwrap_or(0.0) as f32, b: w["end"].as_f64().unwrap_or(0.0) as f32, key: false })
                    .collect(),
            })
            .collect();

        let mut scenes = Vec::new();
        let mut more = Vec::new();
        let mut keys: Vec<Vec<String>> = Vec::new();
        let mut clock = 0.0;
        for (i, s) in script["scenes"].as_array().into_iter().flatten().enumerate() {
            let a = s["start_time"].as_f64().map_or(clock, |v| v as f32);
            let b = s["end_time"].as_f64().map_or(a + s["duration"].as_f64().unwrap_or(6.0) as f32, |v| v as f32);
            clock = b;
            // La primera que valga es la de la escena; las demás la acompañan.
            let (n, images) = (i + 1, dir.join("images"));
            let entry = &manifest["scenes"][n.to_string()];
            let kept = |id: &str| !edits.hidden.contains(&n) && !edits.without.iter().any(|w| w == id);
            let own = (!failing.contains(&(n as i64)) && kept(&n.to_string())).then(|| picture(&images, &n.to_string(), entry)).flatten();
            let others = entry["more"].as_array().into_iter().flatten().filter_map(|m| m["id"].as_str().filter(|id| kept(id)).and_then(|id| picture(&images, id, m)));
            let mut photos = own.into_iter().chain(others);
            let first = photos.next();
            more.extend(photos.map(|p| (i, p)));
            keys.push(text(s, "highlight_word").split_whitespace().map(bare).filter(|w| w.len() > 3).collect());
            scenes.push(Scene {
                text: text(s, "narration_text"),
                a,
                b,
                tag: text(s, "location_date_tag"),
                place: text(s, "map_place"),
                stat: text(s, "stat_callout"),
                beat: text(s, "narrative_beat"),
                part: text(s, "part"),
                sound: if edits.quiet { String::new() } else { edits.sounds.get(&n.to_string()).cloned().unwrap_or_else(|| text(s, "sound")) },
                words: Vec::new(),
                picture: first,
            });
        }
        if scenes.is_empty() {
            return Err("El guion no tiene escenas.".into());
        }
        for block in &mut blocks {
            let middle = (block.a + block.b) / 2.0;
            let n = scenes.iter().position(|s| middle < s.b).unwrap_or(scenes.len() - 1);
            // Una sola palabra destacada por bloque: el dato antes que la palabra elegida por el guion.
            let year = |w: &Word| bare(&w.text).chars().filter(char::is_ascii_digit).count() >= 2;
            if let Some(k) = block.words.iter().position(year).or_else(|| block.words.iter().position(|w| keys[n].contains(&bare(&w.text)))) {
                block.words[k].key = true;
            }
            scenes[n].words.extend(block.words.iter().cloned());
        }
        let contract = &script["visual_contract"];
        let hook = edits.hook.or_else(|| [text(&script, "hook_text"), text(&report, "hook_text")].into_iter().find(|h| !h.is_empty())).unwrap_or_default();
        Ok(Job {
            topic: [text(&report, "topic"), text(&script, "topic")].into_iter().find(|t| !t.is_empty()).unwrap_or_default(),
            format: text(&script, "format"),
            secret: script["scenes"].as_array().into_iter().flatten().map(|s| text(s, "hide")).find(|h| !h.is_empty()).unwrap_or_default(),
            places: script["sources"].as_array().into_iter().flatten().filter_map(Value::as_str).map(|t| t.split(" (").next().unwrap_or(t).trim().to_string()).collect(),
            hook,
            opening: edits.opening,
            mood: edits.mood.unwrap_or_else(|| text(contract, "music_mood")),
            music: !edits.silent,
            era: text(contract, "era_setting"),
            tall: manifest["aspect_ratio"].as_str() != Some("16:9"),
            dir: dir.to_path_buf(),
            narration,
            scenes,
            more,
            blocks,
        })
    }

    /// Las fotos se numeran seguidas: primero la de cada escena y después las que las acompañan.
    pub fn sources(&self) -> usize {
        self.scenes.len() + self.more.len()
    }
    pub fn picture(&self, source: usize) -> Option<&Picture> {
        match self.scenes.get(source) {
            Some(scene) => scene.picture.as_ref(),
            None => self.more.get(source - self.scenes.len()).map(|(_, p)| p),
        }
    }
    /// Escena a la que pertenece una foto.
    pub fn owner(&self, source: usize) -> usize {
        source.checked_sub(self.scenes.len()).and_then(|k| self.more.get(k)).map_or(source, |(scene, _)| *scene)
    }
    /// Todas las fotos de una escena, la suya primero; un video de verdad va antes que una imagen creada con IA.
    pub fn gallery(&self, scene: usize) -> Vec<usize> {
        let own = self.scenes[scene].picture.is_some().then_some(scene);
        let mut all: Vec<usize> = own.into_iter().chain((0..self.more.len()).filter(|k| self.more[*k].0 == scene).map(|k| self.scenes.len() + k)).collect();
        if self.scenes[scene].picture.as_ref().is_some_and(|p| p.kind == Kind::Ai) {
            all.sort_by_key(|s| self.picture(*s).is_none_or(|p| p.clip.is_none()));
        }
        all
    }

    /// Lo que dura la voz y un respiro antes de que el video vuelva a empezar.
    pub fn duration(&self) -> f32 {
        self.scenes.last().map_or(0.0, |s| s.b + BREATH)
    }

    /// Tramos con sonido de fondo. Las escenas seguidas que ocurren en el mismo sitio comparten uno solo.
    pub fn beds(&self) -> Vec<(String, f32, f32)> {
        let mut all: Vec<(String, f32, f32)> = Vec::new();
        for scene in self.scenes.iter().filter(|s| !s.sound.is_empty()) {
            match all.last_mut() {
                Some(last) if last.0 == scene.sound && scene.a - last.2 < 0.1 => last.2 = scene.b,
                _ => all.push((scene.sound.clone(), scene.a, scene.b)),
            }
        }
        all
    }

    /// Carpeta de lo que calcula el motor. No cuenta como recurso del trabajo: se puede borrar y se rehace.
    pub fn studio(&self) -> PathBuf {
        self.dir.join("estudio")
    }
}

/// Silencio entre la última palabra y la primera de la vuelta siguiente (también en src/video_assembler.py).
const BREATH: f32 = 0.35;

const SMALL: [&str; 9] = ["de", "del", "la", "las", "el", "los", "y", "e", "en"];

/// «CARACAS · 1900» pasa a («Caracas», «1900»), con la grafía de la narración si la nombra.
pub fn place_and_date(tag: &str, narration: &str) -> (String, String) {
    let (mut place, mut date) = tag.split_once('·').map_or((tag.trim(), ""), |(p, d)| (p.trim(), d.trim()));
    if place.starts_with(|c: char| c.is_ascii_digit()) {
        (place, date) = ("", place);
    }
    if fold(place).contains("recreacion") {
        place = "";
    }
    // «LAGO DE MARACAIBO · VENEZUELA»: lo segundo también es un lugar, no una fecha.
    if !date.contains(|c: char| c.is_ascii_digit()) && !fold(date).contains("siglo") {
        date = "";
    }
    let spoken = (!place.is_empty())
        .then(|| {
            let (target, chars) = (fold(place), narration.chars().collect::<Vec<_>>());
            let size = target.chars().count();
            (0..chars.len().saturating_sub(size - 1)).map(|i| chars[i..i + size].iter().collect::<String>()).find(|s| fold(s) == target)
        })
        .flatten();
    let name = spoken.filter(|s| s.chars().any(char::is_lowercase)).unwrap_or_else(|| {
        let case = |(i, w): (usize, &str)| {
            let low = w.to_lowercase();
            if i > 0 && SMALL.contains(&low.as_str()) {
                return low;
            }
            let mut c = low.chars();
            c.next().map_or(String::new(), |f| f.to_uppercase().chain(c).collect())
        };
        place.split_whitespace().enumerate().map(case).collect::<Vec<_>>().join(" ")
    });
    (name, date.to_lowercase())
}

impl Picture {
    /// ¿Se puede rotular con ese lugar? Una foto de archivo solo si su propia ficha lo nombra; una ilustración, siempre.
    pub fn is_of(&self, place: &str) -> bool {
        let about = fold(&format!("{} {} {} {}", self.title, self.description, self.label, self.article));
        self.kind != Kind::Archive || about.contains(&fold(place))
    }
    /// ¿Es de esa época? Si la ficha no dice el año, no se afirma ninguno.
    pub fn is_from(&self, when: i32) -> bool {
        self.kind != Kind::Archive || self.year.is_some_and(|y| (y - when).abs() <= 3)
    }
}

pub fn year(date: &str) -> Option<i32> {
    let digits: String = date.chars().filter(char::is_ascii_digit).collect();
    (digits.len() == 4).then(|| digits.parse().ok()).flatten()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_scene_shows_every_photo_it_has_left() {
        let dir = std::env::temp_dir().join("estudio_varias_fotos");
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(dir.join("images")).unwrap();
        std::fs::create_dir_all(dir.join("audio")).unwrap();
        std::fs::write(dir.join("audio/narration.mp3"), b"x").unwrap();
        for name in ["scene_001.png", "scene_001b.png", "scene_002.png", "scene_002b.png"] {
            image::RgbImage::from_pixel(60, 90, image::Rgb([90, 80, 70])).save(dir.join("images").join(name)).unwrap();
        }
        let scene = |a: f32| serde_json::json!({"narration_text": "Una frase.", "start_time": a, "end_time": a + 5.0});
        write_json(&dir.join("aligned_scenes.json"), &serde_json::json!({"scenes": [scene(0.0), scene(5.0)]})).unwrap();
        let photo = |id: &str| serde_json::json!({"id": id, "source": "archive_catalog", "audit": "approved"});
        write_json(
            &dir.join("images/image_manifest.json"),
            &serde_json::json!({"aspect_ratio": "9:16", "scenes": {
            "1": {"source": "archive_catalog", "audit": "approved", "more": [photo("1b"), photo("1c")]}, "2": {"source": "pexels", "audit": "rejected", "more": [photo("2b")]}}}),
        )
        .unwrap();
        let ids = |job: &Job, scene: usize| job.gallery(scene).into_iter().map(|s| job.picture(s).unwrap().id.clone()).collect::<Vec<_>>();
        let job = Job::load(&dir).unwrap();
        assert_eq!((ids(&job, 0), ids(&job, 1)), (vec!["1".into(), "1b".into()], vec!["2b".to_string()]), "la 1c no tiene archivo y la 2 está rechazada");
        assert_eq!((job.sources(), job.owner(2)), (3, 0));
        Edits { without: vec!["1".into()], hidden: vec![2], ..Edits::default() }.save(&dir).unwrap();
        let job = Job::load(&dir).unwrap();
        assert_eq!((ids(&job, 0), ids(&job, 1)), (vec!["1b".to_string()], vec![]), "quitar una deja la otra; sin fotos es sin ninguna");
        assert_eq!((photo_file("3"), photo_file("12b")), ("scene_003".into(), "scene_012b".into()));
    }

    #[test]
    fn scenes_in_the_same_place_share_their_sound() {
        let dir = std::env::temp_dir().join("estudio_sonidos");
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(dir.join("audio")).unwrap();
        std::fs::write(dir.join("audio/narration.mp3"), b"x").unwrap();
        let scene = |a: f32, sound: Option<&str>| serde_json::json!({"narration_text": "Una frase.", "start_time": a, "end_time": a + 5.0, "sound": sound});
        write_json(&dir.join("aligned_scenes.json"), &serde_json::json!({"scenes": [scene(0.0, None), scene(5.0, Some("tren")), scene(10.0, Some("tren")), scene(15.0, Some("campanas"))]})).unwrap();
        let beds = |edits: Edits| {
            edits.save(&dir).unwrap();
            Job::load(&dir).unwrap().beds()
        };
        assert_eq!(beds(Edits::default()), [("tren".to_string(), 5.0, 15.0), ("campanas".to_string(), 15.0, 20.0)]);
        let chosen = BTreeMap::from([("1".to_string(), "lluvia".to_string()), ("3".to_string(), String::new())]);
        assert_eq!(beds(Edits { sounds: chosen.clone(), ..Edits::default() }), [("lluvia".to_string(), 0.0, 5.0), ("tren".to_string(), 5.0, 10.0), ("campanas".to_string(), 15.0, 20.0)]);
        assert!(beds(Edits { sounds: chosen, quiet: true, ..Edits::default() }).is_empty());
    }

    #[test]
    fn tags_use_the_spelling_of_the_narration() {
        assert_eq!(place_and_date("MÉRIDA · 1901", "nació en el estado Mérida."), ("Mérida".into(), "1901".into()));
        assert_eq!(place_and_date("SAN CRISTÓBAL DE LAS CASAS · 1523", ""), ("San Cristóbal de las Casas".into(), "1523".into()));
        assert_eq!(place_and_date("1932", ""), (String::new(), "1932".into()));
        assert_eq!(place_and_date("LAGO DE MARACAIBO · VENEZUELA", ""), ("Lago de Maracaibo".into(), String::new()));
        assert_eq!(place_and_date("CARACAS · SIGLO XIX", ""), ("Caracas".into(), "siglo xix".into()));
        assert_eq!(year("~1930s"), Some(1930));
        assert_eq!(year("23 de abril"), None);
    }
}
