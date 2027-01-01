//! Banda sonora sintetizada aquí mismo: música por actos, efectos sobre cada acción y mezcla a -14 LUFS.
//! Sin muestras de terceros. Quien prefiera las suyas puede dejar archivos en assets/music/<tono>/ y assets/sfx/<efecto>.*
use std::f32::consts::{PI, TAU};
use std::path::{Path, PathBuf};

use crate::director::{Cue, Score};
use crate::util::{Res, command, root, run, write_atomic};

const SR: f32 = 48_000.0;
type Bus = Vec<[f32; 2]>;

fn at(t: f32) -> isize {
    (t * SR) as isize
}

struct Noise(u32);

impl Noise {
    fn next(&mut self) -> f32 {
        self.0 ^= self.0 << 13;
        self.0 ^= self.0 >> 17;
        self.0 ^= self.0 << 5;
        self.0 as f32 / u32::MAX as f32 * 2.0 - 1.0
    }
}

/// Filtro de estado variable: estable aunque el corte se mueva en cada muestra.
#[derive(Default, Clone, Copy)]
struct Filter {
    a: f32,
    b: f32,
}

impl Filter {
    fn run(&mut self, x: f32, cutoff: f32, q: f32) -> (f32, f32) {
        let g = (PI * (cutoff / SR).clamp(0.0005, 0.45)).tan();
        let k = 1.0 / q;
        let d = 1.0 / (1.0 + g * (g + k));
        let v1 = d * (self.a + g * (x - self.b));
        let v2 = self.b + g * v1;
        self.a = 2.0 * v1 - self.a;
        self.b = 2.0 * v2 - self.b;
        (v2, v1) // graves, banda
    }
}

fn saw(phase: &mut f32, freq: f32) -> f32 {
    let step = freq / SR;
    *phase = (*phase + step).fract();
    let p = *phase;
    let bend = if p < step {
        let x = p / step;
        x + x - x * x - 1.0
    } else if p > 1.0 - step {
        let x = (p - 1.0) / step;
        x * x + x + x + 1.0
    } else {
        0.0
    };
    2.0 * p - 1.0 - bend
}

fn hz(note: f32) -> f32 {
    440.0 * ((note - 69.0) / 12.0).exp2()
}

fn mix(bus: &mut Bus, start: isize, length: usize, mut sample: impl FnMut(usize) -> [f32; 2]) {
    for n in 0..length {
        let s = sample(n);
        if let Some(slot) = usize::try_from(start + n as isize).ok().and_then(|i| bus.get_mut(i)) {
            slot[0] += s[0];
            slot[1] += s[1];
        }
    }
}

fn pan(p: f32) -> [f32; 2] {
    let a = (p.clamp(-1.0, 1.0) + 1.0) * PI / 4.0;
    [a.cos(), a.sin()]
}

// ---------- Instrumentos ----------

fn pad(bus: &mut Bus, t: f32, length: f32, notes: &[f32], cutoff: f32, gain: f32) {
    let total = length + 1.8;
    for (i, note) in notes.iter().enumerate() {
        for (voice, detune) in [-0.09f32, 0.02, 0.10].into_iter().enumerate() {
            let side = pan([-0.7, 0.1, 0.7][voice] * if i % 2 == 0 { 1.0 } else { -1.0 });
            let freq = hz(note + detune);
            let mut phase = (i as f32 * 0.37 + voice as f32 * 0.29).fract();
            let mut filter = Filter::default();
            mix(bus, at(t), (total * SR) as usize, |n| {
                let s = n as f32 / SR;
                let env = (s / 1.1).min(1.0) * ((total - s) / 1.8).clamp(0.0, 1.0);
                let open = cutoff * (1.35 + 0.50 * (TAU * 0.09 * s + i as f32).sin());
                let v = filter.run(saw(&mut phase, freq), open, 0.6).0 * env * env * gain * 0.17;
                [v * side[0], v * side[1]]
            });
        }
    }
}

/// Cuerda corta: el motor rítmico de un tráiler.
fn staccato(bus: &mut Bus, t: f32, note: f32, vel: f32, side: f32, noise: &mut Noise) {
    let (freq, side) = (hz(note), pan(side));
    let (mut p1, mut p2, mut p3) = (0.13, 0.57, 0.31);
    let (mut body, mut grit) = (Filter::default(), Filter::default());
    let decay = 9.5 + 5.0 * (1.0 - vel);
    mix(bus, at(t), (0.55 * SR) as usize, |n| {
        let s = n as f32 / SR;
        let env = (s / 0.006).min(1.0) * (-s * decay).exp();
        let tone = saw(&mut p1, freq * 1.0012) + saw(&mut p2, freq * 0.9985) + 0.55 * saw(&mut p3, freq * 2.001);
        let bow = grit.run(noise.next(), 2600.0, 0.8).1 * (-s * 60.0).exp() * 0.9;
        let v = (body.run(tone, 900.0 + 4200.0 * vel * (-s * 12.0).exp() + freq, 0.9).0 * 0.58 + bow) * env * vel;
        [v * side[0], v * side[1]]
    });
}

