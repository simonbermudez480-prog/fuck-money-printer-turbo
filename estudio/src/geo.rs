//! Lugares del guion en el mapa: coordenadas de Wikipedia, satélite de la NASA y contornos de Natural Earth.
use std::collections::HashMap;
use std::f64::consts::PI;
use std::path::PathBuf;
use std::time::Instant;

use image::imageops::{FilterType, resize};
use image::{Rgb, RgbImage};
use serde::{Deserialize, Serialize};
use serde_json::Value;

use crate::util::{Res, download, fetch, fold, parallel, read_json, work_dir, write_atomic, write_json};

/// Último nivel de Blue Marble; de ahí en adelante, Landsat a 30 m por píxel.
pub const MARINE: u32 = 8;
const DEEPEST: u32 = 12;
const TILE: i64 = 256;
const GIBS: &str = "https://gibs.earthdata.nasa.gov/wmts/epsg3857/best";

#[derive(Clone, Debug, Serialize, Deserialize, PartialEq)]
pub struct Spot {
    pub name: String,
    pub country: String,
    pub lat: f64,
    pub lon: f64,
    pub zoom: f64,
}

impl Spot {
    /// Posición en el mundo de Mercator, entre 0 y 1.
    pub fn world(&self) -> [f64; 2] {
        mercator(self.lon, self.lat)
    }
    pub fn km(&self, other: &Spot) -> f64 {
        let (a, b) = (self.lat.to_radians(), other.lat.to_radians());
        let h = ((b - a) / 2.0).sin().powi(2) + a.cos() * b.cos() * ((other.lon - self.lon).to_radians() / 2.0).sin().powi(2);
        12742.0 * h.sqrt().asin()
    }
}

fn mercator(lon: f64, lat: f64) -> [f64; 2] {
    let y = (lat.clamp(-84.0, 84.0).to_radians().tan()).asinh();
    [(lon + 180.0) / 360.0, (1.0 - y / PI) / 2.0]
}

fn cache() -> PathBuf {
    work_dir().join("mapas")
}

fn encode(text: &str) -> String {
    text.bytes().map(|b| if b.is_ascii_alphanumeric() { (b as char).to_string() } else { format!("%{b:02X}") }).collect()
}

fn parts(place: &str) -> Vec<&str> {
    place.split(',').map(str::trim).filter(|p| !p.is_empty()).collect()
}

/// Títulos con los que Wikipedia puede llamar al lugar: «Mérida» a secas es una página de desambiguación.
fn titles(place: &str) -> Vec<String> {
    let parts = parts(place);
    let Some(name) = parts.first() else { return Vec::new() };
    let mut all = vec![name.to_string()];
    all.extend(parts[1..].iter().rev().map(|p| format!("{name} ({p})")));
    all
}

/// Primeras letras: «venezolano» y «Venezuela» comparten la raíz.
fn root_of(word: &str) -> String {
    fold(word).chars().take(5).collect()
}

/// De las páginas encontradas, la que está donde dice el guion. Sin confirmación del país no hay mapa: mejor eso que uno equivocado.
fn choose(place: &str, context: &str, pages: &HashMap<String, Value>) -> Option<Spot> {
    let parts = parts(place);
    let hints: Vec<String> = parts[1..].iter().map(|p| root_of(p.trim_start_matches("Estado ").trim_start_matches("estado "))).collect();
    let context = fold(context);
    let found = titles(place).into_iter().find_map(|title| {
        let page = pages.get(&title)?;
        let at = page["coordinates"].get(0)?;
        let about = page["description"].as_str().unwrap_or("");
        let plain = fold(about);
        let confirmed = match hints.last() {
            Some(country) => plain.contains(country) || hints.iter().any(|h| h.len() > 4 && plain.contains(h)),
            // Guiones antiguos: solo el nombre. Algún nombre propio de la descripción tiene que salir en el relato.
            None => {
                about.split(|c: char| !c.is_alphanumeric()).filter(|w| w.starts_with(char::is_uppercase) && w.chars().count() > 4 && fold(w) != fold(parts[0])).any(|w| context.contains(&root_of(w)))
            }
        };
        let earth = at["globe"].as_str().is_none_or(|g| g == "earth");
        (confirmed && earth).then(|| (at["lat"].as_f64(), at["lon"].as_f64(), about.to_string()))
    })?;
    let (lat, lon, about) = (found.0?, found.1?, found.2);
    // El guion a veces lo escribe en inglés; la descripción, nunca.
    let written = about.rsplit(", ").next().filter(|c| c.starts_with(char::is_uppercase) && c.split(' ').count() < 3);
    let country = written.or(parts[1..].last().copied()).unwrap_or("").to_string();
    Some(Spot { name: parts[0].to_string(), country, lat, lon, zoom: zoom_for(&fold(&about)) })
}

