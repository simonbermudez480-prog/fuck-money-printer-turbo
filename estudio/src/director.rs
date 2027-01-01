//! Dirección: convierte un trabajo en planos cortos con cámara, rótulos, transiciones y sonido.
//! No dibuja nada; entrega la partitura que interpretan engine.js y sound.rs.
use std::collections::HashMap;

use serde::Serialize;
use serde_json::{Value, json};

use crate::geo::{self, Spot};
use crate::job::{Clip, Job, Kind, Picture, Scene, Word, place_and_date, year};
use crate::util::{Dice, bare, fold};
use crate::vision::{GRID, Look};

pub struct Mood {
    pub bpm: f32,
    accent: &'static str,
    look: [f32; 5], // contraste, saturación, halo, viñeta, grano
    warm: [f32; 3],
    shadow: [f32; 3],
    highlight: [f32; 3],
}

pub fn mood(name: &str) -> Mood {
    let base = |bpm, accent, look, warm, shadow, highlight| Mood { bpm, accent, look, warm, shadow, highlight };
    match name {
        "mystery_intrigue" => base(82.0, "#f4c26b", [0.32, 0.94, 0.44, 0.60, 0.040], [0.86, 0.62, 0.40], [-0.012, 0.002, 0.024], [0.020, 0.010, -0.012]),
        "tragic_drama" => base(74.0, "#ffb27a", [0.28, 0.88, 0.42, 0.58, 0.042], [1.0, 0.60, 0.36], [-0.006, -0.002, 0.016], [0.024, 0.008, -0.014]),
        // Los de los tipos con estructura propia: más pulso y un color que no usa ninguna historia.
        "riddle" => base(104.0, "#cbb8ff", [0.34, 0.90, 0.48, 0.62, 0.038], [0.78, 0.66, 1.0], [-0.004, -0.004, 0.034], [0.012, 0.006, 0.010]),
        "verdict" => base(110.0, "#7fe6cf", [0.28, 1.04, 0.42, 0.48, 0.028], [0.86, 0.92, 0.86], [-0.014, 0.006, 0.018], [0.010, 0.014, 0.002]),
        "countdown" => base(120.0, "#ff9f6e", [0.32, 1.10, 0.44, 0.50, 0.030], [1.0, 0.62, 0.42], [-0.006, -0.002, 0.018], [0.030, 0.010, -0.016]),
        "science_wonder" => base(98.0, "#ffd166", [0.26, 1.06, 0.46, 0.50, 0.030], [0.98, 0.74, 0.44], [-0.014, 0.004, 0.026], [0.024, 0.014, -0.010]),
        _ => base(90.0, "#ffc857", [0.29, 1.02, 0.44, 0.54, 0.036], [1.0, 0.66, 0.34], [-0.010, 0.002, 0.020], [0.028, 0.012, -0.018]),
    }
}

#[derive(Serialize, Clone, Debug)]
pub struct Cam {
    pub x: [f32; 2],
    pub y: [f32; 2],
    pub zoom: [f32; 2],
    pub dolly: [f32; 2],
    pub roll: [f32; 2],
    pub from: [f32; 2],
    pub to: [f32; 2],
    pub hand: f32,
    pub grow: f32,    // tamaño de la copia respecto al normal
    pub entire: bool, // la copia se enseña sin recortar los lados
    #[serde(skip_serializing_if = "Option::is_none")]
    pub snap: Option<f32>,
}

#[derive(Serialize, Clone, Debug, Default)]
pub struct Fx {
    pub dust: f32,
    pub fog: f32,
    pub leak: f32,
    pub aged: f32,
    pub dof: f32,
}

#[derive(Serialize, Clone, Debug)]
pub struct Enter {
    #[serde(rename = "type")]
    pub kind: &'static str,
    pub d: f32,
    pub dir: [f32; 2],
    pub hit: f32,
    pub flash: f32,
}

#[derive(Serialize, Clone, Debug)]
pub struct Shot {
    pub kind: &'static str,
    pub scene: usize,
    pub a: f32,
    pub b: f32,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub photo: Option<String>,
    pub cam: Cam,
    pub fx: Fx,
    pub enter: Enter,
    pub pivot: f32,
    pub light: f32,
    pub soft: f32,
    pub tilt: f32,
    pub rack: bool,
    pub skip: f32, // segundo del video por el que empieza el plano, si lo que enseña es un video
    pub back: bool, // se recorre del final al principio: acaba como empezó el primer plano
    #[serde(skip_serializing_if = "Option::is_none")]
    pub behind: Option<Value>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub map: Option<Value>,
}

#[derive(Serialize, Clone, Debug)]
pub struct Cue {
    pub t: f32,
    pub kind: &'static str,
    pub gain: f32,
}

pub struct Score {
    pub json: Value,
    pub shots: Vec<Shot>,
    pub cues: Vec<Cue>,
    pub acts: Vec<(f32, f32)>, // instante e intensidad de la música
    pub bpm: f32,
}

pub struct Flight {
    pub spot: Spot,
    pub sheets: Vec<String>,
    pub from: u32,
    pub outline: Vec<Vec<[f64; 2]>>,
}

const CONNECTORS: [&str; 14] = ["y", "e", "que", "pero", "cuando", "donde", "para", "por", "con", "aunque", "hasta", "desde", "mientras", "sin"];
const FILLERS: [&str; 11] = [
    "el dia que todo cambio",
    "el secreto mejor guardado",
    "lo que nadie te conto",
    "la historia que nadie te conto",
    "la verdad oculta",
    "historia real",
    "giro inesperado",
    "lo impensable",
    "la historia oculta",
    "lo que nadie te cuenta",
    "la verdad que nadie te conto",
];

fn ends_phrase(text: &str) -> bool {
    text.trim_end_matches(['"', '\'', '»', '”']).ends_with(['.', ',', ';', ':', '?', '!'])
}

/// Instantes de corte dentro de una escena: donde la frase respira y, si se puede, sobre el pulso de la música.
fn cuts(words: &[Word], a: f32, b: f32, count: usize, beat: f32) -> Vec<f32> {
    let mut found: Vec<f32> = Vec::new();
    for k in 1..count {
        let wish = a + (b - a) * k as f32 / count as f32;
        let floor = found.last().copied().unwrap_or(a) + 1.0;
        let best = words
            .windows(2)
            .filter(|w| w[1].a - 0.05 > floor && w[1].a < b - 0.9)
            .map(|w| {
                let t = w[1].a - 0.05;
                let breath = if ends_phrase(&w[0].text) {
                    0.62
                } else if w[1].a - w[0].b > 0.16 {
                    0.45
                } else if CONNECTORS.contains(&bare(&w[1].text).as_str()) {
                    0.28
                } else {
                    0.0
                };
                let off = (t / beat - (t / beat).round()).abs() * beat;
                (breath - (t - wish).abs() - off * 0.5, t)
            })
            .max_by(|x, y| x.0.total_cmp(&y.0));
        match best {
            Some((_, t)) => found.push(t),
            None if wish > floor && wish < b - 0.9 => found.push(wish),
            None => {}
        }
    }
    found
}

/// Pantallas de 2 a 6 palabras cortadas donde la frase respira.
fn pages(words: &[Word], most: usize) -> Vec<Vec<Word>> {
    let mut out = Vec::new();
    let mut start = 0;
    while start < words.len() {
        let left = words.len() - start;
        let end = (2..=most.min(left))
            .filter(|n| left - n != 1 || left <= 2)
            .max_by_key(|n| {
                let last = &words[start + n - 1].text;
                let rank = if last.trim_end_matches(['"', '”']).ends_with(['.', '?', '!', ':']) {
                    4
                } else if ends_phrase(last) {
                    3
                } else if bare(last).len() < 4 && *n < left {
                    0
                } else if words.get(start + n).is_some_and(|w| CONNECTORS.contains(&bare(&w.text).as_str())) {
                    2
                } else {
                    1
                };
                (rank, *n)
            })
            .unwrap_or(left);
        out.push(words[start..start + end].to_vec());
        start += end;
    }
    out
}

fn written(words: &[Word]) -> Value {
    let last = words.len().saturating_sub(1);
    words
        .iter()
        .enumerate()
        .map(|(i, w)| {
            // Una coma al final de un bloque no aporta nada en pantalla.
            let t = if i == last { w.text.trim_end_matches([',', ';']) } else { &w.text };
            json!({"t": t, "a": w.a, "b": w.b, "key": w.key})
        })
        .collect()
}

/// Titular con una sola palabra en cursiva: la última con peso.
fn headline(text: &str) -> Value {
    let list: Vec<&str> = text.split_whitespace().collect();
    let key = list.iter().rposition(|w| bare(w).chars().count() >= 5);
    list.iter().enumerate().map(|(i, w)| json!({"t": w, "key": Some(i) == key})).collect()
}

/// «6.000 ejemplares» pasa a cifra y unidad. Un año no se cuenta: se escribe.
fn figure(text: &str) -> Option<(f64, String, String, String, bool)> {
    let start = text.find(|c: char| c.is_ascii_digit())?;
    let raw: String = text[start..].chars().take_while(|c| c.is_ascii_digit() || matches!(c, '.' | ',')).collect();
    let raw = raw.trim_end_matches(['.', ',']);
    let (before, after) = (text[..start].trim(), &text[start + raw.len()..]);
    let value: f64 = raw.replace('.', "").replace(',', ".").parse().ok()?;
    if before.split_whitespace().count() > 1 || value > 1e12 {
        return None;
    }
    let glued: String = after.chars().take_while(|c| !c.is_whitespace()).collect();
    let unit = after[glued.len()..].trim().to_string();
    let ordinal = glued.contains(['º', 'ª', '°']);
    let is_year = raw.len() == 4 && !raw.contains('.') && (1000.0..2100.0).contains(&value);
    (!is_year).then(|| (value, before.to_string(), glued, unit, !ordinal && value >= 20.0))
}

struct Stage<'a> {
    job: &'a Job,
    looks: &'a HashMap<usize, Look>,
    dice: Dice,
    beat: f32,
    shots: Vec<Shot>,
    texts: Vec<Value>,
    cues: Vec<Cue>,
    mute: Vec<(f32, f32)>, // tramos en los que el texto grande sustituye al subtítulo
    busy: f32,             // hasta cuándo está ocupada la zona de rótulos
    last_move: usize,
    last_enter: &'static str,
    behinds: usize,
    known: Vec<String>,
    cover: Option<(usize, f32)>, // foto que se intuye detrás del texto y cuánto se borra (ver `veil`)
    played: HashMap<usize, f32>, // cuánto se ha visto ya de cada video: al volver a él, sigue donde iba
}

/// Parte de la foto que cabe en pantalla sin ampliar, a lo ancho y a lo alto.
fn shown(pic: &Picture, tall: bool) -> [f32; 2] {
    let (ra, ia) = (if tall { 9.0 / 16.0 } else { 16.0 / 9.0 }, pic.size.0 as f32 / pic.size.1 as f32);
    if ra > ia { [1.0, ia / ra] } else { [ra / ia, 1.0] }
}

/// Ampliación que admite la foto antes de verse blanda.
fn reach(pic: &Picture, tall: bool) -> f32 {
    let (w, h) = (pic.size.0 as f32, pic.size.1 as f32);
    let (ow, oh) = if tall { (1080.0, 1920.0) } else { (1920.0, 1080.0) };
    let shown = w.min(h * ow / oh);
    let slack = if pic.kind == Kind::Archive { 2.4 } else { 1.8 };
    shown / ow * slack
}

fn is_paper(pic: &Picture) -> bool {
    const PAPER: [&str; 24] = [
        "portada",
        "cover",
        "documento",
        "manuscri",
        "newspaper",
        "periodico",
        "decreto",
        "afiche",
        "cartel",
        "poster",
        "folleto",
        "carta ",
        "letter",
        "pagina",
        "gaceta",
        "mapa",
        "carte ",
        "atlas",
        "firma",
        "signature",
        "partitura",
        "score",
        "patent",
        "libro",
    ];
    let title = fold(&pic.title);
    PAPER.iter().any(|p| title.contains(p))
}

impl<'a> Stage<'a> {
    fn still(&self) -> Cam {
        Cam { x: [0.0; 2], y: [0.0; 2], zoom: [1.1, 1.14], dolly: [0.0; 2], roll: [0.0; 2], from: [0.5; 2], to: [0.5; 2], hand: 0.6, grow: 1.0, entire: false, snap: None }
    }