/// Piano apagado, para los momentos íntimos.
fn felt(bus: &mut Bus, t: f32, note: f32, vel: f32, side: f32, noise: &mut Noise) {
    let (freq, side) = (hz(note), pan(side));
    let mut thud = Filter::default();
    mix(bus, at(t), (2.6 * SR) as usize, |n| {
        let s = n as f32 / SR;
        let mut v = 0.0;
        for k in 1..=5 {
            let k = k as f32;
            v += (TAU * freq * k * (1.0 + 0.00035 * k * k) * s).sin() * (-s * (1.1 + 0.9 * k)).exp() / (k * k * 0.8 + 0.4);
        }
        v = v * (s / 0.004).min(1.0) + thud.run(noise.next(), 300.0, 0.7).0 * (-s * 70.0).exp() * 0.8;
        let v = v * vel * 0.46;
        [v * side[0], v * side[1]]
    });
}

fn bass(bus: &mut Bus, t: f32, length: f32, note: f32, vel: f32) {
    let freq = hz(note);
    mix(bus, at(t), ((length + 0.15) * SR) as usize, |n| {
        let s = n as f32 / SR;
        let env = (s / 0.012).min(1.0) * ((length + 0.15 - s) / 0.15).clamp(0.0, 1.0) * (0.55 + 0.45 * (-s * 3.0).exp());
        // Un poco de saturación: en el altavoz del móvil el grave se oye por sus armónicos.
        let v = ((TAU * freq * s).sin() * 1.5 + 0.9 * (TAU * freq * 2.0 * s).sin() + 0.7 * (TAU * freq * 3.0 * s).sin()).tanh() * env * vel * 0.17;
        [v, v]
    });
}

/// Parche: cuerpo grave, golpe de medios y saturación para que también se note en un altavoz pequeño.
fn drum(bus: &mut Bus, t: f32, vel: f32, high: f32, low: f32, tail: f32, side: f32, noise: &mut Noise) {
    let side = pan(side);
    let (mut skin, mut snap) = (Filter::default(), Filter::default());
    let mut phase = 0.0;
    mix(bus, at(t), (tail * 3.0 * SR) as usize, |n| {
        let s = n as f32 / SR;
        phase += (low + (high - low) * (-s * 22.0).exp()) / SR;
        let x = noise.next();
        let body = ((TAU * phase).sin() * 2.6 + 0.9 * (TAU * phase * 2.02).sin()).tanh() * (-s / tail * 2.4).exp() * 0.42;
        let hit = skin.run(x, 620.0, 1.1).1 * (-s * 26.0).exp() * 1.5 + snap.run(x, 2300.0, 0.9).1 * (-s * 70.0).exp() * 0.9;
        let v = (body + hit) * vel * 0.62;
        [v * side[0], v * side[1]]
    });
}

fn shaker(bus: &mut Bus, t: f32, vel: f32, side: f32, noise: &mut Noise) {
    let side = pan(side);
    let mut air = Filter::default();
    mix(bus, at(t), (0.07 * SR) as usize, |n| {
        let s = n as f32 / SR;
        let x = noise.next();
        let v = (x - air.run(x, 6200.0, 0.7).0) * (s / 0.004).min(1.0) * (-s * 75.0).exp() * vel * 0.16;
        [v * side[0], v * side[1]]
    });
}

// ---------- Efectos ----------

/// Aire en movimiento. `peak` es el instante en que pasa por delante: ahí cae el corte.
fn whoosh(bus: &mut Bus, peak: f32, length: f32, low: f32, high: f32, gain: f32, noise: &mut Noise) {
    let (mut left, mut right) = (Filter::default(), Filter::default());
    let before = length * 0.56;
    mix(bus, at(peak - before), (length * SR) as usize, |n| {
        let u = n as f32 / SR / length;
        let near = if u < 0.56 { (u / 0.56).powf(2.4) } else { ((1.0 - u) / 0.44).powf(1.7) };
        let cut = low + (high - low) * near;
        let v = [left.run(noise.next(), cut, 1.5).1, right.run(noise.next(), cut * 1.07, 1.5).1];
        let side = pan(-0.75 + 1.5 * u);
        [v[0] * side[0] * near * gain, v[1] * side[1] * near * gain]
    });
}

