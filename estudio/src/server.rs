//! Protocolo local de la aplicación: sirve la interfaz y los archivos de los trabajos sin abrir ningún puerto.
use std::borrow::Cow;
use std::fs::File;
use std::io::{Read, Seek, SeekFrom};
use std::path::{Path, PathBuf};

use serde_json::Value;
use wry::http::{Request, Response, StatusCode, header};

use crate::util::{Res, root, work_dir};

pub type Reply = Response<Cow<'static, [u8]>>;

/// En Windows, WebView2 publica `estudio://localhost` como este origen, que es seguro y permite WebCodecs.
pub const ORIGIN: &str = "http://estudio.localhost";

macro_rules! assets {
    ($($name:literal => $kind:literal),* $(,)?) => {
        const ASSETS: &[(&str, &str, &[u8])] = &[$(($name, $kind, include_bytes!(concat!("../ui/", $name)))),*];
    };
}
assets! {
    "index.html" => "text/html; charset=utf-8",
    "render.html" => "text/html; charset=utf-8",
    "app.css" => "text/css; charset=utf-8",
    "app.js" => "text/javascript; charset=utf-8",
    "engine.js" => "text/javascript; charset=utf-8",
    "shaders.js" => "text/javascript; charset=utf-8",
    "icono.png" => "image/png",
    "fonts/archivo.woff2" => "font/woff2",
    "fonts/instrument-serif-italic.woff2" => "font/woff2",
}

pub fn reply(status: StatusCode, kind: &str, body: impl Into<Cow<'static, [u8]>>) -> Reply {
    Response::builder().status(status).header(header::CONTENT_TYPE, kind).header(header::CACHE_CONTROL, "no-store").body(body.into()).expect("cabeceras válidas")
}

pub fn json(value: &Value) -> Reply {
    reply(StatusCode::OK, "application/json; charset=utf-8", value.to_string().into_bytes())
}

pub fn failure(status: StatusCode, message: &str) -> Reply {
    reply(status, "application/json; charset=utf-8", serde_json::json!({"error": message}).to_string().into_bytes())
}

pub fn asset(path: &str) -> Reply {
    let name = match path.trim_start_matches('/') {
        "" => "index.html",
        other => other,
    };
    let Some((_, kind, bytes)) = ASSETS.iter().find(|a| a.0 == name) else { return failure(StatusCode::NOT_FOUND, "No existe") };
    // Con ESTUDIO_UI se lee del disco: la interfaz se retoca sin recompilar.
    if let Some(folder) = std::env::var_os("ESTUDIO_UI")
        && let Ok(live) = std::fs::read(Path::new(&folder).join(name))
    {
        return reply(StatusCode::OK, kind, live);
    }
    reply(StatusCode::OK, kind, *bytes)
}

pub fn decode(text: &str) -> String {
    let bytes = text.as_bytes();
    let mut out = Vec::with_capacity(bytes.len());
    let mut i = 0;
    while i < bytes.len() {
        let hex = (bytes[i] == b'%').then(|| bytes.get(i + 1..i + 3)).flatten().and_then(|h| std::str::from_utf8(h).ok()).and_then(|h| u8::from_str_radix(h, 16).ok());
        match hex {
            Some(b) => {
                out.push(b);
                i += 3;
            }
            None => {
                out.push(if bytes[i] == b'+' { b' ' } else { bytes[i] });
                i += 1;
            }
        }
    }
    String::from_utf8_lossy(&out).into_owned()
}

pub fn encode(text: &str) -> String {
    text.bytes().map(|b| if b.is_ascii_alphanumeric() || b"-_.~/".contains(&b) { (b as char).to_string() } else { format!("%{b:02X}") }).collect()
}

pub fn query(request: &Request<Vec<u8>>, key: &str) -> Option<String> {
    request.uri().query()?.split('&').filter_map(|p| p.split_once('=')).find(|(k, _)| *k == key).map(|(_, v)| decode(v))
}

pub fn media_url(path: &Path) -> String {
    format!("/media?p={}&v={}", encode(&path.to_string_lossy().replace('\\', "/")), crate::util::stamp(path))
}

/// Solo se entregan archivos de la carpeta de trabajo o del programa.
fn allowed(path: &str) -> Option<PathBuf> {
    let real = Path::new(path).canonicalize().ok()?;
    let inside = |base: &Path| base.canonicalize().is_ok_and(|b| real.starts_with(b));
    let secret = real.file_name().is_some_and(|n| n.to_string_lossy().starts_with(".env")) || real.extension().is_some_and(|e| e == "json" && !inside(work_dir()));
    (real.is_file() && !secret && (inside(work_dir()) || inside(root()))).then_some(real)
}

