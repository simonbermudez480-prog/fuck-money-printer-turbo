/* Motor de vídeo. La misma clase dibuja la vista previa de la aplicación y el archivo final. */
import {VERTEX, PHOTO, PRINT, MAP, POST} from './shaders.js';

const clamp = (x, a = 0, b = 1) => Math.min(b, Math.max(a, x));
const mix = (a, b, u) => a + (b - a) * u;
const EASE = {
  linear: x => clamp(x),
  glide: x => { x = clamp(x); return x * x * x * (x * (6 * x - 15) + 10); },
  // Entra con impulso y no llega a detenerse: un plano corto nunca se ve quieto.
  drift: x => mix(1 - (1 - clamp(x)) ** 3.4, x, .62),
  out: x => 1 - (1 - clamp(x)) ** 3.6,
  back: x => { x = clamp(x) - 1; return 1 + 2.7 * x ** 3 + 1.7 * x ** 2; },
};
const TRANSITION = {cut: 0, whip: 1, through: 2, leak: 3, ink: 4, black: 5};
const SANS = 'Archivo, Bahnschrift, "Segoe UI", sans-serif';
const SERIF = '"Instrument Serif", Georgia, serif';
const canvas2d = (w, h) => new OffscreenCanvas(Math.max(1, Math.ceil(w)), Math.max(1, Math.ceil(h)));

/* ---------- WebGL ---------- */
class Gpu {
  constructor(w, h) {
    this.w = w; this.h = h;
    this.canvas = canvas2d(w, h);
    const gl = this.gl = this.canvas.getContext('webgl2', {alpha: false, antialias: false, depth: false, powerPreference: 'high-performance'});
    if (!gl) throw new Error('Este equipo no ofrece WebGL 2');
    gl.bindBuffer(gl.ARRAY_BUFFER, gl.createBuffer());
    gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 3, -1, -1, 3]), gl.STATIC_DRAW);
    gl.enableVertexAttribArray(0);
    gl.vertexAttribPointer(0, 2, gl.FLOAT, false, 0, 0);
    gl.viewport(0, 0, w, h);
    this.programs = Object.fromEntries(Object.entries({photo: PHOTO, print: PRINT, map: MAP, post: POST}).map(([k, src]) => [k, this.program(src)]));
    this.layers = [this.target(), this.target()];
    this.blank = this.texture(1, 1);
  }
  program(source) {
    const gl = this.gl, p = gl.createProgram();
    for (const [type, text] of [[gl.VERTEX_SHADER, VERTEX], [gl.FRAGMENT_SHADER, source]]) {
      const s = gl.createShader(type);
      gl.shaderSource(s, text);
      gl.compileShader(s);
      if (!gl.getShaderParameter(s, gl.COMPILE_STATUS)) throw new Error(gl.getShaderInfoLog(s));
      gl.attachShader(p, s);
    }
    gl.bindAttribLocation(p, 0, 'p');
    gl.linkProgram(p);
    if (!gl.getProgramParameter(p, gl.LINK_STATUS)) throw new Error(gl.getProgramInfoLog(p));
    const at = {};
    for (let i = 0; i < gl.getProgramParameter(p, gl.ACTIVE_UNIFORMS); i++) {
      const u = gl.getActiveUniform(p, i);
      at[u.name] = gl.getUniformLocation(p, u.name);
    }
    return {p, at};
  }
  texture(w, h) {
    const gl = this.gl, t = gl.createTexture();
    gl.bindTexture(gl.TEXTURE_2D, t);
    gl.texStorage2D(gl.TEXTURE_2D, Math.floor(Math.log2(Math.max(w, h))) + 1, gl.RGBA8, w, h);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR_MIPMAP_LINEAR);
    for (const side of [gl.TEXTURE_WRAP_S, gl.TEXTURE_WRAP_T]) gl.texParameteri(gl.TEXTURE_2D, side, gl.MIRRORED_REPEAT);
    return t;
  }
  upload(source) {
    const gl = this.gl, t = this.texture(source.width, source.height);
    gl.texSubImage2D(gl.TEXTURE_2D, 0, 0, 0, source.width, source.height, gl.RGBA, gl.UNSIGNED_BYTE, source);
    gl.generateMipmap(gl.TEXTURE_2D);
    return t;
  }
  uploadLevels(sheets) {
    const gl = this.gl, t = gl.createTexture(), {width, height} = sheets[0];
    gl.bindTexture(gl.TEXTURE_2D_ARRAY, t);
    gl.texStorage3D(gl.TEXTURE_2D_ARRAY, 1, gl.RGBA8, width, height, sheets.length);
    sheets.forEach((s, i) => gl.texSubImage3D(gl.TEXTURE_2D_ARRAY, 0, 0, 0, i, width, height, 1, gl.RGBA, gl.UNSIGNED_BYTE, s));
    gl.texParameteri(gl.TEXTURE_2D_ARRAY, gl.TEXTURE_MIN_FILTER, gl.LINEAR);
    for (const side of [gl.TEXTURE_WRAP_S, gl.TEXTURE_WRAP_T]) gl.texParameteri(gl.TEXTURE_2D_ARRAY, side, gl.CLAMP_TO_EDGE);
    return t;
  }
  target() {
    const gl = this.gl, texture = this.texture(this.w, this.h), frame = gl.createFramebuffer();
    gl.bindFramebuffer(gl.FRAMEBUFFER, frame);
    gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, texture, 0);
    return {texture, frame};
  }
  /* Los valores con textura se escriben {tex}; los números y vectores, tal cual. */
  pass(name, target, values) {
    const gl = this.gl, {p, at} = this.programs[name];
    gl.useProgram(p);
    let unit = 0;
    for (const [key, v] of Object.entries({res: [this.w, this.h], ...values})) {
      if (at[key] === undefined) continue;
      if (typeof v === 'number') gl.uniform1f(at[key], v);
      else if (Array.isArray(v)) gl[`uniform${v.length}f`](at[key], ...v);
      else {
        gl.activeTexture(gl.TEXTURE0 + unit);
        gl.bindTexture(v.array ? gl.TEXTURE_2D_ARRAY : gl.TEXTURE_2D, v.tex);
        gl.uniform1i(at[key], unit++);
      }
    }
    gl.bindFramebuffer(gl.FRAMEBUFFER, target ? target.frame : null);
    gl.drawArrays(gl.TRIANGLES, 0, 3);
    if (target) {
      gl.activeTexture(gl.TEXTURE0);
      gl.bindTexture(gl.TEXTURE_2D, target.texture);
      gl.generateMipmap(gl.TEXTURE_2D);
    }
  }
}

