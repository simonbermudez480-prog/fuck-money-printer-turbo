//! Rutas, claves y procesos compartidos.
use std::collections::HashMap;
use std::fs;
use std::io::Read;
use std::os::windows::fs::OpenOptionsExt;
use std::os::windows::process::CommandExt;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::sync::OnceLock;
use std::time::Duration;

use serde_json::Value;
use sha2::{Digest, Sha256};

pub type Res<T> = Result<T, Box<dyn std::error::Error + Send + Sync>>;

const NO_WINDOW: u32 = 0x0800_0000;
const BELOW_NORMAL: u32 = 0x0000_4000;

/// Carpeta del programa: la que contiene main.py, junto al ejecutable o por encima de él.
pub fn root() -> &'static Path {
    static ROOT: OnceLock<PathBuf> = OnceLock::new();
    ROOT.get_or_init(|| {
        let exe = std::env::current_exe().unwrap_or_default();
        let here = std::env::current_dir().unwrap_or_default();
        let given = std::env::var_os("ESTUDIO_ROOT").map(PathBuf::from);
        given.iter().map(PathBuf::as_path).chain(exe.ancestors().skip(1)).chain(here.ancestors()).find(|p| p.join("main.py").is_file()).map(Path::to_path_buf).unwrap_or(here.clone())
    })
}

pub fn env_file() -> HashMap<String, String> {
    fs::read_to_string(root().join(".env"))
        .unwrap_or_default()
        .lines()
        .filter_map(|line| line.trim().split_once('='))
        .filter(|(key, _)| !key.starts_with('#'))
        .map(|(key, value)| (key.trim().into(), value.trim().trim_matches(['"', '\'']).into()))
        .collect()
}

/// Los videos y temporales viven fuera de OneDrive si .env define WORK_DIR. ESTUDIO_WORK_DIR lo cambia solo para una prueba.
pub fn work_dir() -> &'static Path {
    static WORK: OnceLock<PathBuf> = OnceLock::new();
    WORK.get_or_init(|| match std::env::var("ESTUDIO_WORK_DIR").ok().or_else(|| env_file().remove("WORK_DIR")) {
        Some(dir) if !dir.is_empty() => PathBuf::from(dir),
        _ => root().to_path_buf(),
    })
}

pub fn jobs_dir() -> PathBuf {
    let work = work_dir();
    if work == root() { root().join("assets/jobs") } else { work.join("jobs") }
}

pub fn command(program: impl AsRef<std::ffi::OsStr>) -> Command {
    let mut cmd = Command::new(program);
    cmd.creation_flags(NO_WINDOW | BELOW_NORMAL).stdin(Stdio::null());
    let tools = root().join("tools/ffmpeg/bin");
    if tools.is_dir() {
        let path = std::env::var("PATH").unwrap_or_default();
        cmd.env("PATH", format!("{};{path}", tools.display()));
    }
    cmd
}

pub fn python() -> Command {
    let local = root().join(".venv/Scripts/python.exe");
    let mut cmd = command(if local.is_file() { local.into_os_string() } else { "python".into() });
    cmd.current_dir(root()).env("PYTHONIOENCODING", "utf-8").env("PYTHONUNBUFFERED", "1").env("PYTHONUTF8", "1");
    // El montaje lo hace esta misma versión, no otra que esté instalada al lado.
    if let (None, Ok(me)) = (std::env::var_os("ESTUDIO_EXE"), std::env::current_exe()) {
        cmd.env("ESTUDIO_EXE", me);
    }
    cmd
}

/// Ejecuta y devuelve la salida; en caso de error, las últimas líneas de lo que dijo el programa.
pub fn run(cmd: &mut Command) -> Res<Vec<u8>> {
    let out = cmd.output().map_err(|e| format!("No se pudo abrir {}: {e}", cmd.get_program().to_string_lossy()))?;
    if !out.status.success() {
        let text = String::from_utf8_lossy(&out.stderr);
        let tail: Vec<&str> = text.lines().rev().take(6).collect();
        return Err(tail.into_iter().rev().collect::<Vec<_>>().join("\n").into());
    }
    Ok(out.stdout)
}

pub fn read_json(path: &Path) -> Value {
    fs::read(path).ok().and_then(|b| serde_json::from_slice(&b).ok()).unwrap_or(Value::Null)
}