    /// Movimiento de cámara para un encuadre. Nunca repite el del plano anterior.
    fn cam(&mut self, look: &Look, pic: &Picture, part: usize, parts: usize) -> Cam {
        let limit = reach(pic, self.job.tall).max(1.10);
        let centre = [0.5, if self.job.tall { 0.48 } else { 0.5 }];
        let a = look.focus.first().copied().unwrap_or(centre);
        let portrait = !look.faces.is_empty();
        let b = look.focus.get(1).copied().unwrap_or([1.0 - a[0], (a[1] + 0.12).min(0.7)]);
        let toward = |p: [f32; 2], k: f32| [centre[0] + (p[0] - centre[0]) * k, centre[1] + (p[1] - centre[1]) * k];
        // Con una cara, el encuadre no la acerca más de lo que pide un primer plano.
        let face = look.faces.iter().map(|f| f[2]).fold(0.0, f32::max);
        let crowd = pic.kind == Kind::Archive && look.faces.len() > 1;
        let close = if crowd {
            1.18
        } else if face > 0.0 {
            (0.40 / face).clamp(1.12, 1.75)
        } else {
            1.62
        }
        .min(limit);
        let wide = 1.12f32.min(limit);
        let depth = look.relief.clamp(0.25, 1.0);
        let s = (0.034 + 0.022 * depth) * if self.dice.next() > 0.5 { 1.0 } else { -1.0 };
        let mut choice = if part == 0 {
            [0, 1, 2, 3][self.dice.pick(4)]
        } else if part + 1 == parts && parts > 2 {
            3
        } else {
            4 + part % 2
        };
        if choice == self.last_move {
            choice = match choice {
                0 => 1,
                1 => 0,
                2 => 1,
                3 => 0,
                4 => 5,
                _ => 4,
            };
        }
        self.last_move = choice;
        let base = self.still();
        let top = |z: f32| z.min(limit * 1.08);
        let mut cam = match choice {
            0 => Cam { x: [-s, s], y: [0.010, -0.010], zoom: [wide, top(wide + 0.07)], dolly: [0.02, 0.05], roll: [s * 0.14, -s * 0.14], from: toward(a, 0.35), to: toward(a, 0.55), ..base },
            1 => Cam { x: [s * 0.35, -s * 0.35], y: [0.014, -0.014], zoom: [wide.min(1.08), top(1.30)], dolly: [0.0, 0.20 * depth], from: centre, to: toward(a, 0.85), ..base },
            // Con una persona, todos los encuadres la miran a la cara: un detalle del uniforme sin cabeza parece un error.
            2 if portrait => Cam { x: [s * 0.3, -s * 0.2], y: [0.030, -0.020], zoom: [top(1.16), top(1.22)], dolly: [0.04, 0.08], from: [a[0], a[1] + 0.05], to: a, ..base },
            5 if portrait => {
                let mid = (close * 0.84).max(wide);
                Cam { x: [s * 0.9, -s * 0.9], y: [-0.010, 0.010], zoom: [mid, top(mid * 1.07)], dolly: [0.06, 0.02], from: toward(a, 0.85), to: toward(a, 0.95), ..base }
            }
            2 => Cam { x: [s * 0.3, -s * 0.2], y: [0.050, -0.040], zoom: [top(1.18), top(1.14)], dolly: [0.04, 0.02], from: [toward(a, 0.4)[0], 0.60], to: [toward(a, 0.5)[0], 0.42], ..base },
            3 => Cam { x: [-s * 0.5, s * 0.4], zoom: [top(close * 0.94), wide], dolly: [0.18 * depth, 0.0], from: toward(a, 0.95), to: centre, ..base },
            4 => Cam { x: [-s * 0.8, s * 0.8], zoom: [close, top(close * 1.09)], dolly: [0.03, 0.10], from: a, to: a, roll: [s * 0.10, -s * 0.10], ..base },
            _ => Cam {
                x: [s * 0.8, -s * 0.8],
                y: [-0.012, 0.012],
                zoom: [close * 0.97, top(close * 1.06)],
                dolly: [0.08, 0.02],
                from: b,
                to: [b[0] + (a[0] - b[0]) * 0.22, b[1] + (a[1] - b[1]) * 0.22],
                ..base
            },
        };
        if let [f, ..] = look.faces.as_slice() {
            // El encuadre se corrige lo justo para que la cara quepa entera, también en horizontal.
            let s = shown(pic, self.job.tall);
            for (k, foc) in [&mut cam.from, &mut cam.to].into_iter().enumerate() {
                for i in 0..2 {
                    let half = s[i] / cam.zoom[k] / 2.0;
                    let (low, high) = (f[i] + f[i + 2] * 1.12 - half, f[i] - f[i + 2] * 0.18 + half);
                    foc[i] = if low <= high { foc[i].clamp(low, high) } else { f[i] + f[i + 2] * 0.46 };
                }
            }
        }
        cam
    }

    fn fx(&mut self, look: &Look, pic: &Picture) -> Fx {
        let outside = look.open > 0.26;
        match pic.kind {
            Kind::Archive => Fx { dust: 0.24, fog: 0.0, leak: 0.10, aged: 0.65, dof: 0.7 },
            _ => Fx { dust: if outside { 0.20 } else { 0.50 }, fog: if outside { 0.42 } else { 0.10 }, leak: if outside { 0.08 } else { 0.15 }, aged: 0.0, dof: 2.3 },
        }
    }

    fn cut(&self) -> Enter {
        Enter { kind: "cut", d: 0.0, dir: [1.0, 0.0], hit: 0.0, flash: 0.0 }
    }

    /// Cómo se entra en la escena, según lo que cuenta.
    fn enter(&mut self, scene: &Scene, moved: bool) -> Enter {
        let text = fold(&scene.text);
        let side = if self.dice.next() > 0.5 { 1.0 } else { -1.0 };
        let make = |kind, d, dir, hit, flash| Enter { kind, d, dir, hit, flash };
        let mut e = if ["murio", "fallec", "muert", "asesin", "fusil"].iter().any(|w| text.contains(w)) {
            make("black", 0.9, [1.0, 0.0], 0.0, 0.0)
        } else if scene.beat == "twist" {
            make("cut", 0.0, [1.0, 0.0], 0.9, 0.34)
        } else if scene.beat == "rehook" {
            make("through", 0.46, [1.0, 0.0], 0.0, 0.0)
        } else if scene.beat == "payoff" {
            make("ink", 0.8, [1.0, 0.0], 0.0, 0.0)
        } else if moved {
            make("leak", 0.62, [side, 0.0], 0.0, 0.0)
        } else {
            match self.dice.pick(5) {
                0 => make("whip", 0.36, [side, 0.0], 0.0, 0.0),
                1 => make("through", 0.44, [1.0, 0.0], 0.0, 0.0),
                2 => make("whip", 0.36, [0.0, side], 0.0, 0.0),
                _ => self.cut(),
            }
        };
        if e.kind != "cut" && e.kind == self.last_enter {
            e = make("cut", 0.0, [1.0, 0.0], 0.35, 0.0);
        }
        self.last_enter = e.kind;
        e
    }

    fn sound(&mut self, t: f32, enter: &Enter) {
        let (kind, gain) = match enter.kind {
            "whip" => ("whoosh", 0.9),
            "through" => ("whoosh_deep", 1.0),
            "leak" => ("shimmer", 0.8),
            "ink" => ("whoosh_soft", 0.8),
            "black" => ("drop", 0.9),
            _ if enter.hit > 0.5 => ("impact", 1.0),
            _ if enter.hit > 0.0 => ("tick", 0.7),
            _ => return,
        };
        self.cues.push(Cue { t, kind, gain });
    }

    fn photo_id(&self, source: usize) -> String {
        self.job.picture(source).map_or_else(String::new, |p| p.id.clone())
    }

    fn push(&mut self, shot: Shot) {
        if shot.b - shot.a > 0.05 {
            self.shots.push(shot);
        }
    }

    fn photo(&mut self, i: usize, source: usize, a: f32, b: f32, pace: f32, enter: Enter) {
        self.photos(i, &[source], a, b, pace, enter);
    }

    /// Planos sobre las fotos de una escena. Reparte el tramo en encuadres de dos o tres segundos; si hay varias, cada plano
    /// enseña una distinta y solo se repite cuando ya han salido todas.
    fn photos(&mut self, i: usize, sources: &[usize], a: f32, b: f32, pace: f32, enter: Enter) {
        let sources: Vec<usize> = sources.iter().copied().filter(|s| self.job.picture(*s).is_some() && self.looks.contains_key(s)).collect();
        if sources.is_empty() {
            return;
        }
        let parts = ((b - a) / pace).round().clamp(1.0, 4.0) as usize;
        let parts = parts.max(sources.len().min(((b - a) / 1.7) as usize));
        let mut at = vec![a];
        at.extend(cuts(&self.job.scenes[i].words, a, b, parts, self.beat / 2.0));
        at.push(b);
        let parts = at.len() - 1;
        let mut turn = 0;
        for cut in 0..parts {
            // Un video que ya se ha visto entero deja su turno a la siguiente.
            let need = at[cut + 1] - at[cut] + 0.6;
            let spent = |s: &Self, source: usize| s.job.picture(source).and_then(|p| p.clip.as_ref()).is_some_and(|c| s.played.get(&source).copied().unwrap_or(0.0) + need > c.seconds());
            if spent(self, sources[turn % sources.len()]) && !spent(self, sources[(turn + 1) % sources.len()]) {
                turn += 1;
            }
            // `part` cuenta las veces que ya ha salido esta foto: la primera vez se ve entera y después de cerca.
            let (source, part) = (sources[turn % sources.len()], turn / sources.len());
            turn += 1;
            let (pic, look) = (self.job.picture(source).expect("filtrada arriba").clone(), self.looks[&source].clone());
            if let Some(clip) = &pic.clip {
                let shot = self.roll(i, source, &pic, clip, &look, [at[cut], at[cut + 1]], if cut == 0 { enter.clone() } else { self.cut() });
                self.push(shot);
                continue;
            }
            let fits = reach(&pic, self.job.tall);
            // Una foto pequeña o un documento se enseña entero, como copia; si da para ello, luego se entra en el detalle.
            // Con dos o tres personas, encuadrar a una sería señalarla, y la ficha no dice quién es quién: siempre todas.
            let several = pic.kind == Kind::Archive && (2..=3).contains(&look.faces.len());
            // En horizontal, un cuadro vertical se enseña primero entero: a sangre solo se vería una franja.
            let upright = !self.job.tall && pic.size.0 < pic.size.1;
            let whole = is_paper(&pic) || fits < 1.0 || several || upright;
            let print = whole && (part % 2 == 0 || fits < 0.78 || is_paper(&pic) || several);
            let mut cam = self.cam(&look, &pic, part, parts);
            let mut fx = self.fx(&look, &pic);
            if print {
                let f = look.focus.first().copied().unwrap_or([0.5, 0.5]);
                let z = if several {
                    [1.0, 1.0]
                } else {
                    match part {
                        0 => [1.0, 1.10],
                        1 => [1.25, 1.40],
                        _ => [1.45, 1.25],
                    }
                };
                // Cada plano cambia de tamaño además de encuadre: si no, el corte no se nota.
                let grow = if !self.job.tall {
                    1.0 + 0.06 * (part % 2) as f32
                } else {
                    match (part, several) {
                        (0, _) | (_, true) if part % 2 == 0 => 1.0,
                        (_, true) => 1.10,
                        (1, _) => 1.42,
                        _ => 1.16,
                    }
                };
                cam = Cam { grow, entire: several, x: [-0.012, 0.012], y: [0.004, -0.004], zoom: z, from: [0.5 + (f[0] - 0.5) * 0.4, 0.5 + (f[1] - 0.5) * 0.4], to: f, ..self.still() };
                fx.dust = 0.34;
            } else if whole {
                // Ampliada más de la cuenta: algo de grano y polvo disimulan la falta de detalle.
                fx.aged = fx.aged.max(0.8);
            }
            let shot = Shot {
                kind: if print { "print" } else { "photo" },
                scene: i,
                a: at[cut],
                b: at[cut + 1],
                photo: Some(pic.id.clone()),
                cam,
                fx,
                enter: if cut == 0 { enter.clone() } else { self.cut() },
                pivot: look.pivot,
                light: if look.luma < 0.22 { 1.22 } else { 1.04 },
                soft: 0.0,
                tilt: if (i + cut).is_multiple_of(2) { 0.20 } else { -0.20 },
                rack: part == 0 && !print && look.relief > 0.45 && self.dice.next() < 0.4,
                skip: 0.0,
                back: false,
                behind: None,
                map: None,
            };
            self.push(shot);
        }
    }

    /// Un plano de video. La cámara apenas empuja: el movimiento ya está dentro. Si es pequeño, se proyecta sobre su propio fondo.
    #[allow(clippy::too_many_arguments)]
    fn roll(&mut self, i: usize, source: usize, pic: &Picture, clip: &Clip, look: &Look, [a, b]: [f32; 2], enter: Enter) -> Shot {
        let print = reach(pic, self.job.tall) < 0.78;
        let seen = self.played.entry(source).or_insert(0.0);
        let skip = seen.min((clip.seconds() - (b - a) - 0.6).max(0.0));
        *seen = skip + b - a;
        let foc = if print { [0.5; 2] } else { look.focus[0] };
        let old = pic.kind == Kind::Archive;
        Shot {
            kind: if print { "print" } else { "photo" },
            scene: i,
            a,
            b,
            photo: Some(pic.id.clone()),
            cam: Cam { zoom: if print { [1.0, 1.05] } else { [1.02, 1.08] }, from: foc, to: foc, hand: 0.25, grow: 1.12, ..self.still() },
            fx: Fx { dust: if old { 0.2 } else { 0.0 }, aged: if old { 0.5 } else { 0.0 }, ..Fx::default() },
            enter,
            pivot: 0.5,
            light: if look.luma < 0.22 { 1.25 } else { (1.36 - look.luma * 0.72).clamp(0.80, 1.06) },
            soft: 0.0,
            tilt: 0.0,
            rack: false,
            skip,
            back: false,
            behind: None,
            map: None,
        }
    }