pub fn media(request: &Request<Vec<u8>>) -> Reply {
    let Some(path) = query(request, "p").and_then(|p| allowed(&p)) else { return failure(StatusCode::NOT_FOUND, "Archivo no disponible") };
    let kind = match path.extension().and_then(|e| e.to_str()).unwrap_or("") {
        "png" => "image/png",
        "jpg" | "jpeg" => "image/jpeg",
        "webp" => "image/webp",
        "mp4" => "video/mp4",
        "mp3" => "audio/mpeg",
        "wav" => "audio/wav",
        _ => "application/octet-stream",
    };
    let range = request.headers().get(header::RANGE).and_then(|r| r.to_str().ok()).map(str::to_owned);
    slice(&path, kind, range.as_deref()).unwrap_or_else(|e| failure(StatusCode::INTERNAL_SERVER_ERROR, &e.to_string()))
}

/// Los reproductores piden el video a trozos; sin esto no se puede saltar a otro segundo.
fn slice(path: &Path, kind: &str, range: Option<&str>) -> Res<Reply> {
    let mut file = File::open(path)?;
    let size = file.metadata()?.len();
    let Some(range) = range.and_then(|r| r.strip_prefix("bytes=")) else {
        let mut bytes = Vec::with_capacity(size as usize);
        file.read_to_end(&mut bytes)?;
        let mut whole = reply(StatusCode::OK, kind, bytes);
        whole.headers_mut().insert(header::ACCEPT_RANGES, "bytes".parse()?);
        // La dirección incluye la versión del archivo, así que guardarla es seguro.
        whole.headers_mut().insert(header::CACHE_CONTROL, "max-age=86400, immutable".parse()?);
        return Ok(whole);
    };
    let (first, last) = range.split(',').next().unwrap_or("").split_once('-').ok_or("Rango no válido")?;
    let (start, end) = match (first.parse::<u64>(), last.parse::<u64>()) {
        (Ok(a), Ok(b)) => (a, b.min(size.saturating_sub(1))),
        (Ok(a), Err(_)) => (a, size.saturating_sub(1)),
        (Err(_), Ok(n)) => (size.saturating_sub(n), size.saturating_sub(1)),
        _ => return Err("Rango no válido".into()),
    };
    if start > end || start >= size {
        return Ok(Response::builder().status(StatusCode::RANGE_NOT_SATISFIABLE).header(header::CONTENT_RANGE, format!("bytes */{size}")).body(Cow::Borrowed(&[][..]))?);
    }
    let end = end.min(start + (4 << 20) - 1);
    let mut bytes = vec![0; (end - start + 1) as usize];
    file.seek(SeekFrom::Start(start))?;
    file.read_exact(&mut bytes)?;
    Ok(Response::builder()
        .status(StatusCode::PARTIAL_CONTENT)
        .header(header::CONTENT_TYPE, kind)
        .header(header::ACCEPT_RANGES, "bytes")
        .header(header::CONTENT_RANGE, format!("bytes {start}-{end}/{size}"))
        .body(bytes.into())?)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn paths_survive_the_round_trip() {
        let path = "C:/Users/simón/Mis videos/50% & más.png";
        assert_eq!(decode(&encode(path)), path);
    }

    #[test]
    fn secrets_are_never_served() {
        let env = root().join(".env");
        assert!(allowed(&env.to_string_lossy()).is_none());
        assert!(allowed("C:/Windows/win.ini").is_none());
    }

    #[test]
    fn ranges_are_honoured() {
        let path = std::env::temp_dir().join("estudio_rango.bin");
        std::fs::write(&path, b"0123456789").unwrap();
        let part = slice(&path, "video/mp4", Some("bytes=2-4")).unwrap();
        assert_eq!((part.status(), part.body().as_ref()), (StatusCode::PARTIAL_CONTENT, &b"234"[..]));
        assert_eq!(slice(&path, "video/mp4", Some("bytes=-3")).unwrap().body().as_ref(), b"789");
        assert_eq!(slice(&path, "video/mp4", Some("bytes=40-")).unwrap().status(), StatusCode::RANGE_NOT_SATISFIABLE);
        let _ = std::fs::remove_file(path);
    }
}