fn effect(bus: &mut Bus, wet: &mut Bus, cue: &Cue, root_note: f32, noise: &mut Noise) {
    let (t, g) = (cue.t, cue.gain);
    match cue.kind {
        "impact" => {
            drum(wet, t, 0.62 * g, 210.0, 58.0, 0.60, 0.0, noise);
            drum(bus, t, 0.62 * g, 150.0, 46.0, 0.70, 0.0, noise);
            // Metal grave: da tamaño al golpe sin tapar la voz.
            let mut filter = [Filter::default(); 2];
            let mut phase = [0.1f32, 0.4, 0.7, 0.9];
            mix(wet, at(t), (2.2 * SR) as usize, |n| {
                let s = n as f32 / SR;
                let env = (s / 0.02).min(1.0) * (-s * 2.1).exp() * g * 0.12;
                let tone: f32 = phase.iter_mut().zip([0.0, 0.08, 12.05, 7.0]).map(|(p, d)| saw(p, hz(root_note - 12.0 + d))).sum();
                let cut = 420.0 + 2600.0 * (-s * 3.4).exp();
                [filter[0].run(tone, cut, 0.9).0 * env, filter[1].run(tone, cut * 0.93, 0.9).0 * env]
            });
        }
        "impact_soft" => drum(wet, t, 0.52 * g, 190.0, 66.0, 0.42, 0.0, noise),
        "whoosh" => whoosh(bus, t, 0.62, 260.0, 3400.0, 0.62 * g, noise),
        "whoosh_short" => whoosh(bus, t, 0.34, 500.0, 5200.0, 0.40 * g, noise),
        "whoosh_deep" => {
            whoosh(bus, t, 0.95, 110.0, 1500.0, 0.85 * g, noise);
            drum(wet, t, 0.34 * g, 90.0, 40.0, 0.45, 0.0, noise);
        }
        "whoosh_soft" => whoosh(wet, t + 0.1, 1.1, 180.0, 1300.0, 0.42 * g, noise),
        "shimmer" => {
            whoosh(wet, t, 0.8, 1200.0, 7000.0, 0.30 * g, noise);
            for (i, k) in [24.0, 31.0, 36.0].into_iter().enumerate() {
                bell(wet, t - 0.05 + i as f32 * 0.045, hz(root_note + k), 0.05 * g, i as f32 * 0.6 - 0.6);
            }
        }
        "drop" => drum(wet, t, 0.55 * g, 130.0, 48.0, 1.1, 0.0, noise),
        "ping" => {
            bell(wet, t, hz(root_note + 36.0), 0.16 * g, 0.2);
            drum(bus, t, 0.35 * g, 160.0, 62.0, 0.22, 0.0, noise);
        }
        "tick" => click(bus, t, 0.30 * g, 1900.0),
        "count" => (0..12).for_each(|i| click(bus, t + 0.92 * (i as f32 / 12.0).powf(1.7), 0.17 * g * (1.0 + i as f32 / 12.0), 2300.0 + 60.0 * i as f32)),
        "riser" => {
            let length = 1.7;
            let mut filter = [Filter::default(); 2];
            let mut phase = 0.0;
            mix(wet, at(t - length), (length * SR) as usize, |n| {
                let u = n as f32 / SR / length;
                let env = u.powf(2.2) * ((1.0 - u) / 0.03).min(1.0) * 0.30 * g;
                let tone = saw(&mut phase, hz(root_note + 12.0 * u)) * 0.35;
                let cut = 300.0 + 5200.0 * u * u;
                [filter[0].run(noise.next() + tone, cut, 1.8).1 * env, filter[1].run(noise.next() + tone, cut * 1.05, 1.8).1 * env]
            });
        }
        _ => {}
    }
}

fn bell(bus: &mut Bus, t: f32, freq: f32, gain: f32, side: f32) {
    let side = pan(side);
    mix(bus, at(t), (1.6 * SR) as usize, |n| {
        let s = n as f32 / SR;
        let v = ((TAU * freq * s).sin() * (-s * 3.2).exp() + 0.4 * (TAU * freq * 2.76 * s).sin() * (-s * 7.0).exp()) * (s / 0.003).min(1.0) * gain;
        [v * side[0], v * side[1]]
    });
}

fn click(bus: &mut Bus, t: f32, gain: f32, freq: f32) {
    mix(bus, at(t), (0.03 * SR) as usize, |n| {
        let s = n as f32 / SR;
        let v = (TAU * freq * s).sin() * (-s * 220.0).exp() * gain;
        [v, v]
    });
}