/* ---------- Video dentro del video ---------- */
/* Descodifica un clip fotograma a fotograma. En el montaje cada instante enseña siempre el mismo; en la vista previa, el más cercano. */
class Reel {
  static AHEAD = 10;
  constructor(meta) {
    Object.assign(this, {meta, chunks: [], ready: new Map(), next: 0, waiting: [], drained: false});
  }
  async open() {
    const response = await fetch(this.meta.src);
    if (!response.ok) throw new Error(`No se pudo leer ${this.meta.src}`);
    const bytes = new Uint8Array(await response.arrayBuffer()), starts = [];
    // Cada fotograma empieza por un delimitador (00 00 00 01 09); los de tipo 5 se entienden sin los anteriores.
    for (let i = 0; i + 4 < bytes.length; i++) if (!bytes[i] && !bytes[i + 1] && !bytes[i + 2] && bytes[i + 3] === 1 && bytes[i + 4] === 9) starts.push(i);
    const whole = data => { for (let i = 0; i + 3 < Math.min(data.length, 400); i++) if (!data[i] && !data[i + 1] && data[i + 2] === 1 && (data[i + 3] & 31) === 5) return true; return false; };
    this.chunks = starts.map((a, n) => { const data = bytes.subarray(a, starts[n + 1] ?? bytes.length); return {data, key: whole(data)}; });
    if (!this.chunks[0]?.key) throw new Error('El video de una escena no se puede leer');
    this.decoder = new VideoDecoder({output: frame => this.keep(frame), error: e => { this.failure = e; this.wake(); }});
    this.start(0);
    return this;
  }
  start(n) {
    this.decoder.reset();
    // Por software: siempre da los mismos fotogramas y no depende del chip.
    this.decoder.configure({codec: 'avc1.640033', optimizeForLatency: true, hardwareAcceleration: 'prefer-software'});
    for (const frame of this.ready.values()) frame.close();
    this.ready.clear();
    this.drained = false;
    while (n && !this.chunks[n].key) n--;
    this.next = n;
  }
  keep(frame) {
    const n = Math.round(frame.timestamp / 1000);
    if (n < this.wish - 1) frame.close();
    else this.ready.set(n, frame);
    this.wake();
  }
  wake() { this.waiting.splice(0).forEach(done => done()); }
  /* Pide el fotograma n y unos cuantos más; suelta los que ya pasaron. */
  want(n) {
    n = this.wish = clamp(n, 0, this.chunks.length - 1);
    for (const [k, frame] of this.ready) if (k < n) { frame.close(); this.ready.delete(k); }
    if (!this.ready.has(n) && (n >= this.next + 40 || n < this.next && (this.drained || !this.decoder.decodeQueueSize && n < this.next - Reel.AHEAD))) this.start(n);
    while (this.next < this.chunks.length && this.next <= n + Reel.AHEAD && !this.drained) {
      const {data, key} = this.chunks[this.next];
      this.decoder.decode(new EncodedVideoChunk({type: key ? 'key' : 'delta', timestamp: this.next * 1000, data}));
      this.next++;
    }
    if (this.next === this.chunks.length && !this.drained) { this.drained = true; this.decoder.flush().catch(() => {}); }
    return n;
  }
  async settle(n) {
    n = this.want(n);
    for (const since = performance.now(); !this.ready.has(n);) {
      if (this.failure) throw this.failure;
      if (performance.now() - since > 15000) throw new Error('El video de una escena dejó de responder');
      await new Promise(done => { this.waiting.push(done); setTimeout(done, 250); });
      if (!this.ready.has(n) && performance.now() - since > 1500 && !this.decoder.decodeQueueSize) { this.start(n); this.want(n); }
    }
  }
  /* El fotograma que toca o el más cercano que haya. */
  get(n) {
    if (this.ready.has(n)) return [n, this.ready.get(n)];
    let best = null;
    for (const k of this.ready.keys()) if (best === null || Math.abs(k - n) < Math.abs(best - n)) best = k;
    return best === null ? null : [best, this.ready.get(best)];
  }
  close() {
    for (const frame of this.ready.values()) frame.close();
    this.ready.clear();
    if (this.decoder?.state !== 'closed') this.decoder?.close();
  }
}

/* ---------- Tipografía ---------- */
const probe = canvas2d(8, 8).getContext('2d');
const STYLES = {
  caption: size => ({font: `760 ${size}px ${SANS}`, stretch: 'normal', spacing: -.012}),
  title: size => ({font: `820 ${size}px ${SANS}`, stretch: 'semi-condensed', spacing: -.026}),
  label: size => ({font: `640 ${size}px ${SANS}`, stretch: 'normal', spacing: .002}),
  giant: size => ({font: `860 ${size}px ${SANS}`, stretch: 'condensed', spacing: -.035}),
  accent: size => ({font: `italic 400 ${size}px ${SERIF}`, stretch: 'normal', spacing: -.018}),
};
function face(ctx, style, size) {
  const s = STYLES[style](size);
  ctx.font = s.font;
  ctx.fontStretch = s.stretch;
  ctx.letterSpacing = `${size * s.spacing}px`;
  ctx.textBaseline = 'alphabetic';
}
const LOOSE = new Set('el la los las un una unos unas de del al a en con por para que y e o u su sus se le lo es fue sin como no más muy'.split(' '));
const words = text => (Array.isArray(text) ? text : String(text).trim().split(/\s+/).map(t => ({t})));

