//! Videos Educativos: aplicación de escritorio y motor de video en un solo programa.
#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]
mod app;
mod comments;
mod day;
mod director;
mod geo;
mod job;
mod library;
mod render;
mod server;
mod sound;
mod tasks;
mod util;
mod vision;

use std::path::PathBuf;

use util::Res;

const HELP: &str = "Uso:
  estudio                                   abre la aplicación
  estudio render --job CARPETA --out VIDEO  monta un trabajo
      [--from S] [--to S] [--scale 0.5] [--sin-musica] [--sin-subtitulos]
  estudio frames --job CARPETA --out CARPETA --at 0,1.5,3
  estudio score --job CARPETA               solo dirige y guarda la partitura";

fn option(args: &[String], name: &str) -> Option<String> {
    args.iter().position(|a| a == name).and_then(|i| args.get(i + 1)).cloned()
}

fn run(args: &[String]) -> Res<()> {
    let flag = |name: &str| args.iter().any(|a| a == name);
    let number = |name: &str| option(args, name).and_then(|v| v.parse::<f32>().ok());
    let load = || job::Job::load(&PathBuf::from(option(args, "--job").ok_or("Falta --job")?));
    match args.first().map(String::as_str) {
        Some("score") => {
            let job = load()?;
            let score = render::plan(&job, render::tell)?;
            for s in &score.shots {
                println!(
                    "{:6.2} {:5.2}s  esc {:2}  {:5} foto {:>3}  {}{}",
                    s.a,
                    s.b - s.a,
                    s.scene + 1,
                    s.kind,
                    s.photo.as_deref().unwrap_or("-"),
                    s.enter.kind,
                    if s.behind.is_some() { "  año detrás" } else { "" }
                );
            }
            Ok(())
        }
        Some(mode @ ("render" | "frames")) => render::render(
            &load()?,
            &render::Options {
                out: option(args, "--out").ok_or("Falta --out")?.into(),
                music: !flag("--sin-musica"),
                captions: !flag("--sin-subtitulos"),
                from: number("--from").unwrap_or(0.0),
                to: number("--to"),
                scale: number("--scale").unwrap_or(1.0),
                bitrate: 9_000_000,
                frames: if mode == "frames" { option(args, "--at").unwrap_or_else(|| "0".into()).split(',').filter_map(|t| t.trim().parse().ok()).collect() } else { Vec::new() },
            },
        ),
        None => app::open(),
        _ => {
            println!("{HELP}");
            Ok(())
        }
    }
}

fn main() {
    let args: Vec<String> = std::env::args().skip(1).collect();
    if let Err(e) = run(&args) {
        eprintln!("{e}");
        std::process::exit(1);
    }
}
