//! Lectura local de cada foto: profundidad, caras y puntos de interés. Nada sale del equipo.
use std::collections::HashMap;
use std::fs;
use std::path::{Path, PathBuf};
use std::sync::{Mutex, OnceLock};

use image::imageops::{FilterType, resize};
use image::{GrayImage, Luma};
use rten::Model;
use rten_tensor::prelude::*;
use rten_tensor::{NdTensor, Tensor};
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};

use crate::job::Job;
use crate::util::{Res, command, download, hex, read_json, root, stamp, work_dir, write_atomic};

/// Depth Anything V2 Small (Apache 2.0), cuantizado. 27 MB, una sola descarga.
const MODEL: &str = "https://huggingface.co/onnx-community/depth-anything-v2-small/resolve/main/onnx/model_int8.onnx";
const MODEL_BYTES: usize = 27_258_801;

/// Lo que el director necesita saber de una foto. Coordenadas en fracciones, de arriba abajo.
#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct Look {
    pub depth: PathBuf,
    pub focus: Vec<[f32; 2]>, // de más a menos interés
    pub faces: Vec<[f32; 4]>,
    pub pivot: f32,     // profundidad del primer punto de interés
    pub far: f32,       // profundidad del fondo
    pub open: f32,      // parte de la imagen que es lejanía
    pub relief: f32,    // cuánto volumen hay: una pintura plana da casi cero
    pub grid: Vec<f32>, // profundidad en 18 x 32, para saber qué taparía un rótulo
    pub luma: f32,
}

pub const GRID: (usize, usize) = (18, 32);

fn model() -> Res<&'static Model> {
    static MODEL_CELL: OnceLock<Model> = OnceLock::new();
    static LOADING: Mutex<()> = Mutex::new(());
    let _guard = LOADING.lock().unwrap_or_else(|e| e.into_inner());
    if let Some(m) = MODEL_CELL.get() {
        return Ok(m);
    }
    let path = work_dir().join("modelos/depth_anything_v2_small_int8.onnx");
    if !path.metadata().is_ok_and(|m| m.len() as usize == MODEL_BYTES) {
        eprintln!("Descargando el modelo de profundidad (27 MB, solo la primera vez)...");
        let bytes = download(MODEL)?;
        if bytes.len() != MODEL_BYTES {
            return Err("La descarga del modelo de profundidad llegó incompleta.".into());
        }
        write_atomic(&path, &bytes)?;
    }
    let loaded = Model::load_file(&path).map_err(|e| format!("Modelo de profundidad ilegible: {e}"))?;
    Ok(MODEL_CELL.get_or_init(|| loaded))
}

fn infer(photo: &image::RgbImage) -> Res<GrayImage> {
    let (w, h) = photo.dimensions();
    let k = 294.0 / w.min(h) as f32;
    let snap = |v: u32| (((v as f32 * k) / 14.0).round() as u32).clamp(14, 40) * 14;
    let (iw, ih) = (snap(w), snap(h));
    let small = resize(photo, iw, ih, FilterType::CatmullRom);
    let mut data = vec![0f32; (3 * iw * ih) as usize];
    let (mean, dev) = ([0.485, 0.456, 0.406], [0.229, 0.224, 0.225]);
    for (i, px) in small.pixels().enumerate() {
        for c in 0..3 {
            data[c * (iw * ih) as usize + i] = (px[c] as f32 / 255.0 - mean[c]) / dev[c];
        }
    }
    let input = NdTensor::from_data([1, 3, ih as usize, iw as usize], data);
    let out: Tensor<f32> = model()?.run_one(input.into(), None).map_err(|e| format!("Fallo al medir la profundidad: {e}"))?.try_into().map_err(|_| "El modelo devolvió otro formato")?;
    let values = out.to_vec();
    let (oh, ow) = (out.size(out.ndim() - 2), out.size(out.ndim() - 1));
    let mut sorted = values.clone();
    sorted.sort_by(f32::total_cmp);
    let (lo, hi) = (sorted[sorted.len() / 100], sorted[sorted.len() - 1 - sorted.len() / 200]);
    let span = (hi - lo).max(1e-5);
    Ok(GrayImage::from_fn(ow as u32, oh as u32, |x, y| Luma([(((values[y as usize * ow + x as usize] - lo) / span).clamp(0.0, 1.0) * 255.0) as u8])))
}