/* Reparte palabras en líneas equilibradas al mayor cuerpo que cabe; la palabra clave va en serif cursiva. */
function typeset(text, {style = 'title', size, min = 40, width, lines: limit = 2, leading = 1, height = Infinity, accent = 1.16}) {
  const list = words(text);
  for (let px = size; px >= min; px -= 4) {
    const boxes = list.map(w => {
      const s = w.key ? 'accent' : style, k = w.key ? px * accent : px;
      face(probe, s, k);
      return {...w, style: s, size: k, w: probe.measureText(w.t).width};
    });
    face(probe, style, px);
    // El espacio de estas letras tan gruesas es muy estrecho: «El exdictador» se leía «Elexdictador».
    const gap = Math.max(probe.measureText('n n').width - probe.measureText('nn').width, px * .265);
    const span = (i, j) => boxes.slice(i, j).reduce((a, b) => a + b.w, 0) + gap * (j - i - 1);
    for (let n = 1; n <= Math.min(limit, list.length) && n * px * leading <= height; n++) {
      const best = Array.from({length: n + 1}, () => Array(list.length + 1).fill(null)), ideal = span(0, list.length) / n;
      best[0][0] = {cost: 0, cuts: []};
      for (let line = 1; line <= n; line++) for (let j = line; j <= list.length; j++) for (let i = line - 1; i < j; i++) {
        const before = best[line - 1][i], s = span(i, j);
        if (!before || s > width) continue;
        const loose = j < list.length && LOOSE.has(list[j - 1].t.toLowerCase());
        const cost = before.cost + ((s - ideal) / width) ** 2 + (loose ? .2 : 0);
        if (!best[line][j] || cost < best[line][j].cost) best[line][j] = {cost, cuts: [...before.cuts, j]};
      }
      const found = best[n][list.length];
      if (!found) continue;
      let from = 0;
      const rows = found.cuts.map(to => {
        let x = 0;
        const row = boxes.slice(from, to).map(b => { const placed = {...b, x}; x += b.w + gap; return placed; });
        from = to;
        return {words: row, w: x - gap};
      });
      return {rows, size: px, step: px * leading, h: n * px * leading, w: Math.max(...rows.map(r => r.w))};
    }
  }
  return null;
}

/* Cada palabra se pinta una sola vez con su sombra y luego se mueve como una imagen. */
function sprite(box, color, shade) {
  const over = 1.25, pad = box.size * .42, up = box.size * 1.02;
  const c = canvas2d((box.w + pad * 2) * over, (box.size * 1.42 + pad * 2) * over), x = c.getContext('2d');
  x.scale(over, over);
  face(x, box.style, box.size);
  x.fillStyle = color;
  for (const [blur, alpha, drop] of shade) {
    x.shadowColor = `rgba(4,6,10,${alpha})`;
    x.shadowBlur = blur * over;
    x.shadowOffsetY = drop * over;
    x.fillText(box.t, pad, pad + up);
  }
  x.shadowColor = 'transparent';
  x.fillText(box.t, pad, pad + up);
  return {c, pad, up, w: c.width / over, h: c.height / over};
}
const SHADE = [[30, .55, 6], [7, .62, 2]];
const DEEP = [[34, .75, 5], [13, .85, 2], [5, .9, 1]]; // la palabra clave va en ámbar y trazo fino: sobre piedra o arena se perdía
const number = n => new Intl.NumberFormat('es-ES', {useGrouping: 'always', maximumFractionDigits: 1}).format(n);

/* ---------- Película ---------- */
export class Film {
  constructor(score, {scale = 1, canvas = null} = {}) {
    this.score = score;
    this.scale = scale;
    this.W = score.w; this.H = score.h;
    this.tall = this.H > this.W;
    const w = Math.round(this.W * scale / 2) * 2, h = Math.round(this.H * scale / 2) * 2;
    this.gpu = new Gpu(w, h);
    this.canvas = canvas || canvas2d(w, h);
    this.canvas.width = w; this.canvas.height = h;
    this.ctx = this.canvas.getContext('2d', {alpha: false});
    this.pictures = new Map();
    this.sheets = new Map();
    this.accent = score.accent;
    this.left = this.tall ? 74 : 110;
    this.top = this.tall ? 236 : 96;
  }
  async open(t = 0) {
    await Promise.all(['760 60px Archivo', 'italic 60px "Instrument Serif"'].map(f => document.fonts.load(f, 'Áñ19¿')));
    await this.prepare(t);
    return this;
  }
  dispose() {
    for (const {reel} of this.pictures.values()) reel?.close();
    this.gpu.gl.getExtension('WEBGL_lose_context')?.loseContext();
    this.pictures.clear();
    this.sheets.clear();
  }

  /* Carga las fotos de los próximos segundos y libera las que quedan lejos. */
  async prepare(t, ahead = 4) {
    const near = this.score.shots.filter(s => s.b > t - 1 && s.a < t + ahead), gl = this.gpu.gl;
    const photos = new Set(near.flatMap(s => s.photo ? [s.photo] : [])), maps = new Map(near.filter(s => s.map).map(s => [s.map.id, s.map]));
    for (const [id, entry] of this.pictures) if (!photos.has(id) && (this.pictures.size > 7 || entry.reel) && entry.img) {
      entry.reel?.close();
      gl.deleteTexture(entry.img);
      gl.deleteTexture(entry.dep);
      this.pictures.delete(id);
    }
    for (const [id, entry] of this.sheets) if (!maps.has(id) && entry.tex) {
      gl.deleteTexture(entry.tex);
      this.sheets.delete(id);
    }
    const bitmap = async src => {
      const response = await fetch(src);
      if (!response.ok) throw new Error(`No se pudo leer ${src}`);
      return createImageBitmap(await response.blob(), {colorSpaceConversion: 'none'});
    };
    const load = (store, id, make) => {
      if (!store.has(id)) {
        const entry = {};
        entry.ready = make(entry).catch(e => { store.delete(id); throw e; });
        store.set(id, entry);
      }
      return store.get(id).ready;
    };
    await Promise.all([
      ...[...photos].map(id => load(this.pictures, id, async entry => {
        const p = this.score.photos[id], [img, dep, reel] = await Promise.all([bitmap(p.src), bitmap(p.depth), p.clip && new Reel(p.clip).open()]);
        entry.reel = reel;
        entry.size = [img.width, img.height];
        entry.img = this.gpu.upload(img);
        entry.dep = this.gpu.upload(dep);
        img.close();
        dep.close();
      })),
      ...[...maps].map(([id, m]) => load(this.sheets, id, async entry => {
        const levels = await Promise.all(m.levels.map(bitmap));
        entry.size = [levels[0].width, levels[0].height];
        entry.tex = this.gpu.uploadLevels(levels);
        levels.forEach(l => l.close());
      })),
    ]);
  }