fn zoom_for(about: &str) -> f64 {
    let starts = |list: &[&str]| list.iter().any(|w| about.starts_with(w));
    if starts(&["estado ", "provincia", "region", "departamento", "comunidad autonoma", "isla", "archipielago", "peninsula"]) {
        7.6
    } else if starts(&["lago", "golfo", "mar ", "rio ", "desierto", "cordillera", "cuenca", "oceano", "selva", "bahia"]) {
        7.2 // un lago visto de cerca es solo agua
    } else if about.starts_with("capital") || about.contains("mas poblada") || about.contains("mas grande") {
        10.2
    } else {
        11.2
    }
}

/// Sitúa todos los lugares del guion con una sola petición. Lo encontrado se guarda; un corte de red, no.
pub fn locate(places: &[String], context: &str) -> HashMap<String, Spot> {
    let path = cache().join("lugares.json");
    let mut book: HashMap<String, Option<Spot>> = serde_json::from_value(read_json(&path)).unwrap_or_default();
    let missing: Vec<&String> = places.iter().filter(|p| !book.contains_key(*p)).collect();
    if !missing.is_empty() {
        let mut wanted: Vec<String> = missing.iter().flat_map(|p| titles(p)).collect();
        wanted.sort();
        wanted.dedup();
        match look_up(&wanted) {
            Ok(pages) => {
                for place in missing {
                    book.insert(place.clone(), choose(place, context, &pages));
                }
                let _ = write_json(&path, &serde_json::to_value(&book).unwrap_or_default());
            }
            Err(e) => eprintln!("Sin mapas: {e}"),
        }
    }
    places.iter().filter_map(|p| Some((p.clone(), book.get(p)?.clone()?))).collect()
}

fn look_up(titles: &[String]) -> Res<HashMap<String, Value>> {
    let mut all = HashMap::new();
    for batch in titles.chunks(50) {
        let url = format!(
            "https://es.wikipedia.org/w/api.php?action=query&format=json&formatversion=2&redirects=1&prop=coordinates%7Cdescription&coprop=globe&colimit=500&titles={}",
            batch.iter().map(|t| encode(t)).collect::<Vec<_>>().join("%7C")
        );
        let data: Value = serde_json::from_slice(&fetch(&url, 12, &[0, 2000, 6000])?)?;
        let query = &data["query"];
        let list = |key: &str| query[key].as_array().into_iter().flatten();
        let pages: HashMap<&str, &Value> = list("pages").filter_map(|p| Some((p["title"].as_str()?, p))).collect();
        let moved: HashMap<&str, &str> = list("normalized").chain(list("redirects")).filter_map(|m| Some((m["from"].as_str()?, m["to"].as_str()?))).collect();
        for title in batch {
            let mut name = title.as_str();
            for _ in 0..3 {
                name = moved.get(name).copied().unwrap_or(name);
            }
            if let Some(page) = pages.get(name) {
                all.insert(title.clone(), (*page).clone());
            }
        }
    }
    Ok(all)
}

type Ring = Vec<[f64; 2]>;

/// Grados hasta el país más cercano: cero si el punto está dentro. Una ciudad costera puede caer justo fuera del contorno.
fn distance(rings: &[Ring], [x, y]: [f64; 2]) -> f64 {
    let inside = |ring: &Ring| {
        let mut odd = false;
        for (a, b) in ring.iter().zip(ring.iter().cycle().skip(1)) {
            if (a[1] > y) != (b[1] > y) && x < (b[0] - a[0]) * (y - a[1]) / (b[1] - a[1]) + a[0] {
                odd = !odd;
            }
        }
        odd
    };
    if rings.iter().any(inside) {
        return 0.0;
    }
    rings.iter().flatten().map(|p| (p[0] - x).hypot(p[1] - y)).fold(f64::INFINITY, f64::min)
}

/// Contorno del país donde está el lugar, en coordenadas relativas al destino, listo para dibujar a cualquier zoom.
pub fn outline(spot: &Spot) -> Vec<Ring> {
    trace(spot).unwrap_or_default()
}