/// Escribe por sustitución: un corte a mitad nunca deja un archivo a medias.
pub fn write_atomic(path: &Path, bytes: &[u8]) -> Res<()> {
    if let Some(dir) = path.parent() {
        fs::create_dir_all(dir)?;
    }
    let part = path.with_extension("part");
    fs::write(&part, bytes)?;
    fs::rename(&part, path)?;
    Ok(())
}

pub fn write_json(path: &Path, value: &Value) -> Res<()> {
    write_atomic(path, serde_json::to_string_pretty(value)?.as_bytes())
}

/// Reserva algo para este proceso; falla si lo tiene otro. Se suelta al soltar el archivo o al cerrarse el programa.
pub fn claim(name: &str) -> Res<fs::File> {
    let path = work_dir().join("cache").join(name);
    fs::create_dir_all(work_dir().join("cache"))?;
    Ok(fs::OpenOptions::new().create(true).write(true).truncate(false).share_mode(0).open(path)?)
}

/// Fecha y hora UTC como «2026-12-30T22:00:00»: se compara letra a letra con las que dan las redes.
pub fn utc_now() -> String {
    utc_ago(std::time::Duration::ZERO)
}

/// La hora UTC de hace un rato, con la misma forma.
pub fn utc_ago(age: std::time::Duration) -> String {
    let then = std::time::SystemTime::now() - age;
    utc(then.duration_since(std::time::UNIX_EPOCH).map_or(0, |d| d.as_secs() as i64))
}

fn utc(seconds: i64) -> String {
    let (days, rest) = (seconds.div_euclid(86_400), seconds.rem_euclid(86_400));
    // Del número de día a la fecha, contando los años desde marzo para que el bisiesto quede al final.
    let z = days + 719_468;
    let era = z.div_euclid(146_097);
    let doe = z.rem_euclid(146_097);
    let yoe = (doe - doe / 1460 + doe / 36_524 - doe / 146_096) / 365;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153;
    let (day, month) = (doy - (153 * mp + 2) / 5 + 1, if mp < 10 { mp + 3 } else { mp - 9 });
    let year = yoe + era * 400 + i64::from(month <= 2);
    format!("{year:04}-{month:02}-{day:02}T{:02}:{:02}:{:02}", rest / 3600, rest / 60 % 60, rest % 60)
}

pub fn hex(bytes: &[u8]) -> String {
    bytes.iter().map(|b| format!("{b:02x}")).collect()
}

/// Identifica una versión de un archivo por tamaño y fecha, sin leerlo entero.
pub fn stamp(path: &Path) -> String {
    let meta = fs::metadata(path).ok();
    let when = meta.as_ref().and_then(|m| m.modified().ok()).and_then(|t| t.duration_since(std::time::UNIX_EPOCH).ok());
    let key = format!("{}|{}|{}", path.file_name().unwrap_or_default().to_string_lossy(), meta.map_or(0, |m| m.len()), when.map_or(0, |d| d.as_millis()));
    hex(&Sha256::digest(key.as_bytes())[..5])
}

fn agent() -> &'static ureq::Agent {
    static AGENT: OnceLock<ureq::Agent> = OnceLock::new();
    AGENT.get_or_init(|| {
        ureq::Agent::config_builder()
            .timeout_global(Some(Duration::from_secs(60)))
            .timeout_connect(Some(Duration::from_secs(10)))
            .user_agent("VideosEducativos/2.0 (documentales personales)")
            .max_idle_connections_per_host(12)
            .build()
            .into()
    })
}

pub fn download(url: &str) -> Res<Vec<u8>> {
    fetch(url, 60, &[0, 600, 2000])
}

/// Descarga con un tope de segundos por intento y una espera antes de cada uno.
pub fn fetch(url: &str, seconds: u64, waits: &[u64]) -> Res<Vec<u8>> {
    let mut error = String::new();
    for wait in waits {
        std::thread::sleep(Duration::from_millis(*wait));
        match agent().get(url).config().timeout_global(Some(Duration::from_secs(seconds))).build().call() {
            Ok(mut response) => {
                let mut bytes = Vec::new();
                match response.body_mut().as_reader().take(400 << 20).read_to_end(&mut bytes) {
                    Ok(_) => return Ok(bytes),
                    Err(e) => error = e.to_string(),
                }
            }
            Err(ureq::Error::StatusCode(code)) if code < 500 && code != 429 => return Err(format!("HTTP {code} en {url}").into()),
            Err(e) => error = e.to_string(),
        }
    }
    Err(format!("Sin respuesta de {url}: {error}").into())
}