    /// Encuadre y desenfoque para que se intuya a alguien sin reconocerlo. `blur` es la parte de la cara que se emborrona:
    /// cuanto más grande sale en la foto, más hay que borrarla.
    fn veil(&self, source: usize, blur: f32) -> (Cam, f32) {
        let (look, pic) = (&self.looks[&source], self.job.picture(source));
        let Some((f, pic)) = look.faces.first().zip(pic) else { return (Cam { zoom: [1.12, 1.22], ..self.still() }, blur * 3.2) };
        let s = shown(pic, self.job.tall);
        let zoom = (0.27 * s[1] / f[3]).clamp(1.0, 2.2);
        let centre = [f[0] + f[2] / 2.0, f[1] + f[3] * 0.62];
        (Cam { zoom: [zoom, zoom * 1.08], from: centre, to: centre, ..self.still() }, (blur * f[2] / (s[0] * 0.055)).clamp(0.38, 2.2))
    }

    /// Una foto borrosa a pantalla completa, detrás de un rótulo.
    fn shade(&mut self, i: usize, source: usize, blur: f32, a: f32, b: f32, enter: Enter) {
        let (cam, soft) = self.veil(source, blur);
        let parts = ((b - a) / 2.4).round().clamp(1.0, 3.0) as usize;
        let mut at = vec![a];
        at.extend(cuts(&self.job.scenes[i].words, a, b, parts, self.beat / 2.0));
        at.push(b);
        for n in 0..at.len() - 1 {
            let s = if n % 2 == 0 { 0.02 } else { -0.02 };
            let shot = Shot {
                kind: "photo",
                scene: i,
                a: at[n],
                b: at[n + 1],
                photo: Some(self.photo_id(source)),
                cam: Cam { x: [-s, s], zoom: cam.zoom.map(|z| z * (1.0 + 0.10 * n as f32)), ..cam.clone() },
                fx: Fx { dust: 0.7, leak: 0.25, ..Fx::default() },
                enter: if n == 0 { enter.clone() } else { Enter { hit: 0.2, ..self.cut() } },
                pivot: 0.5,
                light: 0.82,
                soft,
                tilt: 0.0,
                rack: false,
                skip: 0.0,
                back: false,
                behind: None,
                map: None,
            };
            self.push(shot);
        }
    }

    /// «¿Ya sabes quién soy? Tres. Dos. Uno.»: la pregunta en grande y la cuenta con su número.
    fn countdown(&mut self, i: usize, a: f32, b: f32, enter: Enter) {
        let words = self.job.scenes[i].words.clone();
        let from = words.iter().rposition(|w| w.text.contains('?')).map_or(0, |n| n + 1);
        let start = words.get(from).map_or(b, |w| w.a - 0.10);
        self.spoken(i, &words[..from.min(words.len())], a, start, enter);
        let Some((source, blur)) = self.cover.or_else(|| self.looks.keys().min().map(|k| (*k, 0.3))) else { return self.spoken(i, &words[from..], start, b, self.cut()) };
        self.shade(i, source, blur, start, b, self.cut());
        let digit = |w: &Word| ["cero", "uno", "dos", "tres", "cuatro", "cinco"].iter().position(|n| *n == bare(&w.text)).or_else(|| bare(&w.text).parse().ok());
        let marks: Vec<(f32, usize)> = words[from..].iter().filter_map(|w| Some((w.a - 0.06, digit(w)?))).collect();
        self.cues.extend(marks.iter().map(|(t, _)| Cue { t: *t, kind: "impact_soft", gain: 0.7 }));
        self.cues.push(Cue { t: start, kind: "riser", gain: 0.9 });
        self.texts.push(json!({"type": "countdown", "a": start, "b": b, "marks": marks.iter().map(|(t, n)| json!({"t": t, "n": n})).collect::<Vec<_>>()}));
        self.mute.push((start - 0.02, b));
        self.busy = b;
    }

    /// Frase grande sobre una foto desenfocada: la salida cuando no hay imagen fiable que enseñar.
    fn spoken(&mut self, i: usize, words: &[Word], a: f32, b: f32, enter: Enter) {
        self.tell(i, words, a, b, enter, if self.job.tall { 6 } else { 8 });
    }

    /// Lo mismo, con el número de palabras que caben en cada pantalla.
    fn tell(&mut self, i: usize, words: &[Word], a: f32, b: f32, enter: Enter, most: usize) {
        if words.is_empty() {
            return;
        }
        let cover = self.cover.map(|c| c.0);
        let near = cover
            .or_else(|| (1..self.job.scenes.len()).flat_map(|d| [i.checked_sub(d), Some(i + d)]).flatten().chain([i]).find(|j| self.looks.contains_key(j) && self.job.scenes[*j].picture.is_some()));
        let (cam, soft) = self.cover.map_or_else(|| (Cam { zoom: [1.24, 1.36], ..self.still() }, 0.8), |(c, blur)| self.veil(c, blur));
        let screens = pages(words, most);
        for (n, page) in screens.iter().enumerate() {
            let start = if n == 0 { a } else { page[0].a - 0.06 };
            let end = screens.get(n + 1).map_or(b, |p| p[0].a - 0.06);
            let s = if n % 2 == 0 { 0.03 } else { -0.03 };
            let shot = Shot {
                kind: "photo",
                scene: i,
                a: start,
                b: end,
                photo: near.map(|s| self.photo_id(s)),
                cam: Cam { x: [-s, s], zoom: [cam.zoom[0] + 0.05 * (n % 2) as f32, cam.zoom[1]], ..cam.clone() },
                fx: Fx { dust: 0.80, leak: 0.30, ..Fx::default() },
                enter: if n == 0 { enter.clone() } else { Enter { hit: 0.12, ..self.cut() } },
                pivot: 0.5,
                light: 0.66,
                soft,
                tilt: 0.0,
                rack: false,
                skip: 0.0,
                back: false,
                behind: None,
                map: None,
            };
            self.push(shot);
        }
        // Cada pantalla lleva una palabra con peso: si el guion no la marcó, la más larga.
        let weigh = |page: &Vec<Word>| {
            let mut page = page.clone();
            if !page.iter().any(|w| w.key)
                && let Some(w) = page.iter_mut().max_by_key(|w| bare(&w.text).chars().count()).filter(|w| bare(&w.text).chars().count() >= 5)
            {
                w.key = true;
            }
            json!({"words": written(&page)})
        };
        let shown: Vec<Value> = screens.iter().map(weigh).collect();
        self.texts.push(json!({"type": "words", "a": a, "b": b, "pages": shown}));
        self.mute.push((a - 0.02, b));
        self.busy = b;
    }

    fn flight(&mut self, i: usize, plan: &Flight, previous: Option<&Spot>, a: f32, b: f32, enter: Enter) {
        let (tall, spot) = (self.job.tall, &plan.spot);
        let (here, view) = (spot.world(), if tall { [900.0, 1300.0] } else { [1500.0, 800.0] });
        let gap = previous.map(|p| p.world()).map(|w| [w[0] - here[0], w[1] - here[1]]).filter(|g| g[0].hypot(g[1]) > 1e-4);
        // Se sale desde una altura en la que caben el lugar anterior y el nuevo.
        let start = gap.map_or(plan.from as f64 + 1.3, |g| (0..2).map(|k| (view[k] / (g[k].abs().max(1e-9) * 256.0)).log2()).fold(9.0, f64::min).max(plan.from as f64 + 1.3));
        let origin = gap.map(|g| [0, 1].map(|k| (g[k] / 2.0 * 256.0 * start.exp2()).clamp(-140.0, 140.0)));
        let land = ((b - a) * 0.72).clamp(1.4, 2.7);
        let index = self.shots.len();
        let date = place_and_date(&self.job.scenes[i].tag, "").1;
        let note = [spot.country.as_str(), &date].into_iter().filter(|s| !s.is_empty() && fold(s) != fold(&spot.name)).collect::<Vec<_>>().join(" · ");
        let shot = Shot {
            kind: "map",
            scene: i,
            a,
            b,
            photo: None,
            cam: self.still(),
            fx: Fx::default(),
            enter,
            pivot: 0.5,
            light: 1.0,
            soft: 0.0,
            tilt: 0.0,
            rack: false,
            skip: 0.0,
            back: false,
            behind: None,
            map: Some(json!({
                "id": format!("m{i}"), "levels": plan.sheets, "from": plan.from, "marine": geo::MARINE, "zoom": [start, spot.zoom], "land": land,
                "origin": origin, "previous": gap, "outline": (!plan.outline.is_empty()).then_some(&plan.outline),
            })),
        };
        self.push(shot);
        self.texts.push(json!({"type": "map", "shot": index, "a": a, "b": b, "text": spot.name, "note": note}));
        self.cues.push(Cue { t: a, kind: "whoosh_deep", gain: 0.9 });
        self.cues.push(Cue { t: a + land * 0.62, kind: "ping", gain: 0.8 });
        self.busy = b;
    }

    /// Alto y bajo de una cara en la pantalla (0 arriba, 1 abajo) al empezar el plano.
    fn face_rows(&self, shot: &Shot, pic: &Picture, face: &[f32; 4]) -> [f32; 2] {
        let (zoom, foc) = (shot.cam.zoom[0], shot.cam.from[1]);
        let rows = [face[1], face[1] + face[3]];
        if shot.kind == "print" {
            let ia = pic.size.0 as f32 / pic.size.1 as f32;
            let half = 0.262f32.min(0.270 / if shot.cam.entire { ia } else { ia.min(1.12) }) * shot.cam.grow;
            return rows.map(|y| 0.412 - half + 2.0 * half * ((y - foc) * zoom + 0.5));
        }
        let view = shown(pic, self.job.tall)[1] / zoom;
        rows.map(|y| (y - foc.clamp(view / 2.0, 1.0 - view / 2.0)) / view + 0.5)
    }

    /// ¿El titular taparía menos caras abajo que arriba? Cuenta el tiempo que se ve cada plano, y más el primero: es la portada.
    fn hook_low(&self, hook: &str, end: f32) -> bool {
        if !self.job.tall {
            return false;
        }
        let tall = (hook.chars().count() as f32 / 13.0).ceil().clamp(1.0, 3.0) * 0.074;
        let hides = |zone: [f32; 2]| -> f32 {
            let shots = self.shots.iter().enumerate().filter(|(_, s)| s.a < end && s.soft == 0.0);
            shots
                .filter_map(|(n, shot)| {
                    let source = (0..self.job.sources()).find(|s| self.job.picture(*s).is_some_and(|p| Some(&p.id) == shot.photo.as_ref()))?;
                    let (pic, faces) = (self.job.picture(source)?, &self.looks.get(&source)?.faces);
                    // El detector no reconoce cuadros, esculturas ni caras con gorra: en una foto vertical suelen estar arriba.
                    let guess = faces.is_empty() && pic.kind == Kind::Archive && pic.size.1 as f32 > pic.size.0 as f32 * 1.1 && !is_paper(pic);
                    let (faces, sure) = if guess { (&vec![[0.3, 0.15, 0.4, 0.23]], 0.8) } else { (faces, 1.0) };
                    let hidden = faces.iter().map(|f| {
                        let [a, b] = self.face_rows(shot, pic, f);
                        (b.min(zone[1]) - a.max(zone[0])).max(0.0) / (b - a).max(1e-3)
                    });
                    Some(hidden.fold(0.0, f32::max) * sure * (shot.b.min(end) - shot.a + if n == 0 { 1.5 } else { 0.0 }))
                })
                .sum()
        };
        hides([0.62 - tall, 0.62]) + 0.3 < hides([0.123, 0.123 + tall])
    }

    /// ¿Qué parte del rótulo taparía la figura? Infinito si alguna franja entera desaparece: no se podría leer.
    fn covered(&self, look: &Look, pic: &Picture, foc: [f32; 2], zoom: f32, y: f32, h: f32, depth: f32) -> f32 {
        let s = shown(pic, self.job.tall);
        let (mut hits, mut all) = (0, 0);
        for v in 0..12 {
            let row = hits;
            for u in 0..24 {
                let p = [0.08 + 0.84 * u as f32 / 23.0, y - h / 2.0 + h * v as f32 / 11.0];
                let q = [0, 1].map(|k| ((p[k] - 0.5) * s[k] / zoom + foc[k]).clamp(0.0, 0.999));
                let cell = (q[1] * GRID.1 as f32) as usize * GRID.0 + (q[0] * GRID.0 as f32) as usize;
                hits += (look.grid.get(cell).copied().unwrap_or(0.0) > depth) as usize;
                all += 1;
            }
            if hits - row > 13 {
                return f32::INFINITY;
            }
        }
        hits as f32 / all as f32
    }