  /* Fotograma del clip que toca en este instante. Las transiciones enseñan un poco antes y un poco después del plano. */
  frameOf(s, t) {
    const {fps, frames} = this.score.photos[s.photo].clip;
    return clamp(Math.floor((t - s.a + (s.skip || 0) + .3) * fps), 0, frames - 1);
  }
  /* Los planos que se ven a la vez en un instante. */
  visible(t) {
    const {shots} = this.score, half = s => (s.enter?.d || 0) / 2, i = Math.max(0, shots.findLastIndex(s => s.a <= t));
    return [i && t < shots[i].a + half(shots[i]) && shots[i - 1], shots[i], shots[i + 1] && t >= shots[i + 1].a - half(shots[i + 1]) && shots[i + 1]].filter(Boolean);
  }
  /* Espera a que esté listo el fotograma exacto de cada clip a la vista: sin esto, el montaje saldría distinto cada vez. */
  async settle(t) {
    for (const s of this.visible(t)) await this.pictures.get(s.photo)?.reel?.settle(this.frameOf(s, t));
  }

  /* ---------- Imagen ---------- */
  camera(s, t) {
    const lead = (s.enter?.d || 0) / 2, c = s.cam, u = EASE[c.ease || 'drift']((t - s.a + lead) / Math.max(.1, s.b - s.a + lead * 2));
    const at = v => mix(v[0], v[1], u), hand = c.hand ?? .6, seed = s.a * 3.7;
    // Al entrar por corte la cámara asienta en unas décimas: el golpe se siente sin mover el encuadre.
    const settle = s.enter?.type === 'cut' && s.a > 0 ? .045 * (1 - EASE.out((t - s.a) / .34)) : 0;
    const snap = c.snap && t >= c.snap ? .18 * EASE.out((t - c.snap) / .30) : 0;
    return {
      u, zoom: at(c.zoom) * (1 + settle + snap), dolly: at(c.dolly), roll: at(c.roll) + .0022 * hand * Math.sin(t * .83 + seed),
      cam: [at(c.x) + .0034 * hand * (Math.sin(t * 1.07 + seed) + .5 * Math.sin(t * 2.31 + seed * 2)),
        at(c.y) + .0026 * hand * (Math.cos(t * .91 + seed) + .5 * Math.sin(t * 1.93 + seed))],
      foc: [mix(c.from[0], c.to[0], u), mix(c.from[1], c.to[1], u)],
    };
  }
  /* El encuadre nunca enseña el borde de la foto, ni con el desplazamiento de la profundidad. */
  frame(foc, zoom, size, cam) {
    const ra = this.W / this.H, ia = size[0] / size[1], s = ra > ia ? [1, ia / ra] : [ra / ia, 1];
    return foc.map((f, i) => {
      const half = Math.min(.5, s[i] / zoom / 2 + Math.abs(cam[i]) * s[i] * .5);
      return clamp(f, half, 1 - half);
    });
  }
  empty(target, t) {
    const none = {tex: this.gpu.blank};
    this.gpu.pass('photo', target, {t, img: none, dep: none, ttl: none, isz: [1, 1], zoom: 1, foc: [.5, .5], cam: [0, 0], behind: [0, 0], light: 0, soft: 0, fog: 0, leak: 0, dust: 0, aged: 0, roll: 0, dolly: 0, steps: 1});
  }
  paint(s, t, target) {
    // El plano de vuelta es el primero visto al revés: en su último instante coincide con el primer fotograma del video.
    if (s.back) [s, t] = [s.twin ??= {...s, a: 0, b: s.b - s.a, enter: null, back: false}, s.b - t];
    const g = this.gpu, fx = s.fx || {}, light = s.light ?? 1, seed = (s.a * 7.3) % 5;
    if (s.kind === 'map') {
      const sheet = this.sheets.get(s.map.id);
      if (!sheet?.tex) return this.empty(target, t);
      const v = this.flight(s, t);
      return g.pass('map', target, {t, tiles: {tex: sheet.tex, array: true}, msz: sheet.size, pan: v.pan, Z: v.Z, L0: s.map.from,
        L1: s.map.from + s.map.levels.length - 1, marine: s.map.marine, clouds: v.clouds, light: light * 1.22});
    }
    const pic = this.pictures.get(s.photo), meta = this.score.photos[s.photo];
    if (!pic?.img) return this.empty(target, t);
    if (pic.reel && !s.soft) {
      const n = this.frameOf(s, t), [k, frame] = pic.reel.get(pic.reel.want(n)) || [];
      if (frame && k !== pic.at) {
        const gl = g.gl;
        gl.bindTexture(gl.TEXTURE_2D, pic.img);
        gl.texSubImage2D(gl.TEXTURE_2D, 0, 0, 0, gl.RGBA, gl.UNSIGNED_BYTE, frame);
        gl.generateMipmap(gl.TEXTURE_2D);
        pic.at = k;
      }
    }
    const c = this.camera(s, t), pivot = s.pivot ?? .5;
    const common = {t, seed, img: {tex: pic.img}, dep: {tex: pic.dep}, isz: pic.size, warm: this.score.look.warm, dust: fx.dust || 0, leak: fx.leak || 0,
      aged: fx.aged || 0, light, pivot};
    if (s.kind === 'print') {
      // Una copia en papel cae sobre la mesa; una película se proyecta, sin marco ni inclinación.
      const land = pic.reel ? 0 : 1 - EASE.out((t - s.a + .1) / .9), ia = pic.size[0] / pic.size[1], rim = pic.reel ? 0 : .0075;
      // Apaisada en vertical: se recorta un poco por los lados para que llene, en vez de quedarse en una franja.
      const {grow, entire} = s.cam, shape = this.tall && !entire ? Math.min(ia, 1.12) : ia;
      const h = Math.min(this.tall ? .262 : .335, (this.tall ? .270 : .62) / shape) * grow, w = h * shape, half = .5 / c.zoom;
      return g.pass('print', target, {...common, cam: c.cam, foc: c.foc.map(f => clamp(f, half, 1 - half)), zoom: c.zoom, crop: Math.min(1, shape / ia), size: [w + rim, h + rim], rim,
        pos: [c.cam[0] * .5, (this.tall ? -.088 : -.075) + land * .05],
        turn: pic.reel ? [0, 0, 0] : [mix(.10, -.03, c.u) + land * .22, mix(s.tilt, -s.tilt * .7, c.u), s.tilt * .10 - land * s.tilt * .35],
        sheen: mix(-.7, .8, clamp((t - s.a) / Math.max(1.6, s.b - s.a)))});
    }
    const behind = s.behind && this.behind(s, t);
    return g.pass('photo', target, {...common, zoom: c.zoom, dolly: c.dolly, roll: c.roll, cam: c.cam, foc: this.frame(c.foc, c.zoom, pic.size, c.cam),
      steps: 24, dof: fx.dof ?? 1.4, focal: s.rack ? mix(meta.far ?? .1, pivot, EASE.glide((t - s.a) / .9)) : pivot, fog: fx.fog || 0, soft: s.soft || 0,
      ttl: {tex: behind?.tex || g.blank}, box: behind?.box || [0, 0, 1, 1], behind: [s.behind?.depth || 0, behind?.alpha || 0]});
  }