/// Sala: ocho peines y cuatro pasatodos por canal.
fn reverb(dry: &Bus, size: f32, damp: f32) -> Bus {
    let mut out = vec![[0.0; 2]; dry.len()];
    for side in 0..2 {
        let spread = side * 23;
        let mut combs: Vec<(Vec<f32>, usize, f32)> = [1215, 1293, 1390, 1476, 1548, 1623, 1695, 1760].iter().map(|l| (vec![0.0; l + spread], 0, 0.0)).collect();
        let mut passes: Vec<(Vec<f32>, usize)> = [605, 480, 371, 245].iter().map(|l| (vec![0.0; l + spread], 0)).collect();
        for (n, frame) in dry.iter().enumerate() {
            let x = (frame[0] + frame[1]) * 0.018 + frame[side] * 0.006;
            let mut y = 0.0;
            for (line, i, memory) in &mut combs {
                let v = line[*i];
                *memory = v * (1.0 - damp) + *memory * damp;
                line[*i] = x + *memory * size;
                *i = (*i + 1) % line.len();
                y += v;
            }
            for (line, i) in &mut passes {
                let v = line[*i];
                line[*i] = y + v * 0.5;
                *i = (*i + 1) % line.len();
                y = v - y;
            }
            out[n][side] = y;
        }
    }
    out
}

// ---------- Composición ----------

struct Tune {
    root: f32,
    chords: [[f32; 4]; 4], // en semitonos sobre la tónica
    figure: [usize; 8],
    air: f32,
}

fn tune(mood: &str) -> Tune {
    match mood {
        "mystery_intrigue" => Tune { root: 48.0, chords: [[0.0, 3.0, 7.0, 14.0], [-4.0, 0.0, 3.0, 7.0], [-7.0, -4.0, 0.0, 8.0], [-5.0, -1.0, 2.0, 5.0]], figure: [0, 2, 0, 1, 3, 1, 2, 1], air: 620.0 },
        "tragic_drama" => Tune { root: 45.0, chords: [[0.0, 3.0, 7.0, 12.0], [-4.0, 0.0, 3.0, 8.0], [3.0, 7.0, 10.0, 15.0], [-2.0, 2.0, 5.0, 10.0]], figure: [0, 1, 2, 1, 3, 2, 1, 2], air: 560.0 },
        "riddle" => Tune { root: 49.0, chords: [[0.0, 3.0, 7.0, 10.0], [0.0, 3.0, 6.0, 10.0], [-4.0, 0.0, 3.0, 8.0], [-2.0, 1.0, 5.0, 10.0]], figure: [0, 3, 1, 3, 0, 2, 1, 3], air: 680.0 },
        "verdict" => Tune { root: 55.0, chords: [[0.0, 4.0, 7.0, 9.0], [-3.0, 0.0, 4.0, 9.0], [-7.0, -3.0, 0.0, 5.0], [-5.0, -1.0, 2.0, 7.0]], figure: [0, 1, 2, 3, 2, 1, 2, 1], air: 1100.0 },
        "countdown" => Tune { root: 52.0, chords: [[0.0, 3.0, 7.0, 12.0], [-4.0, 0.0, 3.0, 7.0], [-2.0, 2.0, 5.0, 10.0], [0.0, 3.0, 7.0, 10.0]], figure: [0, 0, 2, 1, 0, 0, 3, 2], air: 860.0 },
        "science_wonder" => Tune { root: 53.0, chords: [[0.0, 4.0, 7.0, 14.0], [-5.0, -1.0, 2.0, 7.0], [-3.0, 0.0, 4.0, 9.0], [-7.0, -3.0, 0.0, 7.0]], figure: [0, 2, 3, 2, 1, 2, 3, 1], air: 980.0 },
        _ => Tune { root: 50.0, chords: [[0.0, 3.0, 7.0, 12.0], [-4.0, 0.0, 3.0, 8.0], [3.0, 7.0, 10.0, 15.0], [-2.0, 2.0, 5.0, 10.0]], figure: [0, 2, 1, 2, 3, 2, 1, 2], air: 760.0 },
    }
}