    /// Año gigante entre el fondo y la figura del primer plano de la escena.
    fn year_behind(&mut self, first: usize, source: usize, date: i32) -> bool {
        let (Some(look), Some(pic)) = (self.looks.get(&source), self.job.picture(source)) else { return false };
        let shot = &self.shots[first];
        if shot.kind != "photo" || shot.b - shot.a < 1.5 || look.pivot - look.far < 0.28 || self.behinds >= 4 {
            return false;
        }
        let depth = look.far + (look.pivot - look.far) * 0.55;
        let best = [0.21, 0.26, 0.31]
            .map(|y| {
                // La cámara se mueve: tiene que leerse al empezar y al terminar.
                let at = |k: usize, foc| self.covered(look, pic, foc, shot.cam.zoom[k], y, 0.19, depth - 0.04);
                (y, at(0, shot.cam.from).max(at(1, shot.cam.to)))
            })
            .into_iter()
            .min_by(|a, b| (a.1 - 0.16).abs().total_cmp(&(b.1 - 0.16).abs()));
        let Some((y, covered)) = best.filter(|(_, c)| (0.03..0.36).contains(c)) else { return false };
        let _ = covered;
        let (a, b) = (shot.a, shot.b);
        self.shots[first].behind = Some(json!({"text": date.to_string(), "y": y, "depth": depth, "size": if self.job.tall { 470 } else { 420 }}));
        self.texts.push(json!({"type": "nothing", "veil": true, "a": a, "b": b}));
        self.busy = b;
        self.behinds += 1;
        true
    }
}

/// Nombre y oficio de un retrato, solo si la propia ficha del archivo nombra a esa persona.
fn identity(pic: &Picture, look: &Look) -> Option<(String, String)> {
    let name = pic.article.clone();
    if pic.kind != Kind::Archive || name.is_empty() || name.contains('(') || look.faces.len() != 1 {
        return None;
    }
    let evidence = fold(&format!("{} {} {}", pic.title, pic.description, pic.label));
    let surname = fold(name.split_whitespace().last()?);
    if !evidence.contains(&surname) {
        return None;
    }
    let role = role(&pic.label, &name);
    Some((name, role))
}

/// Oficio que da el catálogo, hasta donde cabe en una línea: «Sacerdote, poeta y dramaturgo español», no solo «Sacerdote».
fn role(label: &str, name: &str) -> String {
    let Some(about) = label.strip_prefix(&format!("{name}, ")).and_then(|r| r.split(['[', ';', '(', '.']).next()) else { return String::new() };
    let mut text = String::new();
    for part in about.split(',').map(str::trim).filter(|p| !p.is_empty()) {
        if text.chars().count() + part.chars().count() + 2 > 42 {
            break;
        }
        text = if text.is_empty() { part.into() } else { format!("{text}, {part}") };
    }
    let mut c = text.chars();
    c.next().filter(|_| text.chars().count() > 3).map_or(String::new(), |f| f.to_uppercase().chain(c).collect())
}

/// ¿El artículo de donde sale la foto es una biografía? Dos o tres nombres con mayúscula y ninguna palabra de lugar u obra.
fn is_person(pic: &Picture) -> bool {
    const THINGS: [&str; 16] =
        ["universidad", "instituto", "hospital", "panteon", "museo", "plaza", "guerra", "batalla", "ciudad", "estado", "rio", "teatro", "premio", "orden", "palacio", "cementerio"];
    let words: Vec<&str> = pic.article.split_whitespace().collect();
    let title = fold(&pic.article);
    (2..=5).contains(&words.len()) && words.iter().filter(|w| w.starts_with(char::is_uppercase)).count() >= 2 && !THINGS.iter().any(|t| title.contains(t))
}

fn clean_title(text: &str) -> String {
    let plain = fold(text.trim_matches(|c: char| !c.is_alphanumeric()));
    if FILLERS.contains(&plain.as_str()) { String::new() } else { text.split_whitespace().collect::<Vec<_>>().join(" ") }
}

/// Escenas que merecen un vuelo: primero las que no tienen imagen, con aire entre uno y otro.
pub fn choose_flights(job: &Job, spots: &[Option<Spot>]) -> Vec<usize> {
    let mut seen: Vec<&Spot> = Vec::new();
    let mut options: Vec<(i32, usize)> = Vec::new();
    let roles: Vec<(&str, usize)> = job.scenes.iter().map(role_of).collect();
    for (i, scene) in job.scenes.iter().enumerate().skip(1).take(job.scenes.len().saturating_sub(2)) {
        let Some(spot) = &spots[i] else { continue };
        // Lo que se lee o lleva un rótulo grande no es momento de volar a ningún sitio.
        if ["cuenta", "respuesta", "pregunta", "veredicto"].contains(&roles[i].0) || roles[i].0 == "puesto" && roles[i - 1] != roles[i] {
            continue;
        }
        let fresh = seen.iter().all(|s| s.km(spot) > 40.0);
        if fresh && scene.b - scene.a > 3.2 {
            seen.push(spot);
            options.push((if scene.picture.is_none() { 2 } else { (i < 5) as i32 }, i));
        }
    }
    options.sort_by_key(|(rank, i)| (-rank, *i));
    let most = if job.duration() > 100.0 { 4 } else { 3 };
    let mut chosen: Vec<usize> = Vec::new();
    for (_, i) in options {
        if chosen.len() < most && chosen.iter().all(|c| c.abs_diff(i) > 1) {
            chosen.push(i);
        }
    }
    chosen.sort_unstable();
    chosen
}