  /* Acercamiento a velocidad visual constante, con las nubes a mitad de camino. */
  flight(s, t) {
    const m = s.map, u = clamp((t - s.a + (s.enter?.d || 0) / 2) / Math.max(.5, m.land)), e = EASE.glide(u), away = 1 - EASE.glide(u * 1.25);
    const from = m.origin || [0, 0];
    return {e, Z: mix(m.zoom[0], m.zoom[1], e) + .10 * clamp((t - s.a - m.land) / 4), pan: [from[0] * away, from[1] * away - (this.tall ? this.H * .06 * e : 0)],
      clouds: .85 * Math.sin(Math.PI * clamp((u - .18) / .62)) ** 1.4};
  }

  /* Rótulo colocado entre el fondo y la figura. */
  behind(s, t) {
    const b = s.behind;
    if (!b.tex) {
      const set = typeset(b.text, {style: 'giant', size: b.size || 430, width: this.W * .94, lines: 1}), pad = 30;
      const c = canvas2d(set.w + pad * 2, set.size * 1.02 + pad * 2), x = c.getContext('2d');
      face(x, 'giant', set.size);
      x.fillStyle = '#fff';
      x.shadowColor = 'rgba(0,0,0,.45)';
      x.shadowBlur = 34;
      x.fillText(b.text, pad, pad + set.size * .80);
      b.tex = this.gpu.upload(c);
      b.px = [c.width, c.height];
    }
    const enter = EASE.out((t - s.a - .06) / .5), leave = EASE.glide((t - (b.until ?? s.b) + .3) / .3), k = mix(1.16, 1, enter);
    const w = b.px[0] / this.W * k, h = b.px[1] / this.H * k;
    return {tex: b.tex, alpha: enter * (1 - leave) * .96, box: [.5 - w / 2, b.y - h / 2, w, h]};
  }

  /* ---------- Fotograma ---------- */
  draw(t) {
    const {shots, look, texts} = this.score, g = this.gpu, half = s => (s.enter?.d || 0) / 2;
    t = clamp(t, 0, this.score.dur - 1e-3);
    const i = Math.max(0, shots.findLastIndex(s => s.a <= t)), next = shots[i + 1];
    let A = shots[i], B = null, join = null, p = 0;
    if (i && t < A.a + half(A)) [A, B] = [shots[i - 1], A];
    else if (next && half(next) && t >= next.a - half(next)) B = next;
    if (B) {
      join = B.enter;
      p = (t - B.a) / join.d + .5;
    }
    this.paint(A, t, g.layers[0]);
    if (B) this.paint(B, t, g.layers[1]);
    const pulse = (key, span, fall) => shots.reduce((sum, s) => sum + (s.enter?.[key] && t >= s.a && t < s.a + span ? s.enter[key] * Math.exp(-(t - s.a) * fall) : 0), 0);
    // El oscurecido detrás de un rótulo llega con él, sin saltos.
    const under = which => texts.reduce((most, x) => !which(x) || t < x.a - .2 || t >= x.b ? most : Math.max(most, x.a ? EASE.glide((t - x.a + .2) / .3) : 1), 0);
    const title = under(x => x.veil), deep = under(x => x.type === 'hook' && x.low);
    g.pass('post', null, {t, A: {tex: g.layers[0].texture}, B: {tex: g.layers[1].texture}, kind: join ? TRANSITION[join.type] : 0, p, dir: join?.dir || [1, 0],
      ...look, jolt: pulse('hit', .5, 9), flash: pulse('flash', .3, 14), veilTop: mix(.16, .52, title), veilBottom: A.kind === 'print' ? .16 : A.kind === 'map' ? .24 : this.tall ? mix(.46, .6, deep) : .40, veilRise: mix(.56, .24, deep), black: 0});
    const ctx = this.ctx;
    ctx.setTransform(1, 0, 0, 1, 0, 0);
    ctx.globalAlpha = 1;
    ctx.drawImage(g.canvas, 0, 0);
    ctx.setTransform(this.canvas.width / this.W, 0, 0, this.canvas.height / this.H, 0, 0);
    for (const x of texts) if (t >= x.a - .1 && t < x.b) this[x.type](x, t);
    this.caption(t);
  }