fn compose(score: &Score, mood: &str, total: f32) -> Bus {
    let frames = (total * SR) as usize;
    let (mut dry, mut wet): (Bus, Bus) = (vec![[0.0; 2]; frames], vec![[0.0; 2]; frames]);
    let t = tune(mood);
    let beat = 60.0 / score.bpm;
    let bar = beat * 4.0;
    let mut noise = Noise(0x9E37_79B9);
    let level = |s: f32| score.acts.iter().rev().find(|(a, _)| *a <= s + 0.05).map_or(0.6, |(_, v)| *v);
    // Un instante de silencio antes del giro hace que el golpe pese.
    let gaps: Vec<f32> = score.cues.iter().filter(|c| c.kind == "impact" && c.t > 1.0).map(|c| c.t).collect();
    let bars = (total / bar).ceil() as usize;
    for b in 0..bars {
        let start = b as f32 * bar;
        let force = level(start + beat);
        let chord = t.chords[b % 4];
        let notes: Vec<f32> = chord.iter().map(|c| t.root + c).collect();
        pad(&mut wet, start, bar, &notes, t.air * (0.7 + 0.7 * force), 0.55 + 0.25 * force);
        let low = notes[0] - 12.0;
        let low = if low < 33.0 { low + 12.0 } else { low };
        if force > 0.42 {
            for (step, length) in if force > 0.75 { vec![(0.0, 0.9), (1.5, 0.4), (2.0, 0.9), (3.5, 0.4)] } else { vec![(0.0, 1.8), (2.5, 1.2)] } {
                bass(&mut dry, start + step * beat, length * beat, low, 0.55 + 0.35 * force);
            }
        } else {
            bass(&mut dry, start, bar * 0.92, low, 0.42);
        }
        let split = if force > 0.80 { 4 } else { 2 };
        for step in 0..4 * split {
            let when = start + step as f32 * beat / split as f32 + noise.next() * 0.004;
            if gaps.iter().any(|g| when > g - 0.42 && when < *g) {
                continue;
            }
            let here = level(when);
            let accent = if step % split == 0 {
                1.0
            } else if step % 2 == 0 {
                0.74
            } else {
                0.58
            };
            let tone = notes[t.figure[step % 8]] + if (step / 8) % 2 == 1 { 12.0 } else { 0.0 };
            if here > 0.55 {
                staccato(&mut wet, when, tone, accent * (0.40 + 0.40 * here), if step % 2 == 0 { -0.35 } else { 0.35 }, &mut noise);
                if step % 2 == 1 || split == 4 {
                    shaker(&mut dry, when, accent * here * 0.8, 0.5, &mut noise);
                }
            } else if step % split == 0 {
                felt(&mut wet, when, tone + 12.0, accent * 0.62, 0.25, &mut noise);
            }
        }
        if force > 0.55 && !gaps.iter().any(|g| start > g - 0.42 && start < *g) {
            drum(&mut wet, start, 0.26 + 0.24 * force, 190.0, 72.0, 0.36, -0.15, &mut noise);
            if force > 0.70 {
                drum(&mut wet, start + beat * 2.0, 0.22 + 0.18 * force, 220.0, 88.0, 0.28, 0.2, &mut noise);
            }
            if force > 0.86 {
                for step in [2.75, 3.5] {
                    drum(&mut wet, start + beat * step, 0.26, 300.0, 130.0, 0.16, 0.35, &mut noise);
                }
            }
        }
    }
    let hall = reverb(&wet, 0.80, 0.32);
    for ((d, w), h) in dry.iter_mut().zip(&wet).zip(&hall) {
        for k in 0..2 {
            d[k] += w[k] * 0.82 + h[k] * 0.62;
        }
    }
    dry
}

// ---------- Mezcla ----------

/// Sonoridad integrada según ITU-R BS.1770, con las dos puertas.
pub fn loudness(bus: &Bus) -> f32 {
    let mut weighted = vec![0f64; bus.len()];
    for side in 0..2 {
        let stages = [([1.53512485958697, -2.69169618940638, 1.19839281085285], [-1.69065929318241, 0.73248077421585]), ([1.0, -2.0, 1.0], [-1.99004745483398, 0.99007225036621])];
        let mut memory = [[0f64; 2]; 2];
        for (n, frame) in bus.iter().enumerate() {
            let mut x = frame[side] as f64;
            for ((b, a), m) in stages.iter().zip(&mut memory) {
                let y = b[0] * x + m[0];
                m[0] = b[1] * x - a[0] * y + m[1];
                m[1] = b[2] * x - a[1] * y;
                x = y;
            }
            weighted[n] += x * x;
        }
    }
    let (block, hop) = ((0.4 * SR) as usize, (0.1 * SR) as usize);
    let powers: Vec<f64> =
        (0..weighted.len().saturating_sub(block) / hop + 1).map(|i| weighted[(i * hop).min(weighted.len())..(i * hop + block).min(weighted.len())].iter().sum::<f64>() / block as f64).collect();
    let level = |p: f64| -0.691 + 10.0 * p.max(1e-12).log10();
    let mean = |gate: f64| {
        let loud: Vec<f64> = powers.iter().copied().filter(|p| level(*p) > gate).collect();
        loud.iter().sum::<f64>() / loud.len().max(1) as f64
    };
    level(mean(level(mean(-70.0)) - 10.0)) as f32
}