pub fn direct(job: &Job, looks: &HashMap<usize, Look>, flights: &HashMap<usize, Flight>, src: impl Fn(&std::path::Path) -> String) -> Score {
    let tone = mood(&job.mood);
    let beat = 60.0 / tone.bpm;
    let mut st = Stage {
        job,
        looks,
        dice: Dice::new(&format!("{}{}", job.topic, job.scenes.len())),
        beat,
        shots: Vec::new(),
        texts: Vec::new(),
        cues: vec![Cue { t: 0.0, kind: "impact", gain: 1.0 }],
        mute: Vec::new(),
        busy: 0.0,
        last_move: 9,
        last_enter: "cut",
        behinds: 0,
        known: Vec::new(),
        cover: None,
        played: HashMap::new(),
    };
    let total = job.duration();
    let roles: Vec<(&str, usize)> = job.scenes.iter().map(role_of).collect();
    let clues = roles.iter().filter(|r| r.0 == "pista").map(|r| r.1).max().unwrap_or(0);
    let answer = roles.iter().position(|r| r.0 == "respuesta");
    let has = |i: usize| job.scenes[i].picture.is_some() && looks.contains_key(&i);
    let face = answer.and_then(|a| (a..job.scenes.len()).find(|i| has(*i)));
    // Ni la cara de la respuesta ni el número 1 salen antes de su momento.
    let spoils = |s: usize| answer.is_some_and(|a| job.owner(s) >= a) || roles[job.owner(s)] == ("puesto", 1);
    let mut ranked: Vec<usize> = (0..job.scenes.len()).filter(|i| has(*i)).collect();
    ranked.sort_by_key(|i| {
        let p = job.scenes[*i].picture.as_ref().unwrap();
        -(p.impact * 2 + 3 * p.own as i64)
    });
    // El primer fotograma decide si alguien se queda: abre la imagen de más impacto si supera con claridad a la de la primera frase.
    // Entre dos igual de llamativas, la que enseña lo que promete el titular.
    let promised: Vec<String> = job.hook.split_whitespace().map(bare).filter(|w| w.chars().count() >= 5).collect();
    let impact = |i: usize| {
        let said = fold(&job.scenes[i].text);
        job.scenes[i].picture.as_ref().map_or(0, |p| p.impact) + 2 * promised.iter().filter(|w| said.contains(w.as_str())).count().min(2) as i64
    };
    // «Este venezolano» sobre la cara de otro sería mentira: en la apertura no sale nadie que no sea el protagonista.
    let stranger = |i: usize| {
        job.picture(i).is_some_and(|p| !p.own && p.kind == Kind::Archive && (!looks[&i].faces.is_empty() || !p.article.is_empty() && !fold(&job.topic).contains(&fold(&p.article)) && is_person(p)))
    };
    let strongest = ranked
        .iter()
        .copied()
        .filter(|i| !stranger(*i) && !spoils(*i) && job.scenes[*i].picture.as_ref().is_some_and(|p| reach(p, job.tall) >= 0.78 && !is_paper(p)))
        .max_by_key(|i| (impact(*i), std::cmp::Reverse(*i)));
    let first = has(0) && !stranger(0);
    let wished = job.opening.as_deref().and_then(|id| (0..job.sources()).find(|s| looks.contains_key(s) && !spoils(*s) && job.picture(*s).is_some_and(|p| p.id == id)));
    let hero = wished.or(match strongest {
        Some(s) if !first || impact(s) >= impact(0) + 2 => Some(s),
        _ if first => Some(0),
        _ => ranked.iter().copied().find(|i| !stranger(*i) && !spoils(*i)),
    });
    // Con qué otras fotos podría abrir, de la más llamativa a la menos y las creadas con IA al final. Con una respuesta que esconder no hay elección.
    let mut heroes: Vec<usize> = if face.is_some() { Vec::new() } else { ranked.iter().copied().filter(|i| !stranger(*i) && !spoils(*i) && job.picture(*i).is_some_and(|p| reach(p, job.tall) >= 0.78 && !is_paper(p))).collect() };
    heroes.sort_by_key(|i| (Some(*i) != hero, job.picture(*i).is_some_and(|p| p.kind == Kind::Ai), std::cmp::Reverse(impact(*i)), *i));
    let heroes: Vec<String> = heroes.iter().take(16).map(|i| job.picture(*i).map_or_else(String::new, |p| p.id.clone())).collect();
    // El veredicto y la respuesta entran con la primera palabra, no a mitad de la pausa: hasta entonces se piensa.
    let edge = |i: usize| roles.get(i).filter(|r| ["veredicto", "respuesta"].contains(&r.0)).and_then(|_| job.scenes[i].words.first()).map(|w| (w.a - 0.10).max(job.scenes[i].a));
    let hook = clean_title(&job.hook);
    let mut last_tag = (String::new(), None::<i32>);
    let mut last_spot: Option<&Spot> = None;

    for (i, scene) in job.scenes.iter().enumerate() {
        let (a, b) = (if i == 0 { 0.0 } else { edge(i).unwrap_or(scene.a) }, edge(i + 1).unwrap_or(scene.b));
        let (place, date) = place_and_date(&scene.tag, &scene.text);
        let when = year(&date);
        let moved = !place.is_empty() && !last_tag.0.is_empty() && fold(&place) != fold(&last_tag.0) || when.zip(last_tag.1).is_some_and(|(x, y)| (x - y).abs() >= 8);
        let last_scene = i + 1 == job.scenes.len();
        let (role, number) = roles[i];
        // La cara se va aclarando con las pistas, sin llegar a reconocerse.
        st.cover = face.filter(|_| answer.is_some_and(|k| i < k)).map(|f| (f, 0.19 - 0.06 * if role == "pista" { (number - 1) as f32 / clues.max(1) as f32 } else { 1.0 }));
        let mut enter = if i == 0 { st.cut() } else { st.enter(scene, moved) };
        let pace = match scene.beat.as_str() {
            "twist" | "rehook" => 2.1,
            "payoff" => 3.1,
            _ => 2.5,
        };

        if i == 0 {
            // Apertura: el gancho manda. Cortes de alrededor de un segundo y vuelta a la imagen principal.
            if let Some((source, blur)) = st.cover {
                st.shade(i, source, blur, a, b, enter);
            } else if let Some(hero) = hero {
                let mut order = vec![hero];
                order.extend((hero != 0 && first).then_some(0));
                order.extend(job.gallery(0).into_iter().skip(1).filter(|s| looks.contains_key(s) && !stranger(*s) && !spoils(*s)));
                order.extend(
                    ranked
                        .iter()
                        .copied()
                        .filter(|j| *j != hero && *j != 0 && !stranger(*j) && !spoils(*j) && job.scenes[*j].picture.as_ref().is_some_and(|p| p.impact >= 7 && reach(p, job.tall) > 1.0))
                        .take(2),
                );
                let marks = cuts(&scene.words, a, b, ((b - a) / 1.25).round().clamp(2.0, 5.0) as usize, beat / 2.0);
                let mut at = vec![a];
                at.extend(marks);
                at.push(b);
                let n = at.len() - 1;
                for k in 0..n {
                    let source = order[k % order.len()];
                    let e = if k == 0 { st.cut() } else { Enter { hit: 0.30, ..st.cut() } };
                    if k > 0 {
                        st.cues.push(Cue { t: at[k], kind: "whoosh_short", gain: 0.7 });
                    }
                    st.photo(i, source, at[k], at[k + 1], 99.0, e);
                }
            } else {
                st.spoken(i, &scene.words, a, b, enter);
                last_tag = (place, when);
                continue;
            }
            if !hook.is_empty() {
                let end = b.min(2.9).max(2.2);
                let low = st.hook_low(&hook, end);
                st.texts.push(json!({"type": "hook", "veil": !low, "low": low, "a": 0.0, "b": end, "words": headline(&hook)}));
                st.busy = end;
            }
            last_tag = (place, when);
            continue;
        }

        // Hasta cuándo dura el rótulo grande de esta parte y con qué foto, si la escena no tiene la suya o toca enseñar otra.
        let mut stamp: Option<(f32, Option<usize>)> = None;
        match role {
            "cuenta" => {
                st.countdown(i, a, b, enter);
                continue;
            }
            "pregunta" => {
                // Entera en una pantalla y sobre su propia foto, borrosa: el veredicto la descubre.
                st.cover = has(i).then_some((i, 0.25));
                st.sound(a, &enter);
                st.tell(i, &scene.words, a, b, enter, 14);
                let mut t = scene.words.last().map_or(b, |w| w.b) + 0.15;
                while t < b - 0.1 {
                    st.cues.push(Cue { t, kind: "tick", gain: 1.0 });
                    t += 0.32;
                }
                continue;
            }
            "respuesta" => {
                enter = Enter { hit: 0.9, flash: 0.5, ..st.cut() };
                let end = b.min(a + 3.8);
                // Abajo, para no tapar la cara. Mientras la voz dice el nombre, el subtítulo sobra.
                st.texts.push(json!({"type": "place", "low": true, "big": true, "a": a + 0.05, "b": end, "text": job.secret, "note": ""}));
                st.mute.push((a - 0.02, scene.words.iter().find(|w| w.text.ends_with(['.', ',', ':'])).map_or(a + 1.5, |w| w.b).min(end)));
                stamp = (!has(i)).then_some((end, face));
                st.cues.push(Cue { t: a, kind: "shimmer", gain: 1.0 });
                st.known.push(fold(&job.secret));
                st.busy = end;
            }
            "veredicto" => {
                let truth = !bare(scene.text.split_whitespace().next().unwrap_or("")).starts_with("mito");
                let at = scene.words.first().map_or(a, |w| w.a) + 0.05;
                let end = (at + 2.2).min(b);
                enter = Enter { hit: 0.7, flash: 0.2, ..st.cut() };
                let asked = i.checked_sub(1).filter(|q| roles[*q].0 == "pregunta" && has(*q));
                // Con una cara delante, el sello va debajo. El subtítulo «Mito.» repetiría lo mismo.
                let low = asked.or(has(i).then_some(i)).is_some_and(|p| !looks[&p].faces.is_empty());
                st.texts.push(json!({"type": "verdict", "veil": !low, "low": low, "a": at, "b": end, "text": if truth { "VERDAD" } else { "MITO" }, "good": truth}));
                st.mute.push((a - 0.02, scene.words.first().map_or(a, |w| w.b)));
                st.cues.push(Cue { t: at, kind: if truth { "shimmer" } else { "drop" }, gain: 1.0 });
                st.busy = end;
                stamp = (asked.is_some() || !has(i)).then_some((end, asked));
            }
            "puesto" if i == 0 || roles[i - 1] != roles[i] => {
                let name = job.places.len().checked_sub(number).and_then(|k| job.places.get(k)).cloned().unwrap_or_default();
                let end = b.min(a + RANK_S);
                enter = Enter { hit: if number == 1 { 1.0 } else { 0.6 }, flash: if number == 1 { 0.5 } else { 0.15 }, ..st.cut() };
                st.texts.push(json!({"type": "rank", "veil": true, "a": a + 0.04, "b": end, "n": number, "name": name}));
                // Hasta que acaba de decir el nombre, el subtítulo repetiría lo que ya se lee en grande.
                let named = scene.words.iter().skip_while(|w| !w.text.ends_with(':')).skip(1).find(|w| w.text.ends_with(['.', ',', ';']));
                st.mute.push((a - 0.02, named.map_or(a, |w| w.b).min(end)));
                if number == 1 {
                    st.cues.push(Cue { t: (a - 1.1).max(0.0), kind: "riser", gain: 0.9 });
                }
                st.known.push(fold(&name));
                st.busy = end;
                stamp = (!has(i)).then_some((end, (i..roles.len()).take_while(|j| roles[*j] == roles[i]).find(|j| has(*j))));
            }
            _ => {}
        }

        // El video se repite solo: los últimos segundos vuelven a la imagen del principio, y la voz sigue como si nada.
        let back = last_scene.then(|| home(scene, a, b)).filter(|_| i > 0);
        let body_end = back.unwrap_or(b);
        let mut start = a;
        let first_shot = st.shots.len();
        st.sound(a, &enter);
        if enter.kind == "cut" && enter.hit == 0.0 && i % 2 == 0 {
            st.cues.push(Cue { t: a, kind: "whoosh_short", gain: 0.45 });
        }

        // Mientras dura el rótulo manda la imagen; la frase en grande, si hace falta, viene después.
        if let Some((end, source)) = stamp {
            let end = if body_end - end > 1.6 { end } else { body_end };
            let near = (1..job.scenes.len()).flat_map(|d| [i.checked_sub(d), Some(i + d)]).flatten().find(|j| *j < job.scenes.len() && has(*j) && !spoils(*j));
            match (source, near) {
                (Some(p), _) => st.photo(i, p, a, end, 99.0, enter.clone()),
                (None, Some(p)) => st.shade(i, p, 0.25, a, end, enter.clone()),
                (None, None) => st.spoken(i, &scene.words, a, end, enter.clone()),
            }
            start = end;
            enter = Enter { hit: 0.2, ..st.cut() };
        }
        if let Some(plan) = flights.get(&i) {
            let alone = !has(i);
            let span = if alone { ((body_end - a) * 0.62).max(3.2).min(body_end - a) } else { (body_end - a).min(2.9).min((body_end - a) * 0.52).max(1.9) };
            let marks = cuts(&scene.words, a, body_end, 2, beat / 2.0);
            let end = marks.first().copied().filter(|t| (*t - a - span).abs() < 0.8).unwrap_or(a + span);
            let end = if body_end - end < 1.3 { body_end } else { end };
            if enter.kind != "leak" {
                enter = Enter { kind: "leak", d: 0.5, dir: [1.0, 0.0], hit: 0.0, flash: 0.0 };
            }
            st.flight(i, plan, last_spot, a, end, enter.clone());
            last_spot = Some(&plan.spot);
            // Del mapa se cae dentro de la escena.
            enter = Enter { kind: "through", d: 0.5, dir: [1.0, 0.0], hit: 0.0, flash: 0.0 };
            if end < body_end {
                st.sound(end, &enter);
            }
            last_tag = (place.clone(), when);
            start = end;
        }

        let mut titled = false;
        if start < body_end - 0.05 {
            let words: Vec<Word> = scene.words.iter().filter(|w| w.a >= start - 0.15 && w.a < body_end - 0.02).cloned().collect();
            if has(i) {
                let first = st.shots.len();
                st.photos(i, &job.gallery(i), start, body_end, pace, enter.clone());
                // Un rótulo dice de quién o de dónde es lo que se ve: no puede quedarse sobre la foto siguiente.
                let own = scene.picture.as_ref().map(|p| p.id.as_str());
                let seen = st.shots[first..].iter().take_while(|s| s.photo.as_deref() == own).last().map_or(start, |s| s.b);
                let (pic, look) = (scene.picture.as_ref().unwrap(), &looks[&i]);
                let fresh = (when.is_some() && when != last_tag.1) || (!place.is_empty() && fold(&place) != fold(&last_tag.0));
                // Una película dice qué es y de cuándo mientras se ve por primera vez.
                let films: Vec<(f32, f32, String)> = st.shots[first..].iter().filter_map(|s| Some((s.a, s.b, film_tag(job, s.photo.as_deref()?)?))).collect();
                for (n, (from, to, tag)) in films.iter().enumerate() {
                    if *from < st.busy - 0.2 || films[..n].iter().any(|f| f.2 == *tag) {
                        continue;
                    }
                    let (what, when) = tag.rsplit_once(", ").unwrap_or((tag, ""));
                    st.texts.push(json!({"type": "place", "veil": true, "a": from + 0.12, "b": to.min(from + 3.2), "text": what, "note": when}));
                    st.busy = to.min(from + 3.2);
                    titled = true;
                }
                if seen <= start || titled {
                    // Con el rótulo de la película basta: dos lugares a la vez se confunden.
                    titled = true;
                } else if let Some((name, role)) = identity(pic, look).filter(|(n, _)| !st.known.contains(&fold(n))) {
                    st.known.push(fold(&name));
                    let end = (start + 3.2).min(seen);
                    // Abajo: arriba taparía la cara de quien se presenta.
                    st.texts.push(json!({"type": "place", "low": true, "a": start + 0.15, "b": end, "text": name, "note": role}));
                    st.busy = end;
                    titled = true;
                } else if let Some(y) = when.filter(|y| fresh && start >= st.busy && pic.is_from(*y))
                    && first < st.shots.len()
                    && st.year_behind(first, i, y)
                {
                    titled = true;
                }
                let (named, dated) = (!place.is_empty() && pic.is_of(&place), !date.is_empty() && when.is_none_or(|y| pic.is_from(y)));
                if !titled && fresh && start >= st.busy - 0.2 && (named || dated) {
                    let end = (start + 2.9).min(seen);
                    let (text, note) = if named { (place.clone(), if dated { date.clone() } else { String::new() }) } else { (date.clone(), String::new()) };
                    st.texts.push(json!({"type": "place", "veil": true, "a": start + 0.12, "b": end, "text": text, "note": note}));
                    st.busy = end;
                    titled = true;
                }
                last_tag = (if place.is_empty() { last_tag.0 } else { place }, when.or(last_tag.1));
            } else {
                let stat = figure(&scene.stat).filter(|_| body_end - start > 4.0 && stamp.is_none());
                if let Some((value, before, after, unit, count)) = stat {
                    // Sin imagen, la cifra llena la pantalla y después sigue la frase.
                    let marks = cuts(&words, start, body_end, 2, beat / 2.0);
                    let half = marks.first().copied().unwrap_or(start + 2.4);
                    let (head, tail): (Vec<Word>, Vec<Word>) = words.iter().cloned().partition(|w| w.a < half - 0.02);
                    let _ = head;
                    let near = ranked.iter().copied().min_by_key(|j| j.abs_diff(i));
                    let shot = Shot {
                        kind: "photo",
                        scene: i,
                        a: start,
                        b: half,
                        photo: near.map(|s| st.photo_id(s)),
                        cam: Cam { x: [-0.03, 0.03], zoom: [1.2, 1.4], ..st.still() },
                        fx: Fx { dust: 0.8, leak: 0.2, ..Fx::default() },
                        enter: enter.clone(),
                        pivot: 0.5,
                        light: 0.36,
                        soft: 1.0,
                        tilt: 0.0,
                        rack: false,
                        skip: 0.0,
                        back: false,
                        behind: None,
                        map: None,
                    };
                    st.push(shot);
                    st.texts.push(json!({"type": "stat", "full": true, "a": start + 0.15, "b": half, "value": value, "before": before, "after": after, "unit": unit, "count": count}));
                    st.cues.push(Cue { t: start + 0.15, kind: "count", gain: 0.8 });
                    let quiet = Enter { hit: 0.2, ..st.cut() };
                    st.spoken(i, &tail, half, body_end, quiet);
                } else {
                    st.spoken(i, &words, start, body_end, enter.clone());
                }
                titled = true;
            }
        }
        // Una cifra sobre la foto, justo cuando la voz la dice.
        if !titled
            && st.busy <= start + 0.05
            && let Some((value, before, after, unit, count)) = figure(&scene.stat)
        {
            let digits = |w: &Word| w.text.chars().any(|c| c.is_ascii_digit());
            let key = bare(unit.split_whitespace().next().unwrap_or(""));
            let at = scene.words.iter().find(|w| digits(w) || (!key.is_empty() && bare(&w.text) == key)).map_or(start + 0.5, |w| w.a - 0.12).max(start + 0.2);
            let end = (at + 2.8).min(body_end);
            if end - at > 1.1 {
                st.texts.push(json!({"type": "stat", "veil": true, "a": at, "b": end, "value": value, "before": before, "after": after, "unit": unit, "count": count}));
                st.cues.push(Cue { t: at, kind: "count", gain: 0.7 });
                st.busy = end;
            }
        }
        if let Some(from) = back {
            // El primer plano, del final al principio: el último fotograma es el primero. La tensión que sube cae sobre el golpe con el que abre.
            let first = &st.shots[0];
            let clip = first.photo.as_deref().is_some_and(|id| (0..job.sources()).filter_map(|s| job.picture(s)).any(|p| p.id == id && p.clip.is_some()));
            let shot = Shot { scene: i, a: from, b, back: !clip, enter: Enter { kind: "ink", d: 0.6, dir: [1.0, 0.0], hit: 0.0, flash: 0.0 }, ..first.clone() };
            st.push(shot);
            st.cues.push(Cue { t: total, kind: "riser", gain: 0.6 });
            if let Some(mut hook) = st.texts.iter().find(|t| t["type"] == "hook").cloned() {
                (hook["loop"], hook["a"], hook["b"]) = (true.into(), (total - LOOP_S).into(), total.into());
                st.texts.push(hook);
            }
        }
        if st.shots.len() > first_shot && scene.beat == "twist" {
            // En el giro, la cámara da un golpe hacia la imagen sobre la palabra clave.
            let key = scene.words.iter().find(|w| w.key && w.a > start + 0.6).map(|w| w.a);
            if let Some(t) = key
                && let Some(shot) = st.shots[first_shot..].iter_mut().find(|s| s.kind == "photo" && s.soft == 0.0 && s.a < t && s.b > t + 0.7)
            {
                shot.cam.snap = Some(t);
                st.cues.push(Cue { t, kind: "impact_soft", gain: 0.8 });
            }
        }
    }

    seal(&mut st.shots, total);
    let titled = st.texts.iter().find(|x| x["type"] == "hook" && x["a"] == 0.0).and_then(|x| x["b"].as_f64()).unwrap_or(0.0) as f32;
    st.texts.extend(tags(job, &roles, titled));
    let captions: Vec<Value> = job.blocks.iter().filter(|k| !st.mute.iter().any(|(a, b)| k.a >= *a && k.a < *b)).map(|k| json!({"a": k.a, "b": k.b, "words": written(&k.words)})).collect();
    // Lo que no enseña aquello que se cuenta lo dice: qué está creado con IA y qué video solo ilustra.
    let owned = |id: &str| {
        let pic = (0..job.sources()).filter_map(|s| job.picture(s)).find(|p| p.id == id)?;
        match pic.kind {
            Kind::Ai => Some("Recreación con IA"),
            Kind::Stock if pic.clip.is_some() => Some("Imagen ilustrativa"),
            _ => None,
        }
    };
    let mut notices: Vec<(f32, f32, &str)> = Vec::new();
    for s in st.shots.iter().filter(|s| s.soft == 0.0) {
        let Some(note) = s.photo.as_deref().and_then(owned) else { continue };
        match notices.last_mut() {
            Some(last) if s.a - last.1 < 0.1 && last.2 == note => last.1 = s.b,
            _ => notices.push((s.a, s.b, note)),
        }
    }
    st.texts.extend(notices.into_iter().map(|(a, b, text)| json!({"type": "notice", "a": a, "b": b, "text": text})));
    let photos: HashMap<String, Value> = looks
        .iter()
        .filter_map(|(i, look)| {
            let p = job.picture(*i)?;
            let mut photo = json!({"src": src(&p.path), "depth": src(&look.depth), "w": p.size.0, "h": p.size.1, "far": look.far});
            if let Some(clip) = &p.clip {
                photo["clip"] = json!({"src": src(&clip.path), "fps": clip.fps, "frames": clip.frames});
            }
            Some((p.id.clone(), photo))
        })
        .collect();
    st.cues.sort_by(|a, b| a.t.total_cmp(&b.t));
    // Intensidad de la música: abre fuerte, respira, sube hacia el giro y se recoge al final.
    let mut acts = vec![(0.0, 0.85)];
    for (i, s) in job.scenes.iter().enumerate().skip(1) {
        let p = i as f32 / job.scenes.len() as f32;
        let level = match (roles[i], s.beat.as_str()) {
            (("respuesta" | "veredicto", _) | ("puesto", 1), _) => 1.0,
            (("cuenta" | "pregunta", _), _) => 0.46,
            (("pista" | "puesto", _), _) => 0.60 + 0.35 * p,
            (_, "twist") => 1.0,
            (_, "rehook") => 0.92,
            (_, "payoff") => 0.45,
            (_, "curiosity") => 0.58,
            _ => 0.5 + 0.4 * p,
        };
        acts.push((s.a, if i + 1 == job.scenes.len() { 0.38 } else { level }));
    }
    let [contrast, satur, bloom, vignette, grain] = tone.look;
    let json = json!({
        "w": if job.tall { 1080 } else { 1920 }, "h": if job.tall { 1920 } else { 1080 }, "dur": total, "accent": tone.accent,
        "look": {"contrast": contrast, "satur": satur, "bloom": bloom, "vignette": vignette, "grain": grain, "warm": tone.warm, "shadow": tone.shadow, "highlight": tone.highlight},
        "photos": photos, "shots": st.shots, "texts": st.texts, "captions": captions, "cues": st.cues, "heroes": heroes,
    });
    Score { json, shots: st.shots, cues: st.cues, acts, bpm: tone.bpm }
}