  /* ---------- Texto ---------- */
  /* Escribe un bloque palabra a palabra. `enter` da el avance de cada una entre 0 y 1. */
  write(block, x, y, {color = '#fff', align = 'left', enter = () => 1, alpha = 1, rise = .30, grow = .16, waiting = 0} = {}) {
    const ctx = this.ctx;
    block.rows.forEach((row, n) => row.words.forEach((w, k) => {
      const p = enter(w, n, k);
      if (p <= 0 && !waiting) return;
      if (waiting) rise = 0;
      const s = w.sprite ??= sprite(w, w.key ? this.accent : color, w.key ? DEEP : SHADE), size = waiting ? 1 + Math.min(.07, .16 * w.size / w.w) * Math.sin(Math.PI * clamp(p)) : mix(1 - grow, 1, EASE.back(p)), base = y + n * block.step + block.size * .80;
      const cx = x - (align === 'center' ? row.w / 2 : 0) + w.x + w.w / 2, cy = base - w.size * .32 + (1 - EASE.out(p)) * w.size * rise;
      ctx.globalAlpha = alpha * mix(waiting, 1, clamp(p * 2.4));
      ctx.drawImage(s.c, cx - (w.w / 2 + s.pad) * size, cy + (w.size * .32 - s.up - s.pad) * size, s.w * size, s.h * size);
    }));
    ctx.globalAlpha = 1;
  }
  line(text, x, y, size, {alpha = 1, color = '#fff', style = 'label', align = 'left'} = {}) {
    const ctx = this.ctx;
    face(ctx, style, size);
    ctx.textAlign = align;
    ctx.globalAlpha = alpha;
    ctx.shadowColor = 'rgba(4,6,10,.7)';
    ctx.shadowBlur = 16 * this.scale;
    ctx.shadowOffsetY = 2 * this.scale;
    ctx.fillStyle = color;
    ctx.fillText(text, x, y);
    ctx.shadowColor = 'transparent';
    ctx.textAlign = 'left';
    ctx.globalAlpha = 1;
  }
  caption(t) {
    const block = this.score.captions.find(b => b.a <= t && t < b.b);
    if (!block) return;
    if (this.last !== block) {
      this.last?.set?.rows.forEach(r => r.words.forEach(w => { w.sprite = null; }));
      this.last = block;
    }
    block.set ??= typeset(block.words, {style: 'caption', size: this.tall ? 106 : 72, min: 44, width: this.tall ? 900 : 1300, leading: 1.06, accent: 1.24});
    if (!block.set) return;
    this.write(block.set, this.W / 2, (this.tall ? 1372 : 930) - block.set.h / 2,
      {align: 'center', alpha: 1 - EASE.glide((t - block.b + .07) / .07), enter: w => (t - w.a + .07) / .17, waiting: .46 * EASE.out((t - block.a + .06) / .12)});
  }
  /* Titular de apertura: completo desde el primer fotograma, porque es también la portada. */
  hook(x, t) {
    // Tres líneas como mucho: con más, el titular se comía la imagen que tiene que parar el dedo.
    x.set ??= typeset(x.words, {size: this.tall ? 148 : 120, min: 96, width: this.tall ? 930 : 1100, lines: this.tall ? 3 : 2, leading: .94, height: this.tall ? 470 : 300, accent: 1.12})
      || typeset(x.words, {size: 104, min: 60, width: this.tall ? 930 : 1100, lines: 4, leading: .94, height: this.tall ? 470 : 330, accent: 1.12});
    if (!x.set) return;
    // Reaparece en las últimas décimas: el último fotograma tiene que ser igual que el primero.
    if (x.loop) return this.write(x.set, this.left, x.low ? 1190 - x.set.h : this.top, {alpha: EASE.glide((t - x.a) / (x.b - x.a))});
    // Crece mientras se lee, pero nunca hasta salirse por la derecha.
    const room = ((this.W - this.left - 44) / x.set.w - 1) / (x.b - x.a), out = EASE.glide((t - x.b + .32) / .32), push = 1 + clamp(room, 0, .035) * (t - x.a), ctx = this.ctx;
    ctx.save();
    ctx.translate(this.left, (x.low ? 1190 - x.set.h : this.top) - out * 70);
    ctx.scale(push, push);
    this.write(x.set, 0, 0, {alpha: 1 - out});
    ctx.restore();
  }
  place(x, t) {
    const out = 1 - EASE.glide((t - x.b + .28) / .28), ctx = this.ctx;
    const wide = this.tall ? 900 : 1300;
    x.set ??= x.big && (typeset(x.text, {size: this.tall ? 170 : 140, min: this.tall ? 100 : 84, width: wide, lines: 1}) || typeset(x.text, {size: this.tall ? 150 : 116, min: 60, width: wide, leading: .96}))
      || typeset(x.text, {size: this.tall ? 104 : 84, min: 56, width: this.tall ? 800 : 900, leading: .96});
    if (!x.set) return;
    const top = x.low ? (this.tall ? 1190 : 800) - x.set.h - (x.note ? 68 : 0) : this.top;
    ctx.globalAlpha = out;
    ctx.fillStyle = this.accent;
    ctx.fillRect(this.left, top, 9, (x.set.h + (x.note ? 68 : 0)) * EASE.out((t - x.a) / .5));
    this.write(x.set, this.left + 34, top - 6, {alpha: out, enter: (_, n, k) => (t - x.a - .05 - k * .05 - n * .09) / .26});
    if (!x.note) return;
    face(probe, 'label', 56);
    const fit = Math.min(1, (this.W - this.left - 80) / probe.measureText(x.note).width);
    this.line(x.note, this.left + 36, top + x.set.h + 56, 56 * fit, {alpha: out * EASE.out((t - x.a - .22) / .4), color: '#f3ead8'});
  }
  /* Cifra que sube hasta su valor cuando la voz la dice. */
  stat(x, t) {
    const enter = clamp((t - x.a) / .24), out = 1 - EASE.glide((t - x.b + .28) / .28), ctx = this.ctx, wrap = n => (x.before || '') + number(n) + (x.after || '');
    const shown = x.count ? x.value * EASE.out((t - x.a) / .95) : x.value, size = x.full ? (this.tall ? 430 : 360) : this.tall ? 290 : 230;
    face(probe, 'giant', size);
    const px = size * Math.min(1, (this.tall ? 930 : 1200) / probe.measureText(wrap(x.value)).width);
    const left = x.full ? this.W / 2 : this.left, y = x.full ? this.H * (this.tall ? .40 : .46) : this.tall ? 470 : 300, k = mix(.72, 1, EASE.back(enter)), align = x.full ? 'center' : 'left';
    ctx.save();
    ctx.translate(left, y);
    ctx.scale(k, k);
    this.line(wrap(x.value % 1 ? shown : Math.round(shown)), 0, 0, px, {style: 'giant', alpha: clamp(enter * 2) * out, color: this.accent, align});
    ctx.restore();
    if (!x.unit) return;
    x.set ??= typeset(x.unit, {size: x.full ? 104 : 78, min: 48, width: this.tall ? 900 : 1100});
    this.write(x.set, left, y + px * .13, {align, alpha: out, enter: (_, n, i) => (t - x.a - .16 - i * .06) / .26});
  }
  /* La narración como imagen: la frase se compone mientras se oye. */
  words(x, t) {
    const n = x.pages.findLastIndex(p => t >= p.words[0].a - .08);
    if (n < 0) return;
    const page = x.pages[n], next = x.pages[n + 1], leave = next ? EASE.glide((t - next.words[0].a + .20) / .14) : EASE.glide((t - x.b + .25) / .25);
    page.set ??= typeset(page.words, {size: this.tall ? 188 : 150, min: 84, width: this.tall ? 930 : 1300, lines: this.tall ? 6 : 3, leading: .97, height: this.tall ? 940 : 620, accent: 1.14})
      || typeset(page.words, {size: 84, min: 44, width: this.tall ? 930 : 1300, lines: 9, height: this.tall ? 940 : 620});
    if (!page.set) return;
    const k = 1 + .02 * (t - page.words[0].a), ctx = this.ctx;
    ctx.save();
    ctx.translate(this.tall ? 74 : 160, this.H * (this.tall ? .43 : .46) - page.set.h / 2 - leave * 60);
    ctx.scale(k, k);
    this.write(page.set, 0, 0, {alpha: 1 - leave, enter: w => (t - w.a + .07) / .22});
    ctx.restore();
  }
  /* Aviso de imagen creada con IA, discreto pero legible, fuera de la zona de botones de las redes. */
  notice(x, t) {
    this.line(x.text, this.tall ? 74 : 110, this.H - (this.tall ? 356 : 62), this.tall ? 34 : 26, {alpha: .86 * EASE.out((t - x.a) / .4), color: '#f1f3f6'});
  }
  /* Por qué pista, pregunta o puesto se va, con su avance en puntos. */
  tag(x, t) {
    const ctx = this.ctx, size = this.tall ? 46 : 36, h = size * 1.5, enter = x.a && !x.loop ? EASE.out((t - x.a) / .35) : 1, out = x.loop ? EASE.glide((t - x.a) / (x.b - x.a)) : 1 - EASE.glide((t - x.b + .2) / .2);
    face(probe, 'label', size);
    const w = probe.measureText(x.text).width + size * 1.1;
    ctx.save();
    ctx.translate(this.left - (1 - enter) * 34, this.tall ? 146 : 34);
    ctx.globalAlpha = enter * out;
    ctx.fillStyle = this.accent;
    ctx.beginPath();
    ctx.roundRect(0, 0, w, h, h * .24);
    ctx.fill();
    face(ctx, 'label', size);
    ctx.fillStyle = '#100f14';
    ctx.fillText(x.text, size * .55, h * .70);
    for (let i = 0; i < x.of; i++) {
      ctx.fillStyle = i < x.n ? this.accent : 'rgba(255,255,255,.42)';
      ctx.beginPath();
      ctx.arc(w + size * (.75 + i * .62), h / 2, size * (i === x.n - 1 ? .22 : .15), 0, 7);
      ctx.fill();
    }
    ctx.restore();
  }
  /* Sello del veredicto: cae sobre la imagen cuando la voz lo dice. */
  verdict(x, t) {
    const ctx = this.ctx, p = clamp((t - x.a) / .15), out = 1 - EASE.glide((t - x.b + .25) / .25), size = (this.tall ? 250 : 200) * (x.low ? .8 : 1), k = mix(2.2, 1, EASE.out(p)) * (1 + .012 * (t - x.a)), color = x.good ? '#5ee38b' : '#ff6a5e';
    face(probe, 'giant', size);
    const w = probe.measureText(x.text).width;
    ctx.save();
    ctx.globalAlpha = clamp(p * 2) * out;
    ctx.translate(this.W / 2, this.H * (x.low ? (this.tall ? .56 : .65) : this.tall ? .30 : .36));
    ctx.rotate(-.075);
    ctx.scale(k, k);
    ctx.fillStyle = 'rgba(8,10,14,.62)';
    ctx.strokeStyle = color;
    ctx.lineWidth = 15;
    ctx.beginPath();
    ctx.roundRect(-w / 2 - 48, -size * .58, w + 96, size * 1.16, 24);
    ctx.fill();
    ctx.stroke();
    face(ctx, 'giant', size);
    ctx.textAlign = 'center';
    ctx.fillStyle = color;
    ctx.fillText(x.text, 0, size * .345);
    ctx.textAlign = 'left';
    ctx.restore();
  }
  /* Puesto de la cuenta atrás: el número llena la pantalla y se aparta para dejar ver de quién es. */
  rank(x, t) {
    const ctx = this.ctx, big = this.tall ? 1060 : 800, small = this.tall ? 380 : 290, out = 1 - EASE.glide((t - x.b + .28) / .28), k = EASE.glide((t - x.a - .34) / .44), size = mix(big, small, k);
    face(probe, 'giant', size);
    const w = probe.measureText(String(x.n)).width, pop = mix(1.3, 1, EASE.out((t - x.a) / .16));
    ctx.save();
    ctx.translate(mix(this.W / 2, this.left + w / 2, k), mix(this.H * .47, this.top + small * .39, k));
    ctx.scale(pop, pop);
    this.line(String(x.n), 0, size * .345, size, {style: 'giant', align: 'center', color: this.accent, alpha: clamp((t - x.a) / .07) * out});
    ctx.restore();
    x.set ??= typeset(x.name, {size: this.tall ? 132 : 108, min: 64, width: this.tall ? 930 : 1200, leading: .96});
    if (x.set) this.write(x.set, this.left, this.top + small * .84, {alpha: out, enter: (_, n, i) => (t - x.a - .60 - i * .06 - n * .08) / .26});
  }
  /* Tres, dos, uno: cada número con el aro que se vacía hasta el siguiente. */
  countdown(x, t) {
    const n = x.marks.findLastIndex(m => t >= m.t);
    if (n < 0) return;
    const m = x.marks[n], end = x.marks[n + 1]?.t ?? x.b, u = clamp((t - m.t) / Math.max(.2, end - m.t)), ctx = this.ctx, size = this.tall ? 620 : 460, r = size * .56;
    ctx.save();
    ctx.translate(this.W / 2, this.H * (this.tall ? .43 : .47));
    ctx.lineCap = 'round';
    for (const [from, alpha, color] of [[0, .22, '#fff'], [u, 1, this.accent]]) {
      ctx.globalAlpha = alpha;
      ctx.strokeStyle = color;
      ctx.lineWidth = size * .045;
      ctx.beginPath();
      ctx.arc(0, 0, r, -Math.PI / 2 + from * 2 * Math.PI, Math.PI * 1.5);
      ctx.stroke();
    }
    const k = mix(1.4, 1, EASE.out((t - m.t) / .18));
    ctx.scale(k, k);
    ctx.globalAlpha = 1;
    this.line(String(m.n), 0, size * .345, size, {style: 'giant', align: 'center'});
    ctx.restore();
  }
  /* Marca un tramo que solo oscurece la zona de rótulos. */
  nothing() {}
  /* Contorno del país, trayecto y chincheta sobre el vuelo de satélite. */
  map(x, t) {
    const s = this.score.shots[x.shot], v = this.flight(s, t), ctx = this.ctx, m = s.map, k = 2 ** v.Z * 256, out = 1 - EASE.glide((t - x.b + .2) / .2);
    const on = ([dx, dy]) => [this.W / 2 - v.pan[0] + dx * k, this.H / 2 - v.pan[1] + dy * k], pin = on([0, 0]), landing = s.a + m.land * .60;
    ctx.save();
    ctx.lineJoin = ctx.lineCap = 'round';
    if (m.outline) {
      const show = EASE.glide((t - x.a) / .8) * clamp((9.2 - v.Z) / 1.6) * out;
      ctx.beginPath();
      for (const ring of m.outline) ring.forEach((p, i) => { const q = on(p); i ? ctx.lineTo(...q) : ctx.moveTo(...q); });
      for (const [width, alpha, color] of [[13, .20, this.accent], [3.4, .95, '#fff3d6']]) {
        ctx.lineWidth = width;
        ctx.globalAlpha = alpha * show;
        ctx.strokeStyle = color;
        ctx.stroke();
      }
    }
    if (m.previous) {
      const a = on(m.previous), run = EASE.glide((t - x.a - .1) / (m.land * .62)), lift = Math.hypot(pin[0] - a[0], pin[1] - a[1]) * .22;
      const bend = [(a[0] + pin[0]) / 2, (a[1] + pin[1]) / 2 - lift], arc = u => [0, 1].map(i => (1 - u) ** 2 * a[i] + 2 * (1 - u) * u * bend[i] + u * u * pin[i]);
      ctx.globalAlpha = clamp((9.6 - v.Z) / 1.5) * out;
      ctx.strokeStyle = this.accent;
      ctx.lineWidth = 7;
      ctx.setLineDash([2, 17]);
      ctx.beginPath();
      ctx.moveTo(...a);
      for (let i = 1; i <= 40; i++) ctx.lineTo(...arc(run * i / 40));
      ctx.stroke();
      ctx.setLineDash([]);
      ctx.fillStyle = '#fff';
      ctx.beginPath();
      ctx.arc(...a, 9, 0, 7);
      ctx.fill();
    }
    const drop = clamp((t - landing) / .42);
    if (drop > 0) {
      ctx.strokeStyle = this.accent;
      ctx.lineWidth = 6;
      for (const phase of [0, .5]) {
        const r = (t * .62 + phase) % 1;
        ctx.globalAlpha = (1 - r) * .75 * out * drop;
        ctx.beginPath();
        ctx.arc(...pin, 16 + r * 120, 0, 7);
        ctx.stroke();
      }
      ctx.globalAlpha = out;
      ctx.fillStyle = this.accent;
      ctx.strokeStyle = '#fff';
      ctx.lineWidth = 7;
      ctx.beginPath();
      ctx.arc(...pin, Math.max(0, 19 * EASE.back(drop)), 0, 7);
      ctx.fill();
      ctx.stroke();
      x.set ??= typeset(x.text, {size: this.tall ? 150 : 116, min: 72, width: this.tall ? 930 : 1100, leading: .95});
      if (x.set) {
        const y = pin[1] - 74 - (x.note ? 62 : 0) - x.set.h;
        this.write(x.set, this.W / 2, y, {align: 'center', alpha: out, enter: (_, n, i) => (t - landing - .06 - i * .06 - n * .08) / .28});
        if (x.note) this.line(x.note, this.W / 2, y + x.set.h + 46, 50, {align: 'center', color: '#f6ecd6', alpha: out * EASE.out((t - landing - .25) / .4)});
      }
    }
    ctx.restore();
  }