/// Código de respuesta de una dirección que pide clave; None si no hay conexión.
pub fn status(url: &str, token: &str) -> Option<u16> {
    match agent().get(url).header("Authorization", &format!("Bearer {token}")).call() {
        Ok(response) => Some(response.status().as_u16()),
        Err(ureq::Error::StatusCode(code)) => Some(code),
        Err(_) => None,
    }
}

/// Reparte trabajo entre varios hilos conservando el orden.
pub fn parallel<T: Sync, R: Send>(items: &[T], threads: usize, work: impl Fn(&T) -> R + Sync) -> Vec<R> {
    let next = std::sync::atomic::AtomicUsize::new(0);
    let mut done: Vec<(usize, R)> = std::thread::scope(|scope| {
        let handles: Vec<_> = (0..threads.min(items.len()).max(1))
            .map(|_| {
                scope.spawn(|| {
                    let mut mine = Vec::new();
                    loop {
                        let i = next.fetch_add(1, std::sync::atomic::Ordering::Relaxed);
                        let Some(item) = items.get(i) else { return mine };
                        mine.push((i, work(item)));
                    }
                })
            })
            .collect();
        handles.into_iter().flat_map(|h| h.join().unwrap_or_default()).collect()
    });
    done.sort_by_key(|(i, _)| *i);
    done.into_iter().map(|(_, r)| r).collect()
}

/// Minúsculas sin tildes, para comparar palabras.
pub fn fold(text: &str) -> String {
    text.chars()
        .flat_map(char::to_lowercase)
        .map(|c| match c {
            'á' | 'à' | 'ä' | 'â' | 'ã' => 'a',
            'é' | 'è' | 'ë' | 'ê' => 'e',
            'í' | 'ì' | 'ï' | 'î' => 'i',
            'ó' | 'ò' | 'ö' | 'ô' | 'õ' => 'o',
            'ú' | 'ù' | 'ü' | 'û' => 'u',
            'ñ' => 'n',
            'ç' => 'c',
            c => c,
        })
        .collect()
}

pub fn bare(word: &str) -> String {
    fold(word.trim_matches(|c: char| !c.is_alphanumeric()))
}

/// Azar reproducible: el mismo tema da siempre el mismo montaje.
pub struct Dice(u32);

impl Dice {
    pub fn new(seed: &str) -> Self {
        Dice(seed.bytes().fold(2_166_136_261, |h, b| (h ^ b as u32).wrapping_mul(16_777_619)) | 1)
    }
    pub fn next(&mut self) -> f32 {
        self.0 ^= self.0 << 13;
        self.0 ^= self.0 >> 17;
        self.0 ^= self.0 << 5;
        (self.0 >> 8) as f32 / (1u32 << 24) as f32
    }
    pub fn pick(&mut self, n: usize) -> usize {
        ((self.next() * n as f32) as usize).min(n.saturating_sub(1))
    }
}

#[link(name = "kernel32")]
unsafe extern "system" {
    fn GetDiskFreeSpaceExW(folder: *const u16, available: *mut u64, total: *mut u64, free: *mut u64) -> i32;
}

/// Espacio libre en la unidad de una carpeta, en GB.
pub fn free_gb(folder: &Path) -> Option<f64> {
    use std::os::windows::ffi::OsStrExt;
    let name: Vec<u16> = folder.as_os_str().encode_wide().chain([0]).collect();
    let mut bytes = 0u64;
    // SAFETY: `name` termina en cero y vive durante la llamada; los punteros nulos están permitidos.
    let ok = unsafe { GetDiskFreeSpaceExW(name.as_ptr(), &mut bytes, std::ptr::null_mut(), std::ptr::null_mut()) };
    (ok != 0).then(|| bytes as f64 / 1024f64.powi(3))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn seconds_become_a_date() {
        for (seconds, date) in [(0, "1970-01-01T00:00:00"), (1_709_210_096, "2024-02-29T12:34:56"), (1_798_761_599, "2026-12-31T23:59:59"), (1_798_761_600, "2027-01-01T00:00:00")] {
            assert_eq!(utc(seconds), date);
        }
    }
}