/// Lo que tarda en reaparecer el titular antes de que el video vuelva a empezar.
const LOOP_S: f32 = 0.30;

/// Desde cuándo se vuelve a la imagen del principio: con la pregunta final, o con la palabra que empieza unos tres segundos antes del final.
fn home(scene: &Scene, a: f32, b: f32) -> f32 {
    let ask = scene.words.iter().rposition(|w| w.text.contains('¿')).map(|n| scene.words[n].a);
    let near = ask.unwrap_or(a).max(b - 3.2);
    let from = scene.words.iter().map(|w| w.a - 0.12).find(|t| *t >= near - 0.15).filter(|t| b - t >= 1.4).unwrap_or(b - 2.0).max(a);
    // Un resto de menos de un segundo de la escena anterior sería un parpadeo.
    if from - a < 1.0 { a } else { from }
}

/// Qué es y de cuándo una película: «Caracas, 1929».
fn film_tag(job: &Job, id: &str) -> Option<String> {
    let pic = (0..job.sources()).filter_map(|s| job.picture(s)).find(|p| p.id == id)?;
    pic.clip.as_ref().filter(|_| pic.kind == Kind::Archive).map(|c| c.tag.clone()).filter(|t| !t.is_empty())
}

const RANK_S: f32 = 3.4; // lo que dura en pantalla el número de cada puesto

/// «pista 2» → («pista», 2); «cuenta» → («cuenta», 0).
fn role_of(scene: &Scene) -> (&str, usize) {
    scene.part.rsplit_once(' ').and_then(|(name, n)| Some((name, n.parse().ok()?))).unwrap_or((scene.part.as_str(), 0))
}

/// Etiqueta con la pista, la pregunta o el puesto por el que se va. Mientras dura el titular, el nombre del juego, que reaparece al final con él.
fn tags(job: &Job, roles: &[(&str, usize)], titled: f32) -> Vec<Value> {
    let series = match job.format.as_str() {
        "quien" if job.scenes.iter().any(|s| fold(&s.text).contains("que soy?")) => "¿Qué soy?",
        "quien" => "¿Quién soy?",
        "mito" => "Mito o verdad",
        "ranking" => "Cuenta atrás",
        _ => return Vec::new(),
    };
    // Pregunta, veredicto y prueba van bajo la misma etiqueta.
    fn group<'a>(r: &(&'a str, usize)) -> (&'a str, usize) {
        (if ["pregunta", "veredicto", "prueba"].contains(&r.0) { "pregunta" } else { r.0 }, r.1)
    }
    let of = roles.iter().map(|r| r.1).max().unwrap_or(0);
    let mut out = vec![json!({"type": "tag", "a": 0.0, "b": titled.max(1.5), "text": series, "n": 0, "of": 0})];
    let mut i = 0;
    while i < roles.len() {
        let mine = group(&roles[i]);
        let end = (i..roles.len()).find(|j| group(&roles[*j]) != mine).unwrap_or(roles.len());
        let b = job.scenes[end - 1].b;
        // El puesto ya entra con su número en grande: la etiqueta lo releva.
        let a = if i == 0 { titled.max(1.5) } else { job.scenes[i].a + if mine.0 == "puesto" { RANK_S } else { 0.0 } };
        let text = match mine {
            ("pista", n) => format!("Pista {n}"),
            ("pregunta", n) => format!("Pregunta {n}"),
            ("puesto", n) => format!("Número {n}"),
            _ => String::new(),
        };
        if !text.is_empty() && b - a > 0.6 {
            out.push(json!({"type": "tag", "a": a, "b": b, "text": text, "n": if mine.0 == "puesto" { of + 1 - mine.1 } else { mine.1 }, "of": of}));
        }
        i = end;
    }
    out.push(json!({"type": "tag", "loop": true, "a": job.duration() - LOOP_S, "b": job.duration(), "text": series, "n": 0, "of": 0}));
    out
}