  /* ---------- Archivo final ---------- */
  /* Codifica con el chip de vídeo y entrega el H.264 por tandas. `send` puede ser asíncrono y marca el ritmo. */
  async export({fps, bitrate, from = 0, to = this.score.dur, send, progress = () => {}}) {
    const frames = Math.round((to - from) * fps), size = {width: this.canvas.width, height: this.canvas.height};
    let failure, ready = [], bytes = 0, config;
    for (const hardwareAcceleration of ['prefer-hardware', 'prefer-software']) {
      config = {codec: 'avc1.640033', ...size, framerate: fps, bitrate, avc: {format: 'annexb'}, hardwareAcceleration, latencyMode: 'quality'};
      if ((await VideoEncoder.isConfigSupported(config)).supported) break;
      config = null;
    }
    if (!config) throw new Error('No hay codificador H.264 disponible');
    const encoder = new VideoEncoder({
      error: e => { failure = e; },
      output: chunk => {
        const b = new Uint8Array(chunk.byteLength);
        chunk.copyTo(b);
        ready.push(b);
        bytes += b.length;
      },
    });
    const breathe = () => new Promise(done => {
      const c = new MessageChannel();
      c.port1.onmessage = done;
      c.port2.postMessage(0);
    });
    const flush = async () => {
      if (!ready.length) return;
      const blob = new Blob(ready);
      ready = [];
      bytes = 0;
      await send(blob);
    };
    encoder.configure(config);
    for (let n = 0; n < frames; n++) {
      const t = from + n / fps;
      if (n % 15 === 0) {
        await this.prepare(t, 1.5);
        progress(n / frames);
      }
      await this.settle(t);
      this.draw(t);
      const frame = new VideoFrame(this.canvas, {timestamp: Math.round(n * 1e6 / fps), duration: Math.round(1e6 / fps)});
      encoder.encode(frame, {keyFrame: n % (fps * 2) === 0});
      frame.close();
      for (const since = performance.now(); encoder.encodeQueueSize > 3 && !failure;) {
        if (performance.now() - since > 30000) throw new Error('El codificador dejó de responder');
        await breathe();
      }
      if (failure) throw failure;
      if (bytes > 2.5e6) await flush();
    }
    await encoder.flush();
    if (failure) throw failure;
    await flush();
    encoder.close();
    progress(1);
  }
}