/// Limitador con anticipación: baja la ganancia antes del pico, no encima.
fn limit(bus: &mut Bus, ceiling: f32) {
    let ahead = (0.004 * SR) as usize;
    let need: Vec<f32> = bus
        .iter()
        .map(|f| {
            let p = f[0].abs().max(f[1].abs());
            if p > ceiling { ceiling / p } else { 1.0 }
        })
        .collect();
    let mut hold = need.clone();
    let mut queue: std::collections::VecDeque<usize> = Default::default();
    for n in (0..need.len()).rev() {
        while queue.back().is_some_and(|i| need[*i] >= need[n]) {
            queue.pop_back();
        }
        queue.push_back(n);
        while queue.front().is_some_and(|i| *i > n + ahead) {
            queue.pop_front();
        }
        hold[n] = need[queue[0]];
    }
    let (mut gain, release) = (1.0f32, 1.0 - (-1.0 / (0.09 * SR)).exp());
    let attack = 1.0 - (-1.0 / (0.0011 * SR)).exp();
    for (frame, target) in bus.iter_mut().zip(hold) {
        gain += (target - gain) * if target < gain { attack } else { release };
        for s in frame {
            *s = (*s * gain).clamp(-ceiling, ceiling);
        }
    }
}

fn rms(bus: &Bus) -> f32 {
    let loud: Vec<f32> = bus.chunks(4800).map(|c| c.iter().map(|f| f[0] * f[0] + f[1] * f[1]).sum::<f32>() / (2 * c.len()) as f32).filter(|p| *p > 1e-6).collect();
    (loud.iter().sum::<f32>() / loud.len().max(1) as f32).sqrt()
}

/// Nivel sin los graves que un móvil no reproduce: con él se equilibra la música frente a la voz.
fn presence(bus: &Bus) -> f32 {
    let k = 1.0 - (-TAU * 260.0 / SR).exp();
    let mut low = [0.0f32; 2];
    rms(&bus
        .iter()
        .map(|f| {
            [0, 1].map(|c| {
                low[c] += (f[c] - low[c]) * k;
                f[c] - low[c]
            })
        })
        .collect())
}

pub fn decode(path: &Path) -> Res<Bus> {
    let raw = run(command("ffmpeg").args(["-v", "error", "-i"]).arg(path).args(["-f", "f32le", "-ac", "2", "-ar", "48000", "-"]))?;
    Ok(raw.as_chunks::<8>().0.iter().map(|c| [f32::from_le_bytes([c[0], c[1], c[2], c[3]]), f32::from_le_bytes([c[4], c[5], c[6], c[7]])]).collect())
}

fn own_music(mood: &str) -> Option<PathBuf> {
    let folder = root().join("assets/music").join(if mood.is_empty() { "epic_history" } else { mood });
    let mut files: Vec<PathBuf> =
        std::fs::read_dir(folder).ok()?.flatten().map(|f| f.path()).filter(|p| p.extension().is_some_and(|e| ["mp3", "wav", "ogg", "m4a", "flac"].iter().any(|x| e.eq_ignore_ascii_case(x)))).collect();
    files.sort();
    files.into_iter().next()
}

fn own_effect(kind: &str) -> Option<PathBuf> {
    ["wav", "mp3", "ogg"].iter().map(|e| root().join(format!("assets/sfx/{kind}.{e}"))).find(|p| p.is_file())
}

pub fn background(key: &str) -> PathBuf {
    root().join(format!("assets/sonidos/{key}.mp3"))
}

/// Un ambiente bajo sus escenas: asoma un instante antes del corte, se aparta para la voz y se va cuando llega la siguiente. Si la
/// grabación es más corta, da otra vuelta sin que se note la costura. `open` guarda cuánto se oye en cada momento.
fn lay(bus: &mut Bus, open: &mut [f32], sample: &Bus, a: f32, b: f32, gain: f32) {
    let (from, to) = ((a - 0.35).max(0.0), b + 0.45);
    let seam = ((0.6 * SR) as usize).min(sample.len() / 4);
    let turn = (sample.len() - seam).max(1);
    for n in 0..((to - from) * SR) as usize {
        let Some(slot) = bus.get_mut((from * SR) as usize + n) else { break };
        let (s, left) = (n as f32 / SR, to - from - n as f32 / SR);
        let fade = (s / 0.5).min(1.0) * (left / 0.8).clamp(0.0, 1.0);
        let peek = 1.0 + 0.45 * (1.0 - ((s - 0.6) / 0.7).clamp(0.0, 1.0));
        let i = n % turn;
        let mut v = sample[i];
        if n >= turn && i < seam {
            let k = i as f32 / seam as f32;
            v = [0, 1].map(|c| v[c] * k.sqrt() + sample[turn + i][c] * (1.0 - k).sqrt());
        }
        let near = &mut open[(from * SR) as usize + n];
        *near = near.max(fade);
        (0..2).for_each(|c| slot[c] += v[c] * fade * peek * gain);
    }
}