fn trace(spot: &Spot) -> Res<Vec<Ring>> {
    let path = cache().join("paises.json");
    if !path.is_file() {
        write_atomic(&path, &download("https://cdn.jsdelivr.net/npm/world-atlas@2.0.2/countries-50m.json")?)?;
    }
    let atlas = read_json(&path);
    let shapes = atlas["objects"]["countries"]["geometries"].as_array().ok_or("Atlas ilegible")?;
    let pair = |v: &Value| [v[0].as_f64().unwrap_or(0.0), v[1].as_f64().unwrap_or(0.0)];
    let (scale, shift) = (pair(&atlas["transform"]["scale"]), pair(&atlas["transform"]["translate"]));
    let arc = |i: i64| -> Ring {
        let (mut x, mut y) = (0.0, 0.0);
        let points = atlas["arcs"][(if i < 0 { !i } else { i }) as usize].as_array();
        let mut line: Ring = points
            .into_iter()
            .flatten()
            .map(|p| {
                let d = pair(p);
                x += d[0];
                y += d[1];
                [x * scale[0] + shift[0], y * scale[1] + shift[1]]
            })
            .collect();
        if i < 0 {
            line.reverse();
        }
        line
    };
    let rings = |shape: &Value| -> Vec<Ring> {
        let outer: Vec<&Value> = match shape["type"].as_str() {
            Some("Polygon") => shape["arcs"].as_array().into_iter().flatten().take(1).collect(),
            _ => shape["arcs"].as_array().into_iter().flatten().filter_map(|p| p.get(0)).collect(),
        };
        outer.into_iter().map(|ring| ring.as_array().into_iter().flatten().filter_map(Value::as_i64).flat_map(arc).collect()).collect()
    };
    let mut best: (f64, Vec<Ring>) = (0.6, Vec::new());
    for shape in shapes {
        let found = rings(shape);
        let d = distance(&found, [spot.lon, spot.lat]);
        if d < best.0 {
            best = (d, found);
        }
        if d == 0.0 {
            break;
        }
    }
    let centre = spot.world();
    let short = |v: f64| (v * 1e7).round() / 1e7;
    let place = |p: [f64; 2]| {
        let w = mercator(p[0], p[1]);
        [short(w[0] - centre[0]), short(w[1] - centre[1])]
    };
    let mut lines: Vec<Ring> = best.1.into_iter().filter(|r| r.len() > 8).map(|r| r.into_iter().map(place).collect()).collect();
    lines.sort_by_key(|l| std::cmp::Reverse(l.len()));
    lines.truncate(6);
    Ok(lines)
}