/// Los planos cubren el video entero sin huecos, y ninguna transición dura más que los planos que une.
fn seal(shots: &mut [Shot], total: f32) {
    let n = shots.len();
    for i in 0..n {
        shots[i].b = if i + 1 < n { shots[i + 1].a } else { total };
    }
    for i in 1..n {
        let room = (shots[i - 1].b - shots[i - 1].a).min(shots[i].b - shots[i].a) * 0.8;
        if shots[i].enter.d > room {
            shots[i].enter.d = room.max(0.0);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::job::Block;
    use std::path::PathBuf;

    fn job(pictures: &[bool]) -> Job {
        let text = "En 1933, el taller de Bailadores ya movía tres trapiches con agua del río.";
        let mut scenes = Vec::new();
        let mut blocks = Vec::new();
        for (i, has) in pictures.iter().enumerate() {
            let (a, b) = (i as f32 * 6.0, i as f32 * 6.0 + 6.0);
            let said = if i + 1 == pictures.len() { "Hoy sigue allí. ¿Qué habrías hecho tú?" } else { text };
            let list: Vec<&str> = said.split_whitespace().collect();
            let step = 5.6 / list.len() as f32;
            let words: Vec<Word> = list.iter().enumerate().map(|(k, w)| Word { text: w.to_string(), a: a + 0.2 + k as f32 * step, b: a + 0.2 + (k + 1) as f32 * step, key: false }).collect();
            blocks.extend(words.chunks(3).map(|c| Block { a: c[0].a, b: c[c.len() - 1].b, words: c.to_vec() }));
            scenes.push(Scene {
                text: said.into(),
                a,
                b,
                tag: format!("BAILADORES · {}", 1930 + i * 10),
                place: String::new(),
                stat: "3 trapiches".into(),
                beat: ["stakes", "curiosity", "twist", "rehook", "payoff"][i % 5].into(),
                part: String::new(),
                sound: String::new(),
                words,
                picture: has.then(|| Picture {
                    id: (i + 1).to_string(),
                    path: PathBuf::from("x.png"),
                    size: (1080, 1920),
                    kind: Kind::Ai,
                    title: String::new(),
                    label: String::new(),
                    article: String::new(),
                    description: String::new(),
                    impact: 8,
                    own: false,
                    year: None,
                    clip: None,
                }),
            });
        }
        Job {
            music: true,
            dir: PathBuf::new(),
            topic: "Luis Zambrano".into(),
            format: "historia".into(),
            secret: String::new(),
            places: Vec::new(),
            hook: "El motor de 20 piezas".into(),
            opening: None,
            mood: String::new(),
            era: String::new(),
            tall: true,
            narration: PathBuf::new(),
            scenes,
            more: Vec::new(),
            blocks,
        }
    }

    fn looks(job: &Job) -> HashMap<usize, Look> {
        let look =
            Look { depth: PathBuf::from("d.png"), focus: vec![[0.5, 0.6], [0.3, 0.3]], faces: vec![], pivot: 0.7, far: 0.1, open: 0.1, relief: 0.7, grid: vec![0.1; GRID.0 * GRID.1], luma: 0.4 };
        (0..job.sources()).filter(|s| job.picture(*s).is_some()).map(|s| (s, look.clone())).collect()
    }

    /// Un trabajo con estructura propia: cada escena con su papel, su frase y su foto.
    fn game(format: &str, parts: &[(&str, &str)]) -> Job {
        let mut job = job(&vec![true; parts.len()]);
        job.format = format.into();
        for (scene, (part, text)) in job.scenes.iter_mut().zip(parts) {
            (scene.part, scene.text) = (part.to_string(), text.to_string());
            scene.stat.clear();
            let list: Vec<&str> = text.split_whitespace().collect();
            let (start, step) = (scene.a + 0.2, (scene.b - scene.a - 0.4) / list.len() as f32);
            scene.words = list.iter().enumerate().map(|(k, w)| Word { text: w.to_string(), a: start + k as f32 * step, b: start + (k + 1) as f32 * step, key: false }).collect();
        }
        job.blocks = job.scenes.iter().flat_map(|s| s.words.chunks(3)).map(|c| Block { a: c[0].a, b: c[c.len() - 1].b, words: c.to_vec() }).collect();
        job
    }

    fn texts(score: &Score, kind: &str) -> Vec<Value> {
        score.json["texts"].as_array().unwrap().iter().filter(|x| x["type"] == kind).cloned().collect()
    }

    #[test]
    fn a_riddle_keeps_its_secret_until_the_answer() {
        let mut job = game(
            "quien",
            &[
                ("pista 1", "Construí un motor de veinte piezas."),
                ("pista 2", "Solo cursé hasta tercer grado."),
                ("pista 3", "Fabriqué turbinas para los pueblos."),
                ("pista 4", "Una universidad me hizo doctor."),
                ("cuenta", "¿Ya sabes quién soy? Tres. Dos. Uno."),
                ("respuesta", "Soy Luis Zambrano, inventor sin estudios."),
                ("final", "Tenía un taller en Tovar. ¿Con qué pista lo supiste?"),
            ],
        );
        job.secret = "Luis Zambrano".into();
        let score = run(&job);
        let reveal = job.scenes[5].a;
        for shot in score.shots.iter().filter(|s| s.photo.as_deref() == Some("6") || s.photo.as_deref() == Some("7")) {
            assert!(shot.a >= reveal - 0.01 || shot.soft >= 0.38, "la cara se reconoce en {:.1} s", shot.a);
        }
        assert!(score.shots.iter().any(|s| s.b <= reveal && s.photo.as_deref() == Some("6")), "se intuye a alguien detrás de las pistas");
        for text in score.json["texts"].as_array().unwrap() {
            assert!(text["a"].as_f64().unwrap() as f32 >= reveal - 0.01 || !fold(&text.to_string()).contains("zambrano"), "{text}");
        }
        assert_eq!(texts(&score, "countdown")[0]["marks"].as_array().unwrap().iter().map(|m| m["n"].as_u64().unwrap()).collect::<Vec<_>>(), [3, 2, 1]);
        let labels: Vec<String> = texts(&score, "tag").iter().map(|x| x["text"].as_str().unwrap().into()).collect();
        assert_eq!(labels, ["¿Quién soy?", "Pista 1", "Pista 2", "Pista 3", "Pista 4", "¿Quién soy?"], "el último fotograma es como el primero");
        let name = texts(&score, "place").into_iter().find(|x| x["big"] == true).expect("el nombre sale en grande con la respuesta");
        assert_eq!(name["text"], "Luis Zambrano");
        assert!(name["low"] == true, "abajo: arriba taparía la cara");
    }

    #[test]
    fn a_big_face_is_blurred_more_than_a_small_one() {
        let job = game("quien", &[("pista 1", "Construí un motor de veinte piezas."), ("respuesta", "Soy Luis Zambrano, inventor sin estudios.")]);
        let blur = |size: f32| {
            let mut looks = looks(&job);
            looks.get_mut(&1).unwrap().faces = vec![[0.4, 0.2, size, size * 0.7]];
            direct(&job, &looks, &HashMap::new(), |p| p.display().to_string()).shots.iter().find(|s| s.photo.as_deref() == Some("2")).unwrap().soft
        };
        assert!(blur(0.36) > blur(0.14) * 1.5);
    }

    /// Dos textos grandes a la vez no se leen.
    fn clear(score: &Score, big: &str) {
        let span = |x: &Value| (x["a"].as_f64().unwrap(), x["b"].as_f64().unwrap());
        for x in texts(score, big) {
            for w in texts(score, "words") {
                let ((a, b), (c, d)) = (span(&x), span(&w));
                assert!(b <= c + 0.02 || d <= a + 0.02, "«{}» se pisa con la frase", x["text"].as_str().or(x["name"].as_str()).unwrap_or(""));
            }
        }
    }

    #[test]
    fn without_a_photo_the_stamp_and_the_sentence_take_turns() {
        let mut job = game(
            "mito",
            &[
                ("inicio", "Una de estas tres cosas es mentira."),
                ("pregunta 1", "¿Delató al pirata Francis Drake en 1595?"),
                ("veredicto 1", "Mito. Lo cuenta un poema de Lope de Vega que se publicó en 1598."),
                ("final", "Sigue ahí cada noche. ¿Cuál te creíste?"),
            ],
        );
        job.scenes[2].picture = None;
        let score = run(&job);
        clear(&score, "verdict");
        let stamp = texts(&score, "verdict")[0]["a"].as_f64().unwrap() as f32;
        let shot = score.shots.iter().find(|s| s.a <= stamp && s.b > stamp).unwrap();
        assert!(shot.photo.as_deref() == Some("2") && shot.soft == 0.0, "el veredicto descubre la foto de su pregunta");
        assert_eq!(texts(&score, "words")[0]["pages"].as_array().unwrap().len(), 1, "la pregunta se lee entera");

        let mut job = game(
            "ranking",
            &[
                ("inicio", "La fórmula del número uno estuvo en una pared."),
                ("puesto 1", "Número 1: el amargo de Angostura, un remedio de 1822 para el estómago."),
                ("puesto 1", "Se vende en todo el mundo. ¿Cuál faltó?"),
            ],
        );
        job.places = vec!["Amargo de Angostura".into()];
        job.scenes[1].picture = None;
        clear(&run(&job), "rank");
    }

    #[test]
    fn each_verdict_is_stamped_as_it_is_said() {
        let job = game(
            "mito",
            &[
                ("inicio", "Una de estas tres cosas es mentira."),
                ("pregunta 1", "¿Aparece hasta 260 noches al año?"),
                ("veredicto 1", "Verdad. Hasta 260 noches sobre el lago."),
                ("prueba 1", "Nace donde el río llega al lago."),
                ("pregunta 2", "¿Delató al pirata Francis Drake?"),
                ("veredicto 2", "Mito. Lo cuenta un poema de Lope."),
                ("final", "Sigue ahí cada noche. ¿Cuál te creíste?"),
            ],
        );
        let score = run(&job);
        assert_eq!(
            texts(&score, "verdict").iter().map(|x| (x["text"].as_str().unwrap().to_string(), x["good"].as_bool().unwrap())).collect::<Vec<_>>(),
            [("VERDAD".to_string(), true), ("MITO".to_string(), false)]
        );
        let (question, answer) = (&job.scenes[4], &job.scenes[5]);
        assert!(texts(&score, "verdict").iter().all(|x| !(question.a..question.b).contains(&(x["a"].as_f64().unwrap() as f32))), "el sello no se adelanta a la pregunta");
        assert!((texts(&score, "verdict")[1]["a"].as_f64().unwrap() as f32 - answer.a).abs() < 0.6);
        assert_eq!(texts(&score, "tag").iter().map(|x| x["text"].as_str().unwrap().to_string()).collect::<Vec<_>>(), ["Mito o verdad", "Pregunta 1", "Pregunta 2", "Mito o verdad"]);
    }

    #[test]
    fn a_ranking_counts_down_and_does_not_show_number_one_early() {
        let mut job = game(
            "ranking",
            &[
                ("inicio", "La fórmula del número uno estuvo en una pared."),
                ("puesto 3", "Número 3: el ponche crema, de 1904."),
                ("puesto 3", "Ganó un premio en Londres."),
                ("puesto 2", "Número 2: el cuatro venezolano."),
                ("puesto 1", "Número 1: el amargo de Angostura."),
                ("final", "Se vende en todo el mundo. ¿Cuál faltó?"),
            ],
        );
        job.places = ["Ponche crema", "Cuatro venezolano", "Amargo de Angostura"].map(String::from).to_vec();
        job.scenes[4].picture.as_mut().unwrap().impact = 10;
        let score = run(&job);
        assert!(score.shots.iter().filter(|s| s.a < job.scenes[4].a - 0.01).all(|s| s.photo.as_deref() != Some("5")), "el número 1 se enseña antes de tiempo");
        let numbers: Vec<(u64, String)> = texts(&score, "rank").iter().map(|x| (x["n"].as_u64().unwrap(), x["name"].as_str().unwrap().into())).collect();
        assert_eq!(numbers, [(3, "Ponche crema".to_string()), (2, "Cuatro venezolano".to_string()), (1, "Amargo de Angostura".to_string())]);
    }

    /// Le da a una escena más fotos, además de la suya.
    fn with_more(job: &mut Job, scene: usize, letters: &str) {
        for letter in letters.chars() {
            let photo = Picture { id: format!("{}{letter}", scene + 1), kind: Kind::Archive, ..job.scenes[0].picture.clone().unwrap() };
            job.more.push((scene, photo));
        }
    }

    fn seen_in(score: &Score, scene: usize) -> Vec<String> {
        score.shots.iter().filter(|s| s.scene == scene && s.kind != "map").filter_map(|s| s.photo.clone()).collect()
    }

    #[test]
    fn a_scene_changes_photo_before_repeating_one() {
        let mut job = job(&[true; 6]);
        with_more(&mut job, 2, "b");
        with_more(&mut job, 3, "bc");
        let score = run(&job);
        let (two, three) = (seen_in(&score, 2), seen_in(&score, 3));
        assert_eq!(two[..2], ["3".to_string(), "3b".to_string()], "{two:?}");
        assert_eq!(three[..3], ["4".to_string(), "4b".to_string(), "4c".to_string()], "{three:?}");
        assert!(score.shots.iter().all(|s| s.b - s.a > 1.0 || s.scene == 0), "ningún plano dura un parpadeo");
        assert!(score.json["photos"]["4c"].is_object(), "el motor recibe todas las fotos");
    }

    #[test]
    fn the_headline_leaves_the_face_in_sight() {
        let low = |y: f32, h: f32, tall: bool| {
            let mut job = job(&[true; 6]);
            job.tall = tall;
            let mut looks = looks(&job);
            looks.values_mut().for_each(|l| l.faces = vec![[0.35, y, 0.3, h]]);
            let score = direct(&job, &looks, &HashMap::new(), |p| p.display().to_string());
            texts(&score, "hook")[0]["low"] == true
        };
        assert!(low(0.14, 0.18, true), "cara arriba: el titular baja");
        assert!(!low(0.55, 0.18, true), "cara abajo: el titular se queda arriba");
        assert!(!low(0.14, 0.18, false), "en horizontal hay sitio a un lado");
        let mut job = job(&[true; 6]);
        job.scenes.iter_mut().for_each(|s| s.picture.as_mut().unwrap().kind = Kind::Archive);
        assert!(texts(&run(&job), "hook")[0]["low"] == true, "un retrato en el que no se detecta la cara");
    }

    fn film(id: &str, seconds: f32, size: (u32, u32), kind: Kind) -> Picture {
        let clip = Clip { path: PathBuf::from("x.h264"), frames: (seconds * 24.0) as u32, fps: 24.0, tag: if kind == Kind::Archive { "Caracas, 1929".into() } else { String::new() } };
        Picture { id: id.into(), size, kind, clip: Some(clip), ..job(&[true]).scenes[0].picture.clone().unwrap() }
    }

    #[test]
    fn a_video_plays_on_instead_of_starting_again() {
        let mut job = job(&[true; 6]);
        job.scenes[3].picture = Some(film("4", 12.0, (1080, 1920), Kind::Stock));
        let score = run(&job);
        let shots: Vec<_> = score.shots.iter().filter(|s| s.scene == 3 && s.photo.as_deref() == Some("4") && s.soft == 0.0).collect();
        assert!(shots.len() > 1 && shots.windows(2).all(|w| (w[1].skip - w[0].skip - (w[0].b - w[0].a)).abs() < 0.05), "{:?}", shots.iter().map(|s| (s.a, s.b, s.skip)).collect::<Vec<_>>());
        assert!(score.json["photos"]["4"]["clip"]["frames"].is_number());
    }

    #[test]
    fn a_short_video_gives_its_turn_to_the_photo() {
        let mut job = job(&[true; 6]);
        job.more.push((3, film("4v", 3.2, (640, 480), Kind::Archive)));
        let score = run(&job);
        let shots: Vec<_> = score.shots.iter().filter(|s| s.scene == 3 && s.photo.as_deref() == Some("4v")).collect();
        assert_eq!(shots.len(), 1, "se ve una vez y no vuelve a empezar");
        assert_eq!((shots[0].kind, shots[0].tilt), ("print", 0.0), "una película antigua no se amplía a pantalla completa");
        assert!(shots[0].skip + shots[0].b - shots[0].a <= 3.2);
    }

    #[test]
    fn each_video_says_what_it_is() {
        let mut job = job(&[true; 6]);
        job.more.push((2, film("3v", 9.0, (640, 480), Kind::Archive)));
        job.more.push((4, film("5v", 9.0, (1080, 1920), Kind::Stock)));
        let score = run(&job);
        let label = texts(&score, "place").into_iter().find(|p| p["text"] == "Caracas" && p["note"] == "1929").expect("dice de dónde y de cuándo es");
        let shot = score.shots.iter().find(|s| s.photo.as_deref() == Some("3v")).unwrap();
        assert!(label["a"].as_f64().unwrap() as f32 >= shot.a && label["b"].as_f64().unwrap() as f32 <= shot.b + 0.01, "solo mientras se ve");
        assert!(texts(&score, "notice").iter().any(|n| n["text"] == "Imagen ilustrativa"));
    }

    #[test]
    fn a_real_video_goes_before_a_made_up_picture() {
        let mut job = job(&[true; 6]);
        job.scenes[3].picture.as_mut().unwrap().kind = Kind::Ai;
        job.more.push((3, film("4v", 9.0, (640, 480), Kind::Archive)));
        assert_eq!(seen_in(&run(&job), 3)[0], "4v");
        job.scenes[3].picture.as_mut().unwrap().kind = Kind::Archive;
        assert_eq!(seen_in(&run(&job), 3)[0], "4");
    }

    #[test]
    fn a_label_does_not_stay_over_the_next_photo() {
        let mut job = job(&[true; 6]);
        with_more(&mut job, 3, "b");
        let score = run(&job);
        let swap = score.shots.iter().find(|s| s.photo.as_deref() == Some("4b")).unwrap().a;
        let scene = &job.scenes[3];
        for x in texts(&score, "place").iter().filter(|x| (scene.a..scene.b).contains(&(x["a"].as_f64().unwrap() as f32))) {
            assert!(x["b"].as_f64().unwrap() as f32 <= swap + 0.01, "{x}");
        }
    }

    #[test]
    fn a_verdict_with_its_own_photos_does_not_need_big_letters() {
        let parts = [
            ("inicio", "Una de estas tres cosas es mentira."),
            ("pregunta 1", "¿Aparece hasta 260 noches al año?"),
            ("veredicto 1", "Verdad. Hasta 260 noches sobre el lago cada año que pasa."),
            ("final", "Sigue ahí cada noche. ¿Cuál te creíste?"),
        ];
        let mut job = game("mito", &parts);
        job.scenes[2].picture = Some(Picture { id: "3b".into(), ..job.scenes[2].picture.clone().unwrap() });
        let score = run(&job);
        let seen = seen_in(&score, 2);
        assert!(seen[0] == "2" && seen.len() > 1 && seen[1..].iter().all(|p| p == "3b"), "primero descubre la foto de la pregunta y después enseña la suya: {seen:?}");
        assert!(texts(&score, "words").iter().all(|w| w["b"].as_f64().unwrap() as f32 <= job.scenes[2].a + 0.5 || w["a"].as_f64().unwrap() as f32 >= job.scenes[3].a));
    }

    #[test]
    fn what_comes_later_is_not_shown_in_the_opening() {
        let mut job = game(
            "quien",
            &[("pista 1", "Construí un motor de veinte piezas."), ("respuesta", "Soy Luis Zambrano, inventor sin estudios."), ("final", "Tenía un taller en Tovar. ¿Con qué pista lo supiste?")],
        );
        with_more(&mut job, 1, "b");
        let score = run(&job);
        assert!(score.shots.iter().filter(|s| s.a < job.scenes[1].a - 0.01).all(|s| s.photo.as_deref() != Some("2b")));
    }

    #[test]
    fn a_story_has_no_game_labels() {
        assert!(texts(&check(&[true; 8]), "tag").is_empty());
    }

    fn check(pictures: &[bool]) -> Score {
        run(&job(pictures))
    }

    fn run(job: &Job) -> Score {
        let score = direct(job, &looks(job), &HashMap::new(), |p| p.display().to_string());
        assert_eq!(score.shots[0].a, 0.0);
        assert!((score.shots.last().unwrap().b - job.duration()).abs() < 1e-3);
        for pair in score.shots.windows(2) {
            assert!((pair[0].b - pair[1].a).abs() < 1e-4, "hueco entre planos");
            assert!(pair[0].b > pair[0].a);
        }
        score
    }

    #[test]
    fn a_shot_never_drags() {
        let score = check(&[true; 8]);
        assert!(score.shots.iter().all(|s| s.b - s.a < 5.0), "hay un plano de más de 5 s");
        assert!(score.shots.len() >= 16);
    }

    #[test]
    fn missing_pictures_never_stop_the_video() {
        for pictures in [vec![false; 6], vec![true, false, false, false, true, false], vec![false, true, true, false, true, true]] {
            let score = check(&pictures);
            let used: Vec<_> = score.shots.iter().filter(|s| s.soft == 0.0).filter_map(|s| s.photo.clone()).collect();
            assert!(used.iter().all(|id| pictures[id.parse::<usize>().unwrap() - 1]), "enseña nítida una foto no aprobada");
        }
    }

    #[test]
    fn the_last_frame_is_the_first() {
        for pictures in [vec![true; 5], vec![true; 9], vec![false, true, true, false, true]] {
            let score = check(&pictures);
            let (first, last) = (&score.shots[0], score.shots.last().unwrap());
            assert_eq!((&first.photo, first.kind, first.soft, first.light), (&last.photo, last.kind, last.soft, last.light));
            assert_eq!((first.cam.zoom, first.cam.x, first.cam.from, first.back, last.back), (last.cam.zoom, last.cam.x, last.cam.from, false, true));
            assert!(last.b - last.a >= 1.4, "la vuelta dura {}", last.b - last.a);
            let hooks = texts(&score, "hook");
            assert_eq!((hooks.len(), &hooks[1]["loop"], &hooks[1]["words"]), (2, &json!(true), &hooks[0]["words"]));
            assert!((hooks[1]["b"].as_f64().unwrap() as f32 - last.b).abs() < 0.01);
            assert!(score.cues.iter().any(|c| c.kind == "riser" && (c.t - last.b).abs() < 0.01));
        }
    }

    #[test]
    fn the_question_is_not_a_farewell_card() {
        let score = check(&[true; 5]);
        assert!(texts(&score, "words").is_empty());
        let read: Vec<String> = score.json["captions"].as_array().unwrap().iter().flat_map(|c| c["words"].as_array().unwrap().clone()).map(|w| w["t"].as_str().unwrap().into()).collect();
        assert!(read.join(" ").ends_with("¿Qué habrías hecho tú?"), "se lee como el resto");
        assert!(score.shots.iter().all(|s| s.soft == 0.0));
    }

    #[test]
    fn the_user_chooses_what_opens_the_video() {
        let mut job = job(&[true; 6]);
        let heroes: Vec<String> = serde_json::from_value(run(&job).json["heroes"].clone()).unwrap();
        assert_eq!(run(&job).shots[0].photo.as_ref(), heroes.first());
        assert!(heroes.len() >= 3 && heroes.iter().collect::<std::collections::HashSet<_>>().len() == heroes.len());
        job.opening = Some(heroes[2].clone());
        let score = run(&job);
        assert_eq!((score.shots[0].photo.as_ref(), score.shots.last().unwrap().photo.as_ref()), (Some(&heroes[2]), Some(&heroes[2])));
        job.opening = Some("99".into());
        assert_eq!(run(&job).shots[0].photo.as_ref(), heroes.first(), "una foto que ya no está no rompe nada");
    }

    #[test]
    fn nobody_else_opens_the_story() {
        let mut job = job(&[true; 6]);
        let other = |article: &str, own| Picture {
            id: String::new(),
            path: PathBuf::from("x.png"),
            size: (1600, 2400),
            kind: Kind::Archive,
            title: String::new(),
            label: String::new(),
            article: article.into(),
            description: String::new(),
            impact: 10,
            own,
            year: None,
            clip: None,
        };
        job.scenes[2].picture = Some(Picture { id: "3".into(), ..other("Marcos Pérez Jiménez", false) });
        job.scenes[3].picture = Some(Picture { id: "4".into(), ..other("Universidad de Chicago", false) });
        let score = direct(&job, &looks(&job), &HashMap::new(), |p| p.display().to_string());
        let opening: Vec<_> = score.shots.iter().filter(|s| s.scene == 0).filter_map(|s| s.photo.clone()).collect();
        assert!(opening.contains(&"4".to_string()) && !opening.contains(&"3".to_string()), "{opening:?}");
    }

    #[test]
    fn a_portrait_never_loses_its_head() {
        for tall in [true, false] {
            let mut job = job(&[true; 12]);
            job.tall = tall;
            for scene in &mut job.scenes {
                scene.picture = Some(Picture {
                    id: "1".into(),
                    path: PathBuf::from("x.png"),
                    size: (2000, 2500),
                    kind: Kind::Archive,
                    title: String::new(),
                    label: String::new(),
                    article: String::new(),
                    description: String::new(),
                    impact: 5,
                    own: true,
                    year: None,
                    clip: None,
                });
            }
            let mut looks = looks(&job);
            let face = [0.36, 0.16, 0.26, 0.21];
            for look in looks.values_mut() {
                look.faces = vec![face];
                look.focus = vec![[face[0] + face[2] / 2.0, face[1] + face[3] * 0.55], [0.4, 0.8], [0.7, 0.7]];
            }
            let score = direct(&job, &looks, &HashMap::new(), |p| p.display().to_string());
            let (s, mut seen) = (shown(job.scenes[0].picture.as_ref().unwrap(), tall), 0);
            for shot in score.shots.iter().filter(|s| s.kind == "photo" && s.soft == 0.0) {
                for (k, foc) in [shot.cam.from, shot.cam.to].into_iter().enumerate() {
                    let half = [0, 1].map(|i| (s[i] / shot.cam.zoom[k] / 2.0 + [shot.cam.x[k], shot.cam.y[k]][i].abs() * s[i] * 0.5).min(0.5));
                    let at = [0, 1].map(|i| foc[i].clamp(half[i], 1.0 - half[i]));
                    assert!(at[1] - half[1] <= face[1] + 0.03 && at[1] + half[1] >= face[1] + face[3] - 0.03, "corta la cara: {:?}", shot.cam);
                    assert!(at[0] - half[0] <= face[0] + 0.03 && at[0] + half[0] >= face[0] + face[2] - 0.03, "se sale por un lado: {:?}", shot.cam);
                    seen += 1;
                }
            }
            assert!(seen > 10);
        }
    }

    #[test]
    fn roles_say_as_much_as_fits() {
        assert_eq!(role("Lope de Vega, sacerdote, poeta y dramaturgo español [Lope]", "Lope de Vega"), "Sacerdote, poeta y dramaturgo español");
        assert_eq!(role("Francis Drake, corsario, comerciante de esclavos, político y vicealmirante inglés", "Francis Drake"), "Corsario, comerciante de esclavos");
        assert_eq!(role("Lago de Maracaibo", "Otro"), "");
    }

    #[test]
    fn two_people_are_never_shown_as_one() {
        let mut job = job(&[true; 4]);
        job.scenes[1].picture = Some(Picture {
            id: "2".into(),
            path: PathBuf::from("x.png"),
            size: (2400, 2400),
            kind: Kind::Archive,
            title: String::new(),
            label: String::new(),
            article: String::new(),
            description: String::new(),
            impact: 5,
            own: true,
            year: None,
            clip: None,
        });
        let mut looks = looks(&job);
        looks.get_mut(&1).unwrap().faces = vec![[0.2, 0.1, 0.2, 0.2], [0.6, 0.1, 0.2, 0.2]];
        let score = direct(&job, &looks, &HashMap::new(), |p| p.display().to_string());
        let shots: Vec<_> = score.shots.iter().filter(|s| s.photo.as_deref() == Some("2") && s.soft == 0.0).collect();
        assert!(!shots.is_empty() && shots.iter().all(|s| s.kind == "print" && s.cam.entire && s.cam.zoom[1] < 1.01));
    }

    #[test]
    fn labels_never_contradict_the_photograph() {
        let archive = |title: &str, year| Picture {
            id: String::new(),
            path: PathBuf::new(),
            size: (1600, 2400),
            kind: Kind::Archive,
            title: title.into(),
            label: String::new(),
            article: String::new(),
            description: String::new(),
            impact: 5,
            own: false,
            year,
            clip: None,
        };
        let pantheon = archive("Panteon Nacional Venezuela", Some(2010));
        assert!(!pantheon.is_of("Maracaibo") && !pantheon.is_from(1999));
        let old = archive("Bailadores hacia 1930", Some(1931));
        assert!(old.is_of("Bailadores") && old.is_from(1933) && !archive("Sin fecha", None).is_from(1933));
    }

    #[test]
    fn pictures_made_with_ai_are_disclosed() {
        let score = check(&[true; 4]);
        let notices: Vec<_> = score.json["texts"].as_array().unwrap().iter().filter(|t| t["type"] == "notice").collect();
        let shown: f64 = notices.iter().map(|n| n["b"].as_f64().unwrap() - n["a"].as_f64().unwrap()).sum();
        let sharp: f32 = score.shots.iter().filter(|s| s.soft == 0.0).map(|s| s.b - s.a).sum();
        assert!((shown - sharp as f64).abs() < 0.01);
    }

    #[test]
    fn figures_are_read_from_the_script() {
        assert_eq!(figure("6.000 ejemplares"), Some((6000.0, "".into(), "".into(), "ejemplares".into(), true)));
        assert!(!figure("9 días").unwrap().4, "una cifra corta se escribe, no se cuenta");
        assert_eq!(figure("4.º grado"), Some((4.0, "".into(), ".º".into(), "grado".into(), false)));
        assert_eq!(figure("1984"), None);
        assert_eq!(figure("sin cifras"), None);
    }
}