/// Voz, música, ambientes y efectos en un WAV de 48 kHz a -14 LUFS. Ni la música ni los ambientes se apagan al final: el video se
/// repite solo y un fundido avisaría de que se ha acabado.
pub fn mixdown(narration: &Path, score: &Score, mood: &str, total: f32, with_music: bool, beds: &[(String, f32, f32)], target: &Path) -> Res<()> {
    let mut voice = decode(narration)?;
    let frames = (total * SR) as usize;
    voice.resize(frames, [0.0; 2]);
    let t = tune(mood);
    let mut noise = Noise(0x51F1_5EED);
    let (mut dry, mut wet): (Bus, Bus) = (vec![[0.0; 2]; frames], vec![[0.0; 2]; frames]);
    let mut samples: std::collections::HashMap<&str, Option<Bus>> = Default::default();
    for cue in &score.cues {
        match samples.entry(cue.kind).or_insert_with(|| own_effect(cue.kind).and_then(|p| decode(&p).ok())) {
            Some(own) => {
                // El golpe de la muestra, no su principio, cae sobre la acción.
                let peak = own.chunks(480).map(|c| c.iter().map(|f| f[0].abs().max(f[1].abs())).fold(0.0, f32::max)).enumerate().max_by(|a, b| a.1.total_cmp(&b.1));
                let (lead, top) = peak.map_or((0, 1.0), |(i, v)| (i * 480, v.max(0.05)));
                mix(&mut dry, at(cue.t) - lead as isize, own.len(), |n| own[n].map(|v| v / top * 0.55 * cue.gain));
            }
            None => effect(&mut dry, &mut wet, cue, t.root, &mut noise),
        }
    }
    let hall = reverb(&wet, 0.86, 0.26);
    let music = if !with_music {
        vec![[0.0; 2]; frames]
    } else if let Some(track) = own_music(mood) {
        let track = decode(&track)?;
        (0..frames).map(|n| track[n % track.len().max(1)]).collect()
    } else {
        compose(score, mood, total)
    };

    let base = rms(&voice).max(0.02);
    let clear = presence(&voice).max(0.01);
    let tame = |bus: &Bus, ratio: f32| clear * ratio / presence(bus).max(1e-4);
    // Con la voz, la música queda unos 17 dB por debajo; en las pausas sube sola.
    let (music_gain, effect_gain) = (tame(&music, 0.34), 0.62 * base / 0.12);
    let (mut air, mut open): (Bus, Vec<f32>) = (vec![[0.0; 2]; frames], vec![0.0; frames]);
    for (key, a, b) in beds {
        match decode(&background(key)) {
            Ok(sample) if sample.len() > 4800 => lay(&mut air, &mut open, &sample, *a, *b, tame(&sample, 0.24)),
            Ok(_) => {}
            Err(e) => eprintln!("Sin el sonido de fondo «{key}»: {e}"),
        }
    }
    let (mut envelope, fade) = (0.0f32, 0.05);
    let up = 1.0 - (-1.0 / (0.018 * SR)).exp();
    let down = 1.0 - (-1.0 / (0.34 * SR)).exp();
    let mut out: Bus = Vec::with_capacity(frames);
    for n in 0..frames {
        let v = voice[n];
        let loud = (v[0].abs().max(v[1].abs()) / (base * 1.6)).min(1.0);
        envelope += (loud - envelope) * if loud > envelope { up } else { down };
        let duck = envelope.powf(0.6);
        let end = ((total - n as f32 / SR) / fade).clamp(0.0, 1.0);
        let start = (n as f32 / SR / 0.02).min(1.0);
        let (tune, room) = (music_gain * (1.0 - 0.60 * duck) * (1.0 - 0.35 * open[n]) * end * start, (1.0 - 0.50 * duck) * end * start);
        out.push([0, 1].map(|k| v[k] + music[n][k] * tune + air[n][k] * room + (dry[n][k] + wet[n][k] * 0.8 + hall[n][k] * 0.7) * effect_gain * (1.0 - 0.28 * duck) * end));
    }
    for _ in 0..2 {
        let gain = 10f32.powf((-14.0 - loudness(&out)) / 20.0);
        out.iter_mut().flatten().for_each(|s| *s *= gain);
        limit(&mut out, 0.79);
    }
    save(&out, target)
}