/// Ensancha un poco lo cercano: así el borde de la figura no arrastra trozos de fondo al moverse.
fn swell(map: &GrayImage) -> GrayImage {
    let (w, h) = map.dimensions();
    let grown = GrayImage::from_fn(w, h, |x, y| {
        let mut top = 0;
        for dy in -2i32..=2 {
            for dx in -2i32..=2 {
                top = top.max(map.get_pixel((x as i32 + dx).clamp(0, w as i32 - 1) as u32, (y as i32 + dy).clamp(0, h as i32 - 1) as u32)[0]);
            }
        }
        Luma([top])
    });
    image::imageops::blur(&resize(&grown, w * 2, h * 2, FilterType::CatmullRom), 2.6)
}

/// Celdas con más detalle cercano. Dos puntos separados dan dos encuadres distintos de la misma foto.
fn interest(photo: &image::RgbImage, map: &GrayImage, faces: &[[f32; 4]]) -> Vec<[f32; 2]> {
    let mut found: Vec<[f32; 2]> = Vec::new();
    let mut faces = faces.to_vec();
    faces.sort_by(|a, b| (b[2] * b[3]).total_cmp(&(a[2] * a[3])));
    found.extend(faces.iter().take(2).map(|f| [f[0] + f[2] / 2.0, f[1] + f[3] * 0.55]));
    let (gw, gh) = (72u32, 128u32);
    let gray = image::imageops::grayscale(&resize(photo, gw, gh, FilterType::Triangle));
    let near = resize(map, gw, gh, FilterType::Triangle);
    let edge = |x: u32, y: u32| {
        let p = |dx: i32, dy: i32| gray.get_pixel((x as i32 + dx).clamp(0, gw as i32 - 1) as u32, (y as i32 + dy).clamp(0, gh as i32 - 1) as u32)[0] as f32;
        (p(1, 0) - p(-1, 0)).abs() + (p(0, 1) - p(0, -1)).abs()
    };
    let score: Vec<f32> = (0..gh)
        .flat_map(|y| (0..gw).map(move |x| (x, y)))
        .map(|(x, y)| {
            let (u, v) = (x as f32 / gw as f32 - 0.5, y as f32 / gh as f32 - 0.46);
            let d = near.get_pixel(x, y)[0] as f32 / 255.0;
            (edge(x, y) + 6.0) * (0.25 + d) * (1.0 - 1.1 * (u * u * 1.6 + v * v)).max(0.05)
        })
        .collect();
    let mut spots: Vec<(f32, [f32; 2])> = Vec::new();
    for cy in (14..gh - 26).step_by(6) {
        for cx in (12..gw - 11).step_by(6) {
            let mut sum = 0.0;
            for y in cy - 12..cy + 12 {
                for x in cx - 10..cx + 10 {
                    sum += score[(y * gw + x) as usize];
                }
            }
            spots.push((sum, [cx as f32 / gw as f32, cy as f32 / gh as f32]));
        }
    }
    spots.sort_by(|a, b| b.0.total_cmp(&a.0));
    for (_, p) in spots {
        if found.len() >= 3 {
            break;
        }
        if found.iter().all(|q| (q[0] - p[0]).hypot((q[1] - p[1]) * 1.4) > 0.24) {
            found.push(p);
        }
    }
    found
}

/// En un video ya se mueve lo que se ve: no se le mide la profundidad, y se le da una plana para que el motor lo trate como a una foto.
fn study_clip(path: &Path, flat: &Path, faces: Vec<[f32; 4]>) -> Res<Look> {
    if !flat.is_file() {
        let mut png = std::io::Cursor::new(Vec::new());
        GrayImage::from_pixel(8, 8, Luma([128])).write_to(&mut png, image::ImageFormat::Png)?;
        write_atomic(flat, png.get_ref())?;
    }
    let photo = image::open(path)?.to_rgb8();
    let luma = photo.pixels().step_by(97).map(|p| 0.3 * p[0] as f32 + 0.59 * p[1] as f32 + 0.11 * p[2] as f32).sum::<f32>() / (photo.pixels().len() as f32 / 97.0) / 255.0;
    let focus = vec![faces.first().map_or([0.5, 0.48], |f| [f[0] + f[2] / 2.0, f[1] + f[3] * 0.55])];
    Ok(Look { depth: flat.to_path_buf(), focus, faces, pivot: 0.5, far: 0.5, open: 0.0, relief: 0.0, grid: vec![0.5; GRID.0 * GRID.1], luma })
}