/// Láminas de satélite centradas en el destino, una por nivel. Se guardan para siempre: otro video del mismo lugar no baja nada.
/// Pasado `limit` se renuncia al mapa: es un adorno, y la NASA a veces responde muy despacio. Lo ya bajado se conserva.
pub fn sheets(spot: &Spot, from: u32, to: u32, tall: bool, limit: Instant) -> Res<Vec<PathBuf>> {
    let (across, down): (i64, i64) = if tall { (5, 9) } else { (9, 5) };
    let folder = cache().join(format!("{:.3}_{:.3}_{}", spot.lat, spot.lon, if tall { "v" } else { "h" }));
    let world = spot.world();
    let mut paths = Vec::new();
    let mut previous: Option<RgbImage> = None;
    for level in from..=to.min(DEEPEST) {
        let path = folder.join(format!("z{level:02}.jpg"));
        paths.push(path.clone());
        if path.is_file() {
            previous = None;
            continue;
        }
        let (w, h) = (across * TILE, down * TILE);
        let size = (1i64 << level) as f64;
        let (x0, y0) = ((world[0] * size * TILE as f64) as i64 - w / 2, (world[1] * size * TILE as f64) as i64 - h / 2);
        let cells: Vec<(i64, i64)> = (y0.div_euclid(TILE)..=(y0 + h - 1).div_euclid(TILE)).flat_map(|y| (x0.div_euclid(TILE)..=(x0 + w - 1).div_euclid(TILE)).map(move |x| (x, y))).collect();
        let count = 1i64 << level;
        let tiles = parallel(&cells, 12, |&(x, y)| {
            if y < 0 || y >= count || Instant::now() > limit {
                return None;
            }
            let x = x.rem_euclid(count);
            let url = if level <= MARINE {
                format!("{GIBS}/BlueMarble_ShadedRelief_Bathymetry/default/GoogleMapsCompatible_Level8/{level}/{y}/{x}.jpeg")
            } else {
                format!("{GIBS}/Landsat_WELD_CorrectedReflectance_TrueColor_Global_Annual/default/2000-12-01/GoogleMapsCompatible_Level12/{level}/{y}/{x}.jpg")
            };
            image::load_from_memory(&fetch(&url, 12, &[0, 300]).ok()?).ok().map(|i| i.to_rgb8())
        });
        if Instant::now() > limit {
            return Err("la NASA tarda demasiado en responder".into());
        }
        if tiles.iter().all(Option::is_none) {
            return Err("La NASA no entregó las imágenes de satélite.".into());
        }
        // Debajo, el nivel anterior ampliado: Landsat no tiene mar ni cubre todos los huecos.
        let base = previous.take().or_else(|| image::open(folder.join(format!("z{:02}.jpg", level.saturating_sub(1)))).ok().map(|i| i.to_rgb8()));
        let mut sheet = match base {
            Some(b) => {
                let (bw, bh) = b.dimensions();
                resize(&image::imageops::crop_imm(&b, bw / 4, bh / 4, bw / 2, bh / 2).to_image(), w as u32, h as u32, FilterType::Triangle)
            }
            None => RgbImage::from_pixel(w as u32, h as u32, Rgb([8, 14, 30])),
        };
        for ((tx, ty), tile) in cells.iter().zip(&tiles) {
            let Some(tile) = tile else { continue };
            let (ox, oy) = (tx * TILE - x0, ty * TILE - y0);
            for (x, y, p) in tile.enumerate_pixels() {
                let (px, py) = (ox + x as i64, oy + y as i64);
                if px >= 0 && py >= 0 && px < w && py < h && p[0] as u16 + p[1] as u16 + p[2] as u16 > 14 {
                    sheet.put_pixel(px as u32, py as u32, *p);
                }
            }
        }
        let mut jpeg = Vec::new();
        image::codecs::jpeg::JpegEncoder::new_with_quality(&mut jpeg, 88).encode_image(&sheet)?;
        write_atomic(&path, &jpeg)?;
        previous = Some(sheet);
    }
    Ok(paths)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn mercator_matches_the_tile_grid() {
        // Bailadores cae en la tesela 12/1235/1953 del esquema estándar de Web Mercator.
        let [x, y] = mercator(-71.8272, 8.2542);
        assert_eq!(((x * 4096.0) as i64, (y * 4096.0) as i64), (1230, 1953));
        assert_eq!(mercator(0.0, 0.0), [0.5, 0.5]);
    }

    #[test]
    fn distance_in_kilometres() {
        let at = |lat, lon| Spot { name: String::new(), country: String::new(), lat, lon, zoom: 0.0 };
        assert!((at(10.49, -66.88).km(&at(8.59, -71.14)) - 511.0).abs() < 15.0); // Caracas - Mérida
    }

    fn page(about: &str, lat: f64, lon: f64) -> Value {
        serde_json::json!({"description": about, "coordinates": [{"lat": lat, "lon": lon, "globe": "earth"}]})
    }

    #[test]
    fn a_place_needs_its_country_confirmed() {
        let pages = HashMap::from([
            ("Mérida".to_string(), serde_json::json!({"description": "página de desambiguación de Wikimedia"})),
            ("Mérida (Venezuela)".to_string(), page("capital del estado Mérida, Venezuela", 8.57, -71.18)),
            ("Córdoba".to_string(), page("ciudad de España", 37.88, -4.77)),
            ("Lago de Maracaibo".to_string(), page("lago de Venezuela", 9.8, -71.5)),
        ]);
        let spot = choose("Mérida, Venezuela", "", &pages).unwrap();
        assert_eq!((spot.lat, spot.country.as_str(), spot.zoom), (8.57, "Venezuela", 10.2));
        assert!(choose("Córdoba, Argentina", "", &pages).is_none(), "la de España no vale");
        assert_eq!(choose("Lago de Maracaibo", "una historia venezolana", &pages).unwrap().zoom, 7.2);
        assert!(choose("Lago de Maracaibo", "una historia sueca", &pages).is_none());
        let houston = HashMap::from([("Houston".to_string(), page("ciudad del estado de Texas, Estados Unidos", 29.76, -95.38))]);
        assert_eq!(choose("Houston, Texas, United States", "", &houston).unwrap().country, "Estados Unidos");
    }

    #[test]
    fn a_point_is_inside_its_country_or_near_the_coast() {
        let square: Ring = vec![[0.0, 0.0], [10.0, 0.0], [10.0, 10.0], [0.0, 10.0]];
        assert_eq!(distance(&[square.clone()], [5.0, 5.0]), 0.0);
        assert!((distance(&[square], [10.0, 10.3]) - 0.3).abs() < 1e-9);
    }
}