fn save(bus: &Bus, path: &Path) -> Res<()> {
    let data = (bus.len() * 8) as u32;
    let mut bytes = Vec::with_capacity(data as usize + 44);
    bytes.extend(b"RIFF");
    bytes.extend((36 + data).to_le_bytes());
    bytes.extend(b"WAVEfmt ");
    bytes.extend(16u32.to_le_bytes());
    bytes.extend(3u16.to_le_bytes()); // coma flotante
    bytes.extend(2u16.to_le_bytes());
    bytes.extend((SR as u32).to_le_bytes());
    bytes.extend((SR as u32 * 8).to_le_bytes());
    bytes.extend(8u16.to_le_bytes());
    bytes.extend(32u16.to_le_bytes());
    bytes.extend(b"data");
    bytes.extend(data.to_le_bytes());
    bus.iter().flatten().for_each(|s| bytes.extend(s.to_le_bytes()));
    write_atomic(path, &bytes)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn tone(level: f32) -> Bus {
        (0..(5.0 * SR) as usize).map(|n| [level * (TAU * 997.0 * n as f32 / SR).sin(); 2]).collect()
    }

    #[test]
    fn loudness_follows_the_standard() {
        // Referencia de EBU Tech 3341: 1 kHz estéreo a -23 dBFS mide -23 LUFS.
        assert!((loudness(&tone(10f32.powf(-23.0 / 20.0))) + 23.0).abs() < 0.15);
    }

    #[test]
    fn the_limiter_respects_the_ceiling() {
        let mut bus = tone(0.3);
        bus[100_000] = [1.8, -1.8];
        limit(&mut bus, 0.79);
        assert!(bus.iter().flatten().all(|s| s.abs() <= 0.7901));
        assert!((bus[10_000][0].abs() - tone(0.3)[10_000][0].abs()).abs() < 1e-3);
    }

    #[test]
    fn a_background_comes_before_its_scene_and_leaves_with_it() {
        let sample: Bus = (0..(3.0 * SR) as usize).map(|n| [0.2 * (TAU * 220.0 * n as f32 / SR).sin(); 2]).collect();
        let (mut bus, mut open) = (vec![[0.0; 2]; (20.0 * SR) as usize], vec![0.0; (20.0 * SR) as usize]);
        lay(&mut bus, &mut open, &sample, 5.0, 14.0, 1.0);
        let heard = |a: f32, b: f32| bus[(a * SR) as usize..(b * SR) as usize].iter().map(|f| f[0].abs()).fold(0.0, f32::max);
        assert_eq!((heard(0.0, 4.6), heard(14.5, 20.0)), (0.0, 0.0));
        assert!(heard(4.9, 5.4) > heard(8.0, 10.0), "asoma y luego se aparta");
        assert!((7..13).all(|s| heard(s as f32, s as f32 + 1.0) > 0.15), "dura más que la grabación: da otra vuelta");
        let jump = bus.windows(2).map(|w| (w[1][0] - w[0][0]).abs()).fold(0.0, f32::max);
        assert!(jump < 0.02, "se oye la costura: {jump}");
        assert_eq!((open[(4.0 * SR) as usize], open[(9.0 * SR) as usize]), (0.0, 1.0));
    }

    #[test]
    fn every_mood_plays_without_noise_bursts() {
        for mood in ["epic_history", "mystery_intrigue", "tragic_drama", "science_wonder", "riddle", "verdict", "countdown"] {
            let kinds = ["impact", "whoosh", "whoosh_short", "whoosh_deep", "whoosh_soft", "shimmer", "drop", "ping", "tick", "count", "riser", "impact_soft"];
            let score = Score {
                json: Default::default(),
                shots: vec![],
                cues: kinds.iter().enumerate().map(|(i, kind)| Cue { t: i as f32 * 0.8, kind, gain: 1.0 }).collect(),
                acts: vec![(0.0, 0.9), (6.0, 0.4)],
                bpm: 90.0,
            };
            let bus = compose(&score, mood, 10.0);
            assert!(bus.iter().flatten().all(|s| s.is_finite() && s.abs() < 6.0), "{mood}");
            assert!(rms(&bus) > 0.01, "{mood} suena vacío");
        }
    }
}