fn study(path: &Path, target: &Path, faces: Vec<[f32; 4]>) -> Res<Look> {
    let photo = image::open(path)?.to_rgb8();
    let map = infer(&photo)?;
    let soft = swell(&map);
    let mut png = std::io::Cursor::new(Vec::new());
    soft.write_to(&mut png, image::ImageFormat::Png)?;
    write_atomic(target, png.get_ref())?;

    let mut levels: Vec<u8> = map.pixels().map(|p| p[0]).collect();
    levels.sort_unstable();
    let at = |q: f32| levels[((levels.len() - 1) as f32 * q) as usize] as f32 / 255.0;
    let focus = interest(&photo, &map, &faces);
    let (w, h) = map.dimensions();
    let first = focus.first().copied().unwrap_or([0.5, 0.5]);
    let pivot = map.get_pixel((first[0] * (w - 1) as f32) as u32, (first[1] * (h - 1) as f32) as u32)[0] as f32 / 255.0;
    let grid = resize(&map, GRID.0 as u32, GRID.1 as u32, FilterType::Triangle).pixels().map(|p| p[0] as f32 / 255.0).collect();
    let luma = photo.pixels().step_by(97).map(|p| 0.3 * p[0] as f32 + 0.59 * p[1] as f32 + 0.11 * p[2] as f32).sum::<f32>() / (photo.pixels().len() as f32 / 97.0) / 255.0;
    let open = levels.iter().filter(|v| **v < 46).count() as f32 / levels.len() as f32;
    Ok(Look { depth: target.to_path_buf(), focus, faces, pivot, far: at(0.12), open, relief: at(0.9) - at(0.1), grid, luma })
}

/// Rostros de frente con el detector de Windows, el mismo que usa la Ruta B.
fn find_faces(paths: &[PathBuf]) -> Vec<Vec<[f32; 4]>> {
    let script = root().join("src/templates/find_faces.ps1");
    let mut cmd = command("powershell.exe");
    cmd.args(["-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File"]).arg(&script);
    // La API de Windows no admite barras inclinadas.
    cmd.args(paths.iter().map(|p| p.to_string_lossy().replace('/', "\\")));
    let found = cmd.output().ok().and_then(|o| serde_json::from_slice::<Vec<Vec<[f32; 4]>>>(&o.stdout).ok());
    if found.is_none() {
        eprintln!("Sin detector de rostros; los encuadres usan solo profundidad y detalle.");
    }
    found.filter(|f| f.len() == paths.len()).unwrap_or_else(|| vec![Vec::new(); paths.len()])
}

/// Estudia las fotos del trabajo que falten y devuelve la ficha de cada escena con imagen.
pub fn looks(job: &Job, mut tell: impl FnMut(usize, usize)) -> Res<HashMap<usize, Look>> {
    let folder = job.studio();
    let index = folder.join("fotos.json");
    let known: HashMap<String, Look> = serde_json::from_value(read_json(&index)).unwrap_or_default();
    let wanted: Vec<(usize, PathBuf, String)> = (0..job.sources()).filter_map(|i| job.picture(i).map(|p| (i, p.path.clone(), stamp(&p.path)))).collect();
    let mut ready: HashMap<String, Look> = wanted.iter().filter_map(|(_, _, key)| known.get(key).filter(|l| l.depth.is_file()).map(|l| (key.clone(), l.clone()))).collect();
    let missing: Vec<_> = wanted.iter().filter(|(_, _, key)| !ready.contains_key(key)).collect();
    if !missing.is_empty() {
        let faces = find_faces(&missing.iter().map(|(_, p, _)| p.clone()).collect::<Vec<_>>());
        let total = missing.len();
        for (n, ((source, path, key), faces)) in missing.into_iter().zip(faces).enumerate() {
            tell(n, total);
            let film = job.picture(*source).is_some_and(|p| p.clip.is_some());
            let look = if film { study_clip(path, &folder.join("plano.png"), faces)? } else { study(path, &folder.join(format!("profundidad_{key}.png")), faces)? };
            ready.insert(key.clone(), look);
            write_atomic(&index, &serde_json::to_vec_pretty(&ready)?)?;
        }
        for file in fs::read_dir(&folder)?.flatten() {
            let name = file.file_name().to_string_lossy().into_owned();
            if let Some(key) = name.strip_prefix("profundidad_").and_then(|n| n.strip_suffix(".png"))
                && !ready.contains_key(key)
            {
                let _ = fs::remove_file(file.path());
            }
        }
    }
    Ok(wanted.into_iter().filter_map(|(i, _, key)| ready.get(&key).map(|l| (i, l.clone()))).collect())
}

/// Huella corta de un texto, para nombrar cachés.
pub fn tag(text: &str) -> String {
    hex(&Sha256::digest(text.as_bytes())[..6])
}
