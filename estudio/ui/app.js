/* Interfaz de la aplicación. Cada página es una función que devuelve su nodo y, si le hace falta, `tick` y `leave`. */
import {Film} from './engine.js';

/* ---------- Utilidades ---------- */
function el(tag, props = {}, ...kids) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(props)) {
    if (value === undefined || value === null || value === false) continue;
    if (key === 'on') for (const [event, run] of Object.entries(value)) node.addEventListener(event, run);
    else if (key === 'style') for (const [name, v] of Object.entries(value)) node.style.setProperty(name, v);
    else if (key in node && !['list', 'form', 'width', 'height'].includes(key)) node[key] = value;
    else node.setAttribute(key, value === true ? '' : value);
  }
  node.append(...kids.flat(3).filter(k => k !== null && k !== undefined && k !== false));
  return node;
}
const $ = (selector, root = document) => root.querySelector(selector);

async function ask(path, body, raw) {
  const response = await fetch(path, body === undefined ? {} : {method: 'POST', body: raw ? body : JSON.stringify(body)});
  const value = await response.json();
  if (!response.ok) throw new Error(value.error || 'La orden no se pudo completar.');
  return value;
}
const clock = seconds => `${Math.floor(seconds / 60)}:${String(Math.floor(seconds % 60)).padStart(2, '0')}`;
const day = date => new Intl.DateTimeFormat('es', {day: 'numeric', month: 'short'}).format(new Date(date));
const decimal = (n, digits = 1) => new Intl.NumberFormat('es', {maximumFractionDigits: digits}).format(n);
const whole = n => new Intl.NumberFormat('es', {maximumFractionDigits: 0, useGrouping: 'always'}).format(n);
const listed = items => new Intl.ListFormat('es', {type: 'conjunction'}).format(items);
const moment = date => new Intl.DateTimeFormat('es', {weekday: 'short', day: 'numeric', month: 'short', hour: 'numeric', minute: '2-digit'}).format(new Date(date));
/* «hace 5 minutos», con la unidad más grande que quepa. */
function ago(date) {
  const seconds = (new Date(date) - Date.now()) / 1000, [unit, size] = [['day', 86400], ['hour', 3600], ['minute', 60]].find(([, n]) => Math.abs(seconds) >= n) || ['minute', 60];
  return Math.abs(seconds) < 60 ? 'hace un momento' : new Intl.RelativeTimeFormat('es').format(Math.round(seconds / size), unit);
}
/* Fecha y hora de aquí con la forma que piden los campos de fecha. */
const local = ms => new Date(ms - new Date(ms).getTimezoneOffset() * 6e4).toISOString().slice(0, 16);
const evening = () => { const d = new Date(Date.now() + 864e5); d.setHours(18, 0, 0, 0); return local(d.getTime()); };

const STATUS = {
  passed: ['Listo para publicar', 'ok'], needs_review: ['Míralo antes de publicar', ''], stale: ['Cambios sin montar', ''], draft: ['Sin terminar', ''], script: ['Guion por revisar', ''], queued: ['Pendiente de revisión', ''], scheduled: ['Programado', 'ok'],
  published: ['Publicado', 'ok'], partial: ['Publicado en parte', 'bad'], publish_failed: ['No se publicó', 'bad'], discarded: ['Descartado', ''],
};
const NETWORKS = {youtube: 'YouTube', instagram: 'Instagram', tiktok: 'TikTok', facebook: 'Facebook'};
/* Facebook solo se ofrece a quien tiene su página conectada en Buffer; YouTube, a quien lo ha conectado aquí. */
const reachable = who => Object.keys(NETWORKS).filter(n => n === 'facebook' ? who.facebook : n !== 'youtube' || who.youtube);
const MOODS = {epic_history: 'Épico', mystery_intrigue: 'Misterio', tragic_drama: 'Drama', science_wonder: 'Ciencia y asombro', riddle: 'Acertijo', verdict: 'Concurso', countdown: 'Cuenta atrás', none: 'Sin música'};
const SOURCES = {manual: 'Elegida por ti', pexels: 'Foto de stock', filmoteca: 'Película de archivo', pexels_video: 'Video de stock', cloudflare_ai: 'Creada con IA', fal: 'Creada con IA', imagen: 'Creada con IA', pollinations: 'Creada con IA', procedural: 'Sin imagen'};
const WEIGHT = {script: .22, voice: .08, words: .08, images: .42, film: .20};
/* Tipos de video: qué se pregunta al crearlo, qué promete y con qué temas funciona. `own` admite las ideas sacadas de los videos más vistos. */
const KINDS = {
  historia: {name: 'Historia', ask: '¿Qué historia contamos?', example: 'Simón Rodríguez, el maestro de Bolívar…', hint: 'Un hecho difícil de creer, un giro y una pregunta al final.', own: true,
    ideas: ['Simón Rodríguez, el maestro que Bolívar no olvidó', 'El relámpago del Catatumbo, la tormenta que no se apaga', 'El Vasa, el barco que se hundió al salir del puerto', 'Juana Ramírez, la Avanzadora']},
  quien: {name: '¿Quién soy?', ask: '¿A quién hay que adivinar?', example: 'Teresa Carreño…', hint: 'Pistas de la más difícil a la más fácil. La cara y el nombre salen al final.', own: true,
    ideas: ['Teresa Carreño', 'Armando Reverón', 'Andrés Bello', 'Marie Curie']},
  mito: {name: 'Mito o verdad', ask: '¿Qué tema ponemos a prueba?', example: 'El relámpago del Catatumbo…', hint: 'Preguntas difíciles de acertar, cada una con su veredicto y su prueba.',
    ideas: ['El relámpago del Catatumbo', 'La Gran Muralla China', 'Cristóbal Colón', 'El Dorado']},
  ranking: {name: 'Ranking', ask: '¿Qué ponemos en la lista?', example: '5 inventos venezolanos…', hint: 'Una cuenta atrás hasta el número 1. Pide entre 3 y 7 puestos.',
    ideas: ['5 inventos venezolanos', '5 batallas de la Independencia de Venezuela', '4 volcanes que cambiaron la historia', '3 barcos que se hundieron en su primer viaje']},
};
/* Cómo puede decir la voz una frase (src/direction.py). */
const TONES = {'': 'Normal', grave: 'Grave', tension: 'Con tensión', intimo: 'Íntimo', asombro: 'Con asombro', energia: 'Con energía', ironia: 'Con ironía', emocion: 'Con emoción', intriga: 'Con intriga'};
const STATES = ['Amazonas', 'Anzoátegui', 'Apure', 'Aragua', 'Barinas', 'Bolívar', 'Carabobo', 'Cojedes', 'Delta Amacuro', 'Distrito Capital', 'Falcón', 'Guárico', 'La Guaira', 'Lara', 'Mérida', 'Miranda', 'Monagas', 'Nueva Esparta', 'Portuguesa', 'Sucre', 'Táchira', 'Trujillo', 'Yaracuy', 'Zulia'];
/* «veredicto 2» → «Veredicto 2», el papel de una escena en los tipos con estructura propia. */
const partName = part => part === 'cuenta' ? 'Cuenta atrás' : part.replace(/^./, c => c.toUpperCase());

/* ---------- Avisos ---------- */
let hiding;
function notify(message, action) {
  const box = $('#notice');
  clearTimeout(hiding);
  const close = () => box.setAttribute('data-off', '');
  box.replaceChildren(el('span', {}, message), action
    ? el('button', {className: 'button', type: 'button', on: {click: () => { close(); action.run(); }}}, action.name)
    : el('button', {className: 'button', type: 'button', on: {click: close}}, 'Cerrar'));
  box.removeAttribute('data-off');
  hiding = setTimeout(close, 9000);
}
const guard = run => async (...args) => {
  try { return await run(...args); } catch (e) { notify(e.message); }
};
/* Evita la doble pulsación y deja claro que la orden está en marcha. */
const button = (label, run, kind = '', props = {}) => el('button', {type: 'button', className: `button ${kind}`, ...props, on: {click: async event => {
  const self = event.currentTarget;
  self.disabled = true;
  await guard(run)(event);
  self.disabled = false;
}}}, label);

/* ---------- Tareas ---------- */
const READY = 'El video está listo. Míralo completo antes de publicarlo.';
const DONE = {
  create: READY, record: READY, script: 'El guion está listo. Léelo antes de grabarlo.', scene: 'Escena actualizada.', repair: 'Imágenes actualizadas y video montado.', export: 'El MP4 está listo.',
  review: 'El revisor ya ha mirado el video.', day: 'Programados. Saldrán solos a su hora.',
  'Buscando más fotos y videos': 'Búsqueda terminada. Si hay algo nuevo, crea el MP4 para verlo.', 'Corrigiendo los textos': 'Textos corregidos. Crea el MP4 para verlos.',
  'Cambiando el comienzo': 'Comienzo cambiado. Crea el MP4 para verlo montado.', 'Eligiendo sonidos de fondo': 'Sonidos elegidos. Escúchalos en la vista previa y crea el MP4.', starts: 'Ya puedes elegir entre tres comienzos.',
  variant: 'El otro comienzo está listo. Míralo antes de publicarlos.', publish: 'Enviado. En unos minutos sabrás si llegó a cada red.', schedule: 'Programado.', web: 'La crónica ya está en la web.', queue: 'Videos pendientes procesados.', connect: 'YouTube ya está conectado.',
};
/* Dos puestos: en `make` se crean los videos, con su cola; en `finish` se retoca y publica lo ya hecho, sin esperar. */
const work = {make: null, finish: null, waiting: [], paused: '', news: null, logs: {make: [], finish: []}, told: null, timer: 0, images: 0, errors: new Map()};
const going = task => Boolean(task && !task.done);
const active = () => going(work.finish);
const taskOf = id => [work.finish, work.make].find(t => going(t) && t.job === id);
/* Avance de 0 a 1. La voz, los subtítulos y las imágenes van a la vez; el guion no informa, así que se estima por tiempo. */
function share(task) {
  if (task.kind === 'export') return task.part;
  const stage = (n, expected) => task.step > n ? 1 : task.step === n ? 1 - Math.exp(-(task.step_seconds || 0) / expected) : 0;
  if (task.kind === 'script') return stage(1, 180);
  if (task.kind === 'repair') return .7 * (task.step >= 5 ? 1 : 1 - Math.exp(-(task.seconds || 0) / 120)) + .3 * (task.step >= 5 ? task.part : 0);
  if (!['create', 'record'].includes(task.kind)) return 1 - Math.exp(-(task.seconds || 0) / 40);
  return WEIGHT.script * stage(1, task.kind === 'record' ? 5 : 150) + WEIGHT.voice * stage(2, 30) + WEIGHT.words * stage(3, 60) + WEIGHT.images * (task.step >= 5 ? 1 : work.images || 0) + WEIGHT.film * (task.step >= 5 ? task.part : 0);
}
const VERBS = {script: 'Escribiendo guion', create: 'Creando video', record: 'Creando video'};
function drawChips() {
  const chip = (task, name, note) => el('a', {href: task.job ? `#/video/${task.job}` : VERBS[task.kind] ? '#/creando' : '#/ajustes'}, el('b', {}, name), el('span', {}, note), el('i', {className: 'meter', style: {'--p': share(task)}}, el('i')));
  const {make, finish, waiting} = work;
  $('#working').replaceChildren(...[
    going(make) && chip(make, VERBS[make.kind], `${make.title}${waiting.length ? ` · ${waiting.length} en cola` : ''}`),
    going(finish) && chip(finish, finish.title, finish.note),
    !going(make) && waiting.length > 0 && el('a', {href: '#/'}, el('b', {}, 'Cola en pausa'), el('span', {className: 'num'}, `${waiting.length} en espera`)),
  ].filter(Boolean));
}
function tell({kind, title, job, code, cancelled, error}) {
  const open = job && !location.hash.endsWith(job) && {name: 'Abrir', run: () => { location.hash = `#/video/${job}`; }};
  const whose = work.waiting.length || going(work.make) ? `${title}: ` : '';
  if (cancelled) notify('Tarea detenida.');
  else if (code === 0) notify(VERBS[kind] ? whose + DONE[kind] : DONE[title] || DONE[kind] || 'Listo.', open);
  else if (code === 2) notify('Hecho, pero quedan escenas por revisar.', open);
  else notify(whose + (error || 'La tarea se detuvo sin explicar el motivo. Abre el registro técnico del video.'), open);
}
/* Lo que se envió ayer pudo fallar mientras la aplicación estaba cerrada: se dice una sola vez. */
function tellNews({at, failed}) {
  if (!at || localStorage.getItem('avisado') === at) return;
  localStorage.setItem('avisado', at);
  if (failed?.length) notify(failed.length === 1 ? 'Un video no llegó a publicarse en una de las redes.' : `${failed.length} videos no llegaron a publicarse en alguna red.`, {name: 'Ver cuáles', run: () => { location.hash = '#/resultados'; }});
}
async function watch() {
  clearTimeout(work.timer);
  const mark = desk => `${work[desk]?.id || 0}.${work[desk]?.next || 0}`;
  let now;
  try { now = await ask(`/api/work?make=${mark('make')}&finish=${mark('finish')}`); } catch { work.timer = setTimeout(watch, 4000); return; }
  for (const desk of ['make', 'finish']) {
    if (now[desk]?.id !== work[desk]?.id) work.logs[desk] = [];
    if (now[desk]) work.logs[desk].push(...now[desk].lines);
    work[desk] = now[desk];
  }
  const endings = work.told ? now.endings.filter(e => !work.told.has(e.id)) : [], fresh = work.news && work.news.at !== now.news.at;
  now.endings.forEach(e => { if (e.job && e.error) work.errors.set(e.job, e.error); });
  Object.assign(work, {waiting: now.waiting, paused: now.paused, news: now.news, told: new Set(now.endings.map(e => e.id))});
  drawChips();
  endings.forEach(tell);
  tellNews(now.news);
  page?.tick?.(endings);
  if (fresh) page?.synced?.();
  work.timer = setTimeout(watch, going(work.make) || active() ? 900 : 15000);
}
/* Encarga algo y devuelve si ha empezado ya o espera en la cola. */
async function start(path, body, raw) {
  const {started} = await ask(path, body, raw);
  work.images = 0;
  await watch();
  return started !== false;
}
const QUEUED = 'Añadido a la cola. Empezará cuando termine el video en marcha.';

/* ---------- Reproductor ---------- */
const ICONS = {play: 'M4 2.5v13l11-6.5z', pause: 'M4 3h3.6v12H4zM10.4 3H14v12h-3.6z'};
function icon(name) {
  const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg'), path = document.createElementNS('http://www.w3.org/2000/svg', 'path');
  svg.setAttribute('viewBox', '0 0 18 18');
  svg.setAttribute('aria-hidden', 'true');
  path.setAttribute('d', ICONS[name]);
  svg.append(path);
  return svg;
}
/* Dibuja la película en vivo con el mismo motor que crea el MP4; la voz marca el tiempo. */
class Player {
  constructor(onScene) {
    this.onScene = onScene;
    this.audio = new Audio();
    this.audio.preload = 'auto';
    this.audio.addEventListener('ended', () => this.pause());
    this.stage = el('div', {className: 'stage'});
    this.toggleButton = el('button', {type: 'button', className: 'button play', 'aria-label': 'Reproducir', disabled: true, on: {click: () => this.toggle()}}, icon('play'));
    this.slider = el('input', {type: 'range', min: 0, max: 1, step: .05, value: 0, 'aria-label': 'Posición del video', disabled: true, on: {input: () => this.seek(Number(this.slider.value))}});
    this.ticks = el('div', {className: 'ticks', 'aria-hidden': 'true'});
    this.time = el('span', {className: 'num faint'}, '0:00');
    this.node = el('div', {className: 'watch'}, this.stage, el('div', {className: 'transport'}, this.toggleButton, el('div', {className: 'scrub'}, this.slider, this.ticks), this.time));
    this.at = 0;
  }
  message(title, note, image, progress) {
    this.stage.replaceChildren(...[image && el('img', {src: image, alt: ''}), el('div', {className: 'say'}, el('b', {}, title), note && el('p', {}, note),
      progress !== undefined && el('i', {className: 'meter', style: {'--p': progress}}, el('i')))].filter(Boolean));
  }
  async load(score, voice) {
    const canvas = el('canvas', {role: 'img', 'aria-label': 'Vista previa del video'}), at = Math.min(this.at, score.dur - .1);
    const film = await new Film(score, {scale: .5, canvas}).open(at);
    if (this.gone) return film.dispose();
    film.draw(at);
    this.film?.dispose();
    Object.assign(this, {film, score, at});
    if (!this.audio.src) this.audio.src = voice;
    this.stage.replaceChildren(canvas, el('button', {type: 'button', className: 'cover', 'aria-label': 'Reproducir o pausar', on: {click: () => this.toggle()}}));
    this.slider.max = score.dur;
    this.slider.disabled = this.toggleButton.disabled = false;
    this.show();
  }
  marks(scenes) {
    const total = scenes.at(-1)?.b || 1;
    this.ticks.replaceChildren(...scenes.slice(1).map(s => el('i', {style: {left: `${s.a / total * 100}%`}})));
  }
  /* Cambia de pista sin perder el punto en que estaba. */
  sound(url) {
    const {currentTime, paused} = this.audio;
    this.audio.src = url;
    this.audio.currentTime = currentTime;
    if (!paused) this.audio.play().catch(() => this.pause());
  }
  show() {
    this.slider.value = this.at;
    this.slider.style.setProperty('--p', this.at / this.score.dur);
    this.slider.setAttribute('aria-valuetext', clock(this.at));
    this.time.textContent = `${clock(this.at)} / ${clock(this.score.dur)}`;
    this.onScene(this.at);
  }
  async seek(t) {
    this.at = t;
    this.audio.currentTime = t;
    this.show();
    const turn = this.turn = Symbol();
    await this.film.prepare(t).then(() => this.film?.settle(t)).catch(e => notify(e.message));
    if (turn === this.turn && !this.gone) this.film.draw(this.at);
  }
  toggle() { this.audio.paused ? this.play() : this.pause(); }
  async play() {
    if (!this.film) return;
    if (this.at > this.score.dur - .2) await this.seek(0);
    await this.audio.play();
    this.toggleButton.replaceChildren(icon('pause'));
    this.toggleButton.setAttribute('aria-label', 'Pausar');
    let loaded = 0;
    const frame = now => {
      if (this.audio.paused || this.gone) return;
      this.at = this.audio.currentTime;
      if (now - loaded > 500) {
        loaded = now;
        this.film.prepare(this.at).catch(e => notify(e.message));
      }
      this.film.draw(this.at);
      this.show();
      requestAnimationFrame(frame);
    };
    requestAnimationFrame(frame);
  }
  pause() {
    this.audio.pause();
    this.toggleButton.replaceChildren(icon('play'));
    this.toggleButton.setAttribute('aria-label', 'Reproducir');
  }
  close() {
    this.gone = true;
    this.pause();
    this.audio.removeAttribute('src');
    this.film?.dispose();
    this.film = null;
  }
}

/* ---------- Crear ---------- */
const radio = (name, options, chosen) => el('div', {className: 'choice'}, options.map(([value, label, mark]) =>
  el('label', {}, el('input', {type: 'radio', name, value, checked: value === chosen}), mark, label)));
const poster = job => el('a', {className: 'poster', href: `#/video/${job.id}`}, el('img', {src: job.poster, alt: '', loading: 'lazy', width: 270, height: 480, on: {error: e => e.target.remove()}}),
  el('span', {className: 'words'}, el('b', {}, job.title), el('span', {className: 'num'}, [job.format !== 'historia' && KINDS[job.format]?.name, job.variant && 'Otro comienzo', STATUS[job.status]?.[0], job.seconds && clock(job.seconds)].filter(Boolean).join(' · '))));

/* Videos que esperan su turno, con la opción de quitarlos o de seguir si la cola se detuvo. */
function queueBox() {
  const box = el('section', {className: 'queue', 'aria-label': 'Cola de videos'});
  const draw = () => {
    const {waiting, paused, make} = work;
    box.hidden = !waiting.length;
    box.replaceChildren(el('h2', {}, 'En cola'), ...(paused && !going(make) ? [el('div', {className: 'row'}, el('p', {className: 'soft'}, `${paused} La cola está en pausa.`), button('Seguir con la cola', async () => { await ask('/api/queue/resume', {}); await watch(); }))] : []),
      el('ol', {}, waiting.map(o => el('li', {}, el('span', {}, o.title), el('span', {className: 'faint'}, o.kind === 'script' ? 'Solo el guion' : o.kind === 'record' ? 'Guion revisado' : ''),
        button('Quitar', async () => { await ask('/api/queue/remove', {task: o.id}); await watch(); draw(); }, 'plain', {'aria-label': `Quitar de la cola: ${o.title}`})))));
  };
  draw();
  return {box, draw};
}

async function createPage() {
  const saved = JSON.parse(localStorage.getItem('crear') || '{}'), queue = queueBox();
  const heading = el('label', {htmlFor: 'topic'}), hint = el('p', {id: 'hint', className: 'soft', 'aria-live': 'polite'});
  const topic = el('textarea', {name: 'topic', id: 'topic', rows: 2, maxLength: 300, autocomplete: 'off', 'aria-describedby': 'hint', value: sessionStorage.getItem('tema') || '',
    on: {input: () => sessionStorage.setItem('tema', topic.value), keydown: e => { if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); form.requestSubmit(); } }}});
  const error = el('p', {className: 'bad', role: 'alert', hidden: true});
  const review = el('input', {type: 'checkbox', name: 'review', checked: saved.review === true, on: {change: () => name()}});
  const go = el('button', {type: 'submit', className: 'button main big'}), ideas = ideasBox(topic);
  const name = () => { go.textContent = going(work.make) ? 'Añadir a la cola' : review.checked ? 'Escribir el guion' : 'Crear video'; };
  const form = el('form', {className: 'composer', on: {submit: async event => {
    event.preventDefault();
    error.hidden = true;
    const fail = message => { error.textContent = message; error.hidden = false; topic.focus(); };
    if (!topic.value.trim()) return fail('Escribe primero de qué trata el video.');
    const data = new FormData(form), choice = {format: data.get('format'), shape: data.get('shape'), minutes: data.get('minutes'), review: review.checked};
    localStorage.setItem('crear', JSON.stringify(choice));
    go.disabled = true;
    try {
      const now = await start('/api/create', {topic: topic.value, format: choice.format, minutes: Number(choice.minutes), tall: choice.shape === 'tall', review: choice.review});
      sessionStorage.removeItem('tema');
      if (now) location.hash = '#/creando';
      else { topic.value = ''; queue.draw(); notify(QUEUED); }
    } catch (e) { fail(e.message); }
    go.disabled = false;
  }}},
    el('fieldset', {className: 'kinds', on: {change: () => kind()}}, el('legend', {}, 'Tipo de video'), radio('format', Object.entries(KINDS).map(([key, k]) => [key, k.name]), KINDS[saved.format] ? saved.format : 'historia')),
    el('div', {className: 'asks'}, el('h1', {}, heading), hint),
    el('div', {}, topic, error),
    el('div', {className: 'settings'},
      el('fieldset', {}, el('legend', {}, 'Formato'), radio('shape', [['tall', 'Vertical', el('i', {className: 'shape'})], ['wide', 'Horizontal', el('i', {className: 'shape wide'})]], saved.shape || 'tall')),
      el('fieldset', {}, el('legend', {}, 'Duración'), radio('minutes', [['1.15', '1 min'], ['1.6', '1 min 30'], ['2.6', '2 min 30']], saved.minutes || '1.15'))),
    el('label', {className: 'check'}, review, el('span', {}, 'Leer y corregir el guion antes de grabarlo')),
    el('div', {className: 'row'}, go, el('span', {className: 'faint'}, 'No se publica nada hasta que tú lo decidas.')),
    queue.box, ideas.box);
  const kind = () => {
    const key = form.elements.format.value, chosen = KINDS[key];
    heading.textContent = chosen.ask;
    hint.textContent = chosen.hint;
    topic.placeholder = chosen.example;
    ideas.show(key);
  };
  kind();
  const reel = el('div', {className: 'reel', tabIndex: 0, role: 'region', 'aria-label': 'Últimos videos'});
  ask('/api/library').then(({jobs}) => {
    const recent = jobs.filter(j => !['discarded', 'draft'].includes(j.status)).slice(0, 8);
    reel.append(...(recent.length ? recent.map(poster) : [el('p', {className: 'empty'}, 'Aquí aparecerán tus videos.')]));
  }).catch(e => notify(e.message));
  name();
  return {title: 'Crear', shown: () => topic.focus(), tick: () => { name(); queue.draw(); }, node: el('div', {className: 'home'}, form, reel)};
}

/* Temas parecidos a los que mejor han funcionado. Hasta que se piden, o si el tipo no los admite, unos ejemplos. */
function ideasBox(topic) {
  let found = [], kind = KINDS.historia;
  const list = el('ul'), heading = el('h2', {'aria-live': 'polite'}), box = el('section', {className: 'ideas'});
  const use = (text, minutes) => {
    topic.value = text;
    topic.dispatchEvent(new Event('input'));
    const longer = minutes && topic.form.querySelector(`[name=minutes][value="${minutes}"]`);
    if (longer) longer.checked = true;
    topic.focus();
  };
  const tags = i => [i.asked && 'Lo pidió tu público', i.state, i.minutes && '2 min 30', i.photos === 0 && 'Sin fotos libres: añade alguna tuya'].filter(Boolean).join(' · ');
  const draw = () => {
    const own = kind.own && found.length;
    heading.textContent = !own ? 'Por ejemplo' : near ? `Gente que se recuerda en ${near}` : 'Ideas parecidas a tus videos más vistos';
    more.hidden = people.hidden = !kind.own;
    const first = [...found].sort((a, b) => (b.state === near) - (a.state === near));
    list.replaceChildren(...(own ? first.slice(0, near ? 6 : 5).map(i => el('li', {}, el('button', {type: 'button', title: i.reason, on: {click: () => use(i.topic, i.minutes)}}, i.topic), el('p', {title: i.about}, [tags(i), i.state || i.asked ? i.reason : i.about].filter(Boolean).join(' · '))))
      : kind.ideas.map(text => el('li', {}, el('button', {type: 'button', on: {click: () => use(text)}}, text)))));
  };
  const more = el('button', {type: 'button', className: 'button quiet', on: {click: guard(async () => {
    more.disabled = true;
    more.textContent = 'Buscando, tarda un minuto…';
    try { found = (await ask('/api/ideas', {})).ideas; draw(); } finally { more.disabled = false; more.textContent = 'Buscar otras'; }
  })}}, 'Buscar ideas para mi canal');
  /* Gente que en su tierra aún se recuerda: los comentarios del video más visto están llenos de «yo lo conocí». */
  let near = '';
  const state = el('select', {className: 'input', name: 'state', 'aria-label': 'Estado de Venezuela', on: {change: () => { search.disabled = !state.value; }}}, ['', ...STATES].map(name => el('option', {value: name}, name || 'Elige un estado')));
  const search = button('Buscar gente de allí', async () => {
    search.disabled = true;
    search.textContent = 'Buscando, tarda un par de minutos…';
    try { found = (await ask('/api/ideas', {state: state.value})).ideas; near = state.value; draw(); } finally { search.disabled = false; search.textContent = 'Buscar gente de allí'; }
  }, 'quiet', {disabled: true});
  const people = el('div', {className: 'where'}, el('p', {}, 'Personajes que la gente conoció, en videos de 2 min 30:'), state, search);
  ask('/api/ideas').then(saved => { if (saved?.ideas?.length) { found = saved.ideas; more.textContent = 'Buscar otras'; draw(); } }).catch(() => {});
  box.append(el('header', {}, heading, more), list, people);
  return {box, show: key => { kind = KINDS[key]; draw(); }};
}

/* Los primeros segundos, hasta que el trabajo tiene carpeta. */
async function startingPage() {
  const player = new Player(() => {});
  const cancel = button('Detener', () => ask('/api/cancel', {task: work.make?.id}), 'quiet');
  const heading = el('h1', {}, work.make?.title || 'Creando el video');
  const tick = () => {
    const task = work.make;
    if (!going(task)) return location.replace('#/');
    if (task.job) return location.replace(`#/video/${task.job}`);
    heading.textContent = task.title;
    player.message(task.note || 'Empezando…', `${clock(task.seconds || 0)} en marcha`, null, share(task));
  };
  tick();
  return {title: 'Creando', tick, leave: () => player.close(), node: el('div', {className: 'studio'}, player.node, el('div', {className: 'desk'}, el('div', {className: 'title'}, heading, el('div', {className: 'row'}, cancel))))};
}

/* ---------- Hoy ---------- */
/* «Hoy», «Mañana» o la fecha. */
function whichDay(at) {
  const midnight = date => new Date(date).setHours(0, 0, 0, 0), days = Math.round((midnight(at) - midnight(Date.now())) / 864e5);
  return days === 0 ? 'Hoy' : days === 1 ? 'Mañana' : new Intl.DateTimeFormat('es', {weekday: 'long', day: 'numeric', month: 'short'}).format(new Date(at)).replace(/^./, c => c.toUpperCase());
}
const videos = n => n === 1 ? '1 video' : `${n} videos`;
const TODAY_MAX = 5;
const SOON = 20 * 6e4; // lo mínimo para enviarlo a las redes antes de su hora

/* Un video del día. `sync` pone al día lo que cambia sin rehacer la tarjeta, para no cortar la reproducción. */
function slotCard(item, send) {
  const {id, state, topic, card, film} = item, title = card?.title && state !== 'making' ? card.title : topic, sent = state === 'sent';
  const hour = el('input', {type: 'time', name: 'hour', className: 'hour', required: true, 'aria-label': `Hora de salida de ${topic}`, on: {change: guard(async () => {
    if (!hour.value) return sync(item);
    let at = `${item.at.slice(0, 10)}T${hour.value}`;
    // Una hora que hoy ya no da tiempo es la de mañana.
    if (new Date(at) - Date.now() < SOON) at = `${local(new Date(at).getTime() + 864e5).slice(0, 10)}T${hour.value}`;
    await send('hour', {id, at});
  })}});
  const when = el('span', {className: 'soft'}), ok = el('input', {type: 'checkbox', name: 'ok', on: {change: guard(() => send('ok', {id, ok: ok.checked}).catch(e => { ok.checked = !ok.checked; throw e; }))}});
  const note = el('p'), meter = el('i', {className: 'meter'}, el('i'));
  const wait = (heading, text, progress) => el('div', {className: 'say'}, el('b', {}, heading), text, progress);
  const nets = Object.entries(card?.platforms || {}), out = nets.filter(([, p]) => ['success', 'scheduled'].includes(p.status)).map(([n]) => NETWORKS[n]), lost = nets.filter(([, p]) => !['success', 'scheduled'].includes(p.status));
  const frame = {
    waiting: () => wait('En la cola', el('p', {}, 'Empezará cuando termine el anterior.')),
    making: () => wait('Creándose', note, meter),
    idle: () => wait('Sin empezar', el('p', {}, 'No está en la cola.')),
    failed: () => wait('No se pudo terminar', el('p', {}, work.errors.get(card?.id) || 'Vuelve a intentarlo o cámbiale el tema.')),
  }[state] || (() => film?.video ? el('video', {controls: true, preload: 'none', playsInline: true, poster: card.poster, src: film.video, 'aria-label': title}) : wait('Sin video', el('p', {}, 'Ábrelo para ver qué falta.')));
  const notes = [...(film?.reasons || []), ...(film?.review?.findings || []).map(f => `${clock(f.at)} · ${f.what}`)];
  const checked = ['ready', 'stale'].includes(state) && (notes.length ? el('div', {className: 'remark open'}, el('b', {}, notes.length === 1 ? '1 aviso' : `${notes.length} avisos`), notes.slice(0, 3).map(n => el('p', {}, n)), el('p', {}, el('a', {href: `#/video/${card.id}`}, notes.length > 3 ? 'Ver todos y corregir' : 'Abrir y corregir')))
    : film?.review?.error ? el('p', {className: 'faint'}, 'No se pudo revisar solo: míralo entero.') : film?.review && el('p', {className: 'faint'}, 'El revisor no ha visto fallos.'));
  const act = (label, path, props) => button(label, () => send(path, {id}), 'plain', props);
  const node = el('article', {className: 'slot', 'data-state': state}, el('header', {}, hour, when),
    el('div', {className: 'frame'}, ['ready', 'sent', 'stale'].includes(state) ? null : card?.poster && state === 'making' && el('img', {src: card.poster, alt: '', on: {error: e => e.target.remove()}}), frame()),
    el('div', {}, el('h2', {}, title), el('p', {className: 'faint num'}, [KINDS[item.kind]?.name, card?.seconds && ['ready', 'sent', 'stale'].includes(state) && clock(card.seconds)].filter(Boolean).join(' · '))),
    ['waiting', 'making', 'idle', 'failed'].includes(state) && (item.reason || item.about) && el('p', {className: 'soft', title: item.about}, item.reason || item.about),
    checked,
    sent && el('p', {className: 'ok'}, `${card.status === 'published' ? 'Publicado' : 'Sale solo'} en ${listed(out)}.`),
    lost.length > 0 && el('p', {className: 'bad'}, `No llegó a ${listed(lost.map(([n]) => NETWORKS[n]))}: ${lost[0][1].message || 'sin explicación.'}`),
    state === 'stale' && el('p', {className: 'soft'}, 'Tiene cambios sin montar. Ábrelo y crea el MP4.'),
    state === 'ready' && el('label', {className: 'check'}, ok, 'Visto bueno'),
    el('div', {className: 'row'}, card && state !== 'failed' && el('a', {className: 'button quiet', href: `#/video/${card.id}`}, state === 'making' ? 'Ver cómo va' : 'Abrir'),
      ['idle', 'failed'].includes(state) && button(state === 'idle' ? 'Crear' : 'Reintentar', async () => { await send('make', {id}); await watch(); }, 'quiet'),
      ['idle', 'failed', 'waiting'].includes(state) && !item.job && act('Otro tema', 'swap', {'aria-label': `Cambiar el tema «${topic}»`}),
      !sent && state !== 'making' && button('Quitar', async () => {
        await send('drop', {id});
        await watch();
        notify(card?.id && state !== 'failed' ? 'Quitado de hoy. El video sigue en tu biblioteca.' : 'Quitado de hoy.', card?.id && ['ready', 'stale'].includes(state) && {name: 'Deshacer', run: guard(() => send('add', {id: card.id}))});
      }, 'plain', {'aria-label': `Quitar de hoy: ${topic}`})));
  // Lo que ya salió, o está programado, enseña su hora de verdad: pudo enviarse desde su propia página.
  const real = sent && nets.map(([, p]) => p.due_at || p.sent_at).find(Boolean) || sent && card.sent;
  const sync = now => {
    item = now;
    const at = real ? local(new Date(real).getTime()) : now.at;
    hour.value = at.slice(11, 16);
    hour.disabled = sent;
    when.textContent = whichDay(at);
    ok.checked = now.approved === true;
    if (state === 'making' && going(work.make)) {
      note.textContent = work.make.note || 'Trabajando…';
      meter.style.setProperty('--p', share(work.make));
    }
  };
  sync(item);
  return {node, sync};
}

/* Cuándo se ven más los videos de este canal. */
function hoursTable(slots) {
  if (!slots?.length) return false;
  const most = Math.max(1, ...slots.map(s => s.ratio || 0)), times = n => new Intl.NumberFormat('es', {minimumFractionDigits: 1, maximumFractionDigits: 1}).format(n);
  return el('section', {className: 'by-kind'}, el('h2', {}, 'A qué hora se ven más tus videos'), el('table', {}, el('caption', {className: 'sr'}, 'Resultados según la hora de publicación'),
    el('thead', {}, el('tr', {}, ['Franja', 'Videos', 'Vistas'].map(t => el('th', {scope: 'col'}, t)))),
    el('tbody', {}, slots.map(s => el('tr', {}, el('th', {scope: 'row'}, el('b', {}, s.name), el('small', {}, `De ${s.from} a ${s.to} h`)), el('td', {}, whole(s.videos)),
      el('td', {className: 'total'}, s.ratio === null ? el('span', {className: 'faint'}, 'Sin probar') : `${times(s.ratio)} veces lo normal`, el('i', {className: 'bar-share', 'aria-hidden': 'true', style: {'--p': (s.ratio || 0) / most}})))))),
    el('p', {className: 'faint'}, '«Lo normal» es lo que suele ver la gente un video tuyo en cada red. Con cada resultado se recalculan las horas; con pocos videos la diferencia puede ser casualidad.'));
}

async function todayPage() {
  let plan = await ask('/api/day'), seen = '', turn = 0, gone = false;
  const cards = new Map(), grid = el('div', {className: 'day'}), top = el('header'), side = el('div', {className: 'results'}), foot = el('footer');
  const receive = next => { plan = next; if (!gone) draw(); };
  const send = async (path, body) => {
    if (path === 'swap') { plan.asking = 'plan'; draw(); }
    try { receive(await ask(`/api/day${path && `/${path}`}`, body)); } catch (e) { if (plan.asking) await reload().catch(() => {}); throw e; }
    if (path === 'swap') await watch();
  };
  const late = () => plan.items.length > 0 && plan.day !== local(Date.now()).slice(0, 10) || plan.items.some(i => i.state !== 'sent' && new Date(i.at) - Date.now() < SOON);
  const create = async count => {
    plan.asking = 'plan';
    draw();
    await send('', {count});
    await watch();
  };
  /* Solo se tocan las tarjetas que cambian: moverlas o rehacerlas detendría el video que se está viendo. */
  function drawGrid() {
    const keep = new Set();
    plan.items.forEach((item, n) => {
      const key = JSON.stringify([item.id, item.state, item.topic, item.card?.status, item.card?.poster, item.film?.sha, item.film?.review?.findings, item.film?.reasons, item.card?.platforms]);
      let card = cards.get(item.id);
      if (card?.key !== key) {
        const fresh = {key, ...slotCard(item, send)};
        card?.node.replaceWith(fresh.node);
        cards.set(item.id, card = fresh);
      } else card.sync(item);
      keep.add(item.id);
      if (grid.children[n] !== card.node) grid.insertBefore(card.node, grid.children[n] || null);
    });
    for (const [id, card] of cards) if (!keep.has(id)) { card.node.remove(); cards.delete(id); }
    grid.hidden = !plan.items.length;
  }
  function draw() {
    const {items, spare, asking} = plan, empty = !items.length, date = new Intl.DateTimeFormat('es', {weekday: 'long', day: 'numeric', month: 'long'}).format(new Date());
    const waiting = el('p', {className: 'soft', role: 'status'}, 'Eligiendo temas que no hayas contado y comprobando que tengan artículo y fotos. Puede tardar un par de minutos.');
    top.replaceChildren(el('div', {}, el('h1', {}, 'Videos de hoy'), asking ? waiting : el('p', {className: 'soft'}, empty ? `${date.replace(/^./, c => c.toUpperCase())}. La aplicación elige los temas, los crea y busca la mejor hora para cada uno. No sale nada sin tu visto bueno.`
      : items.some(i => ['ready', 'sent', 'stale'].includes(i.state)) ? 'Mira cada video y dale el visto bueno. Saldrán solos a su hora, aunque apagues el equipo.' : 'Se crean uno detrás de otro. Deja la aplicación abierta y, cuando estén, míralos y dales el visto bueno.')),
      !empty && !asking && items.length < TODAY_MAX ? button('Crear uno más', () => create(1), 'quiet') : '',
      work.paused && work.waiting.length > 0 && !going(work.make) ? el('div', {className: 'warning'}, el('p', {}, `${work.paused} La cola está en pausa.`), el('div', {className: 'row'}, button('Seguir con la cola', async () => { await ask('/api/queue/resume', {}); await watch(); }))) : '');
    const count = el('form', {className: 'start', on: {submit: guard(async e => { e.preventDefault(); const n = Number(new FormData(e.target).get('count')); localStorage.setItem('videos-del-dia', n); await create(n); }), change: () => label()}},
      el('fieldset', {}, el('legend', {}, '¿Cuántos?'), radio('count', [['1', 'Uno'], ['2', 'Dos'], ['3', 'Tres']], localStorage.getItem('videos-del-dia') || '2')), el('button', {type: 'submit', className: 'button main big'}));
    const label = () => { $('button', count).textContent = `Crear ${videos(Number(new FormData(count).get('count')))}`; };
    label();
    drawGrid();
    const ready = items.filter(i => i.approved).length, nets = reachable(plan).map(n => NETWORKS[n]);
    const go = button(ready ? `Programar ${videos(ready)}` : 'Programar', () => start('/api/day/launch', {platforms: reachable(plan)}), 'main', {disabled: !ready || active()});
    foot.hidden = !items.some(i => i.state === 'ready');
    foot.replaceChildren(go, el('span', {className: 'faint'}, !ready ? 'Da el visto bueno a los que quieras programar.' : `${ready === 1 ? 'Saldrá' : 'Saldrán'} en ${listed(nets)}.`), plan.youtube ? '' : el('a', {href: '#/ajustes'}, 'Conectar YouTube'));
    const left = [empty && !asking && count, spare.length > 0 && !asking && items.length < TODAY_MAX && el('section', {className: 'by-kind'}, el('h2', {}, 'Ya tienes hechos'), el('p', {className: 'soft'}, 'Añádelos y se reparten con los demás.'),
        el('ul', {className: 'spare'}, spare.map(j => el('li', {}, el('img', {src: j.poster, alt: '', loading: 'lazy', width: 36, height: 64, on: {error: e => { e.target.style.visibility = 'hidden'; }}}), el('div', {}, el('b', {}, j.title), el('p', {className: 'faint num'}, [KINDS[j.format]?.name, j.seconds && clock(j.seconds), day(j.created)].filter(Boolean).join(' · '))),
          button('Añadir', () => send('add', {id: j.id}), 'quiet', {'aria-label': `Añadir a hoy: ${j.title}`})))))].filter(Boolean);
    side.replaceChildren(...[left.length > 0 && el('div', {}, left), hoursTable(plan.slots)].filter(Boolean));
  }
  const reload = async () => receive(await ask('/api/day'));
  const tick = guard(async endings => {
    const now = [work.make?.id, work.make?.job, work.make?.step, going(work.make), work.waiting.length, work.paused, active()].join('|');
    // Mientras se eligen los temas se pregunta de vez en cuando; una hora que ya no llega se cambia sola.
    if (endings.length || now !== seen || plan.asking && ++turn % 4 === 0) { seen = now; await reload(); }
    else plan.items.forEach(i => cards.get(i.id)?.sync(i));
    if (late() && !plan.asking && !tick.moving) await move();
  });
  /* A quien ya no llega a su hora se le busca otra, y se dice cuál. */
  async function move() {
    const before = new Map(plan.items.map(i => [i.id, i.at]));
    tick.moving = true;
    setTimeout(() => { tick.moving = false; }, 6e4);
    await send('refresh', {});
    const moved = plan.items.filter(i => before.has(i.id) && before.get(i.id) !== i.at);
    if (moved.length) notify(moved.map(i => `«${i.topic}» ya no llegaba a su hora: ahora sale ${whichDay(i.at).toLowerCase()} a las ${new Intl.DateTimeFormat('es', {hour: 'numeric', minute: '2-digit'}).format(new Date(i.at))}.`).join(' '));
  }
  draw();
  if (!plan.slots?.length || late()) guard(move)();
  return {title: 'Hoy', tick, synced: guard(reload), leave: () => { gone = true; }, node: el('div', {className: 'page today'}, top, grid, side, foot)};
}

/* ---------- Biblioteca ---------- */
const SENT = ['published', 'partial', 'scheduled'];
const SHELVES = {todos: ['Todos', s => s !== 'discarded'], pendientes: ['Por publicar', s => !['published', 'scheduled', 'discarded'].includes(s)], publicados: ['Publicados', s => SENT.includes(s)], descartados: ['Descartados', s => s === 'discarded']};
async function libraryPage(shelf = 'todos') {
  const {jobs} = await ask('/api/library'), grid = el('div', {className: 'shelf'});
  const search = el('input', {type: 'search', className: 'input', name: 'q', autocomplete: 'off', placeholder: 'Buscar por título…', 'aria-label': 'Buscar por título', on: {input: () => fill()}});
  const plain = text => text.toLowerCase().normalize('NFD').replace(/\p{M}/gu, '');
  const fill = () => {
    const found = jobs.filter(j => (SHELVES[shelf] || SHELVES.todos)[1](j.status) && plain(j.title).includes(plain(search.value.trim())));
    grid.replaceChildren(...(found.length ? found.map(poster) : [el('p', {className: 'soft'}, search.value ? 'Ningún título coincide con esa búsqueda.' : 'No hay videos en esta lista.')]));
  };
  fill();
  return {title: 'Biblioteca', tick: endings => { if (endings.length) route(); }, synced: route, node: el('div', {className: 'page'},
    el('header', {}, el('h1', {}, 'Biblioteca'), search),
    el('nav', {className: 'choice', 'aria-label': 'Filtrar', style: {width: 'fit-content'}}, Object.entries(SHELVES).map(([key, [name]]) =>
      el('label', {}, el('input', {type: 'radio', name: 'shelf', value: key, checked: key === shelf, on: {change: () => { location.hash = `#/biblioteca/${key}`; }}}), name))), grid)};
}

/* ---------- Resultados ---------- */
/* Parte del video que se ve de media. Se calcula con la duración: las redes solo dan segundos. */
const watched = (info, seconds) => info?.metrics?.seconds && seconds ? Math.min(1, info.metrics.seconds / seconds) : null;
const percent = n => new Intl.NumberFormat('es', {style: 'percent', maximumFractionDigits: 0}).format(n);
const median = list => { const s = list.filter(n => n !== null).sort((a, b) => a - b), m = s.length >> 1; return !s.length ? null : s.length % 2 ? s[m] : (s[m - 1] + s[m]) / 2; };
/* Qué tipo de video funciona mejor. Con la mediana, un solo éxito no decide por todos. */
const byKind = videos => compare('Por tipo de video', 'Tipo', Object.entries(KINDS).map(([key, k]) => [k.name, videos.filter(v => v.format === key)]));
/* El más visto del canal dura 2:38 y casi todos los demás, alrededor de un minuto: hay que ver si es por eso. */
const byLength = videos => compare('Por duración', 'Duración', [['Hasta 1:45', videos.filter(v => v.seconds && v.seconds <= 105)], ['Más largos', videos.filter(v => v.seconds > 105)]]);
function compare(heading, column, all) {
  // Uno recién publicado todavía no tiene cifras: contarlo como cero falsearía la comparación.
  const groups = all.map(([name, list]) => [name, list.filter(v => v.total > 0)]).filter(([, list]) => list.length);
  if (groups.length < 2) return false;
  const seen = v => median(['instagram', 'tiktok'].map(n => watched(v.platforms[n], v.seconds)));
  const rows = groups.map(([name, list]) => ({name, list, views: median(list.map(v => v.total)), seen: median(list.map(seen)), shares: median(list.map(v => v.shares))})).sort((a, b) => b.views - a.views);
  const few = rows.filter(r => r.list.length < 3).map(r => `«${r.name}»`);
  return el('section', {className: 'by-kind'}, el('h2', {}, heading), el('table', {}, el('caption', {className: 'sr'}, `Resultado de un video típico de cada grupo. ${heading}`),
    el('thead', {}, el('tr', {}, [column, 'Videos', 'Vistas', 'Parte vista', 'Compartidos'].map(t => el('th', {scope: 'col'}, t)))),
    el('tbody', {}, rows.map(r => el('tr', {}, el('th', {scope: 'row'}, el('b', {}, r.name)), el('td', {}, whole(r.list.length)), el('td', {className: 'total'}, whole(r.views), el('i', {className: 'bar-share', 'aria-hidden': 'true', style: {'--p': r.views / Math.max(1, rows[0].views)}})),
      el('td', {}, r.seen === null ? '–' : percent(r.seen)), el('td', {}, whole(r.shares)))))),
    el('p', {className: 'faint'}, `Cada cifra es la de un video típico de ese grupo (la mediana).${few.length ? ` De ${listed(few)} hay muy pocos todavía: la diferencia puede ser casualidad.` : ''}`));
}
const viewsIn = net => j => j.platforms[net]?.metrics?.views;
const ORDERS = {fecha: j => new Date(j.sent || j.created).getTime(), total: j => j.total, ...Object.fromEntries(Object.keys(NETWORKS).map(n => [n, viewsIn(n)])), compartidos: j => j.shares};
async function resultsPage(order = 'total') {
  const body = el('div', {className: 'results'}), when = el('p', {className: 'soft', 'aria-live': 'polite'});
  const key = ORDERS[order] ? order : 'total';
  const head = (name, label) => el('th', {scope: 'col', 'aria-sort': key === name ? 'descending' : 'none'}, el('a', {href: `#/resultados/${name}`}, label));
  const cell = (job, name) => {
    const info = job.platforms[name], seen = watched(info, job.seconds);
    if (!info) return el('td', {className: 'faint'}, '–');
    if (info.status === 'scheduled') return el('td', {className: 'soft'}, 'Programado');
    if (info.status !== 'success') return el('td', {className: 'bad'}, 'No llegó');
    if (!info.metrics) return el('td', {className: 'faint'}, info.confirmed ? 'Sin datos' : 'En camino');
    return el('td', {}, whole(info.metrics.views || 0), seen !== null && el('small', {}, `${percent(seen)} visto`));
  };
  const draw = ({jobs, synced}) => {
    const videos = jobs.filter(j => Object.keys(j.platforms || {}).length).map(j => {
      const sum = figure => Object.values(j.platforms).reduce((all, p) => all + (p.metrics?.[figure] || 0), 0);
      return {...j, total: sum('views'), shares: sum('shares')};
    }).sort((a, b) => (ORDERS[key](b) ?? -1) - (ORDERS[key](a) ?? -1));
    when.textContent = synced ? `Datos de ${ago(synced)}. Se actualizan solos cada pocas horas.` : 'Todavía no se han pedido los datos a las redes.';
    if (!videos.length) return body.replaceChildren(el('p', {className: 'soft'}, 'Cuando publiques un video, aquí verás cuánta gente lo ve y hasta dónde.'));
    const nets = ['instagram', 'tiktok', 'youtube', 'facebook'].filter(n => n !== 'facebook' || videos.some(v => v.platforms.facebook));
    const most = Math.max(1, ...videos.map(v => v.total)), lost = videos.filter(v => Object.values(v.platforms).some(p => p.status !== 'success' && p.status !== 'scheduled'));
    body.replaceChildren(...[
      lost.length > 0 && el('section', {className: 'warning'}, el('h2', {}, lost.length === 1 ? '1 video no llegó a todas las redes' : `${lost.length} videos no llegaron a todas las redes`),
        el('p', {className: 'soft'}, 'Ábrelos para ver el motivo y volver a publicarlos solo donde faltan.'),
        el('ul', {}, lost.map(v => el('li', {}, el('a', {href: `#/video/${v.id}`}, v.title), ' ', el('span', {className: 'faint'}, listed(Object.entries(v.platforms).filter(([, p]) => !['success', 'scheduled'].includes(p.status)).map(([n]) => NETWORKS[n] || n))))))),
      byKind(videos),
      byLength(videos),
      el('table', {}, el('caption', {className: 'sr'}, 'Vistas de cada video publicado, por red'),
        el('thead', {}, el('tr', {}, head('fecha', 'Video'), head('total', 'Vistas'), nets.map(n => head(n, NETWORKS[n])), head('compartidos', 'Compartidos'))),
        el('tbody', {}, videos.map(v => el('tr', {}, el('th', {scope: 'row'}, el('a', {href: `#/video/${v.id}`}, el('img', {src: v.poster, alt: '', loading: 'lazy', width: 36, height: 64, on: {error: e => { e.target.style.visibility = 'hidden'; }}}),
          el('span', {}, el('b', {}, v.title), el('small', {}, [day(v.sent || v.created), clock(v.seconds || 0), v.format !== 'historia' && KINDS[v.format]?.name].filter(Boolean).join(' · '))))),
          el('td', {className: 'total'}, whole(v.total), el('i', {className: 'bar-share', 'aria-hidden': 'true', style: {'--p': v.total / most}})), nets.map(n => cell(v, n)), el('td', {}, whole(v.shares))))))].filter(Boolean));
  };
  const refresh = button('Actualizar', async event => {
    const self = event.currentTarget || event.target;
    self.textContent = 'Preguntando a las redes…';
    try { draw(await ask('/api/sync', {})); await watch(); } finally { self.textContent = 'Actualizar'; }
  }, 'quiet');
  draw(await ask('/api/library'));
  return {title: 'Resultados', synced: async () => draw(await ask('/api/library')), node: el('div', {className: 'page'}, el('header', {}, el('div', {}, el('h1', {}, 'Resultados'), when), refresh), body)};
}

/* ---------- Comentarios ---------- */
/* Por qué merece respuesta cada comentario, en el orden en que conviene leerlos. */
const TALK = {
  corrige: ['Corrigen un dato', 'Compáralo con lo que dice el artículo. Si tienen razón, corrige el video o acláralo aquí.'],
  recuerda: ['Lo vivieron', 'Conocieron a la persona o el lugar. De aquí salen las mejores conversaciones.'],
  pregunta: ['Preguntan', ''],
  pide: ['Piden más', 'Escribieron la palabra que pedía el video o quieren saber más. La respuesta les cuenta algo que el video no dijo.'],
  propone: ['Proponen un tema', ''],
  felicita: ['Dan las gracias', ''],
};
/* Antes de algo que se publica. Cerrar con Escape es decir que no. */
const confirmed = (title, lines, yes) => new Promise(answer => {
  const box = el('dialog', {'aria-labelledby': 'asked', on: {close: () => { answer(box.returnValue === 'yes'); box.remove(); }}}, el('form', {method: 'dialog'},
    el('h2', {id: 'asked'}, title), ...lines.map(line => el('p', {className: 'soft'}, line)),
    el('div', {className: 'row'}, el('button', {className: 'button quiet', value: 'no'}, 'Ahora no'), el('button', {className: 'button main', value: 'yes'}, yes))));
  document.body.append(box);
  box.showModal();
});
const people = n => n === 1 ? '1 persona' : `${whole(n)} personas`;
async function commentsPage(kind = '') {
  let data = await ask('/api/comments'), gone = false, soon;
  // Lo que se escribe o se marca no se pierde al cambiar de página.
  const notes = JSON.parse(sessionStorage.getItem('respuestas') || '{}'), keep = (id, change) => { notes[id] = {...notes[id], ...change}; sessionStorage.setItem('respuestas', JSON.stringify(notes)); foot(); };
  const when = el('p', {className: 'soft', 'aria-live': 'polite'}), alone = el('section', {className: 'alone', 'aria-label': 'Respuestas automáticas'}), body = el('div', {className: 'talk'}), bar = el('footer');
  const tabs = el('nav', {className: 'choice', 'aria-label': 'Tipo de comentario', style: {width: 'fit-content'}});
  const refresh = button('Buscar nuevos', async () => { receive(await ask('/api/comments', {})); }, 'quiet');
  const text = i => notes[i.id]?.text ?? i.reply, ok = i => Boolean(text(i).trim()) && (notes[i.id]?.ok ?? i.state === 'approved');
  // Las que salen solas no pasan por el visto bueno.
  const goes = i => i.auto && (!i.state || i.state === 'sending'), leaves = i => data.alone && goes(i), chosen = () => data.items.filter(i => !leaves(i) && ok(i));
  const said = i => [el('header', {}, el('b', {}, `@${i.author}`), el('span', {}, `${NETWORKS[i.network] || i.network}, ${ago(i.at)}`), i.title && el('a', {href: `#/video/${i.job}`}, i.title)), el('blockquote', {}, i.text)];
  const visit = i => i.url && button(`Verlo en ${NETWORKS[i.network] || i.network}`, () => ask('/api/browse', {url: i.url}), 'plain');
  const ignore = i => button('No contestar', async () => { receive(await ask('/api/comments/skip', {id: i.id})); notify(`Sin respuesta para @${i.author}.`, {name: 'Deshacer', run: guard(async () => receive(await ask('/api/comments/skip', {id: i.id, away: false})))}); }, 'plain', {'aria-label': `No contestar a ${i.author}`});
  function card(i) {
    if (leaves(i)) return el('article', {className: 'comment'}, ...said(i), el('p', {className: 'answer'}, i.reply), i.state ? el('p', {className: 'faint', role: 'status'}, 'Enviando…')
      : el('div', {className: 'row'}, button('Contestar yo', async () => receive(await ask('/api/comments/take', {id: i.id})), 'quiet', {'aria-label': `Contestar yo a ${i.author}`}), visit(i), ignore(i)));
    const field = el('textarea', {className: 'input', name: 'reply', id: `reply-${i.id}`, rows: 2, maxLength: 500, lang: 'es', autocomplete: 'off', value: text(i), placeholder: 'Escribe tu respuesta…', on: {input: () => { keep(i.id, {text: field.value}); check.disabled = !field.value.trim(); }}});
    const check = el('input', {type: 'checkbox', name: 'ok', checked: ok(i), disabled: !text(i).trim(), on: {change: () => keep(i.id, {ok: check.checked})}});
    const says = {si: 'El artículo les da la razón', no: 'El artículo dice otra cosa', 'no consta': 'El artículo no lo menciona'}[i.kind === 'corrige' && i.right];
    return el('article', {className: 'comment'}, ...said(i),
      (says || i.quote) && el('div', {className: 'remark'}, says && el('b', {}, says), i.quote && el('p', {}, `«${i.quote}»`)),
      i.why && el('div', {className: 'remark open'}, el('b', {}, 'Te la deja a ti'), el('p', {}, i.why)),
      i.error && el('p', {className: 'bad'}, `No salió: ${i.error}`),
      el('label', {className: 'field', htmlFor: field.id}, el('span', {}, 'Tu respuesta')), field,
      el('div', {className: 'row'}, el('label', {className: 'check'}, check, 'Visto bueno'), visit(i),
        i.topic && button('Guardar como idea', async () => { await ask('/api/idea', {topic: i.topic, reason: `La pidió @${i.author} en los comentarios`}); notify(`«${i.topic}» ya está entre tus ideas.`); }, 'plain'), ignore(i)));
  }
  async function turnOn(ready) {
    const yes = await confirmed('¿Contestar sin que lo leas antes?', [`Las respuestas se publican con tu cuenta. ${ready ? `Empieza ahora con ${ready > 10 ? `10 de las ${ready} que ya están listas` : people(ready)} y` : 'Empieza ahora y'} sigue cada hora, mientras la aplicación esté abierta.`,
      'Lo delicado te lo sigue dejando a ti. Puedes apagarlo cuando quieras: se detiene al momento.'], 'Encender');
    if (!yes) return drawAlone();
    // Lo que el usuario ya había retocado o marcado sigue siendo suyo.
    for (const i of data.items.filter(i => i.auto && notes[i.id])) await ask('/api/comments/take', {id: i.id});
    receive(await ask('/api/comments/alone', {on: true}));
  }
  function drawAlone() {
    const ready = data.items.filter(i => i.auto && !i.state).length, yours = data.items.length - ready, last = data.done.find(i => i.alone), here = alone.contains(document.activeElement);
    const flip = el('input', {type: 'checkbox', role: 'switch', name: 'alone', checked: data.alone, on: {change: guard(async () => {
      try { if (flip.checked) await turnOn(ready); else receive(await ask('/api/comments/alone', {on: false})); } catch (e) { drawAlone(); throw e; }
    })}});
    const now = data.busy === 'contestando' ? 'En marcha: lee lo nuevo y contesta con pausas.' : [ready ? `Quedan ${people(ready)} por contestar en las próximas rondas.` : 'No queda nadie por contestar.', last && `La última salió ${ago(last.sent_at)}.`].filter(Boolean).join(' ');
    alone.replaceChildren(el('label', {className: 'check'}, flip, 'Respuestas automáticas'),
      el('p', {className: 'soft'}, data.alone ? 'Cada hora lee los comentarios nuevos y contesta a 10 personas como mucho, mientras la aplicación esté abierta.' : 'Una IA escribe, otra lo revisa y sale sin que tengas que leerlo. Lo delicado te lo deja a ti: muertes, familia, enfados o datos que no cuadran.'),
      el('p', {className: 'faint', role: 'status'}, ...(data.alone ? [now] : ready ? ['Ahora mismo ', el('a', {href: '#/comentarios/solas'}, ready === 1 ? 'saldría sola 1' : `saldrían solas ${whole(ready)}`), ` y te esperarían a ti ${whole(yours)}. Léelas antes de encenderlo.`] : ['Ahora no hay ninguna lista para salir sola.'])));
    if (here) flip.focus({preventScroll: true});
  }
  function foot() {
    const n = chosen().length, sending = data.busy === 'respondiendo', left = data.items.filter(i => i.state === 'approved').length;
    bar.hidden = !data.items.some(i => !leaves(i));
    bar.replaceChildren(button(sending ? 'Respondiendo…' : n ? `Responder a ${people(n)}` : 'Responder', async () => {
      const answers = chosen().map(i => ({id: i.id, text: text(i)}));
      receive(await ask('/api/comments/send', {answers}));
      answers.forEach(a => delete notes[a.id]);
      sessionStorage.setItem('respuestas', JSON.stringify(notes));
    }, 'main', {disabled: !n || Boolean(data.busy)}), el('span', {className: 'faint', role: 'status'}, sending ? `Quedan ${left}. Salen con pausas para no saturar las redes.` : data.busy === 'contestando' ? 'Espera a que terminen las automáticas.' : n ? 'Se publican con tu cuenta, una a una.' : 'Marca las respuestas que quieras publicar.'));
  }
  function draw() {
    const reading = data.busy === 'leyendo', count = key => data.items.filter(i => i.kind === key).length, mine = data.items.filter(i => !leaves(i)), ready = data.items.filter(goes);
    const views = [...(data.alone ? [['', 'Te esperan a ti', mine.length], ['solas', 'Saldrán solas', ready.length]] : [['', 'Todos', data.items.length], ...Object.entries(TALK).map(([key, [name]]) => [key, name, count(key)])]), ['hechas', 'Ya contestadas', data.done.length]];
    const shown = views.some(([key, , n]) => key === kind && n) || kind === 'solas' && ready.length ? kind : '';
    when.textContent = reading ? 'Leyendo los comentarios y preparando respuestas. La primera vez tarda varios minutos; puedes seguir con otra cosa.'
      : data.error || (data.at ? `Leídos ${ago(data.at)}.${data.alone ? '' : ' Nadie recibe nada sin tu visto bueno.'}` : 'La aplicación lee los comentarios de tus videos y te prepara una respuesta para los que la merecen.');
    refresh.disabled = Boolean(data.busy);
    refresh.textContent = data.at ? 'Buscar nuevos' : 'Leer los comentarios';
    alone.hidden = !data.at;
    tabs.hidden = !data.items.length && !data.done.length;
    tabs.replaceChildren(...views.filter(([key, , n]) => n || !key).map(([key, name, n]) =>
      el('label', {}, el('input', {type: 'radio', name: 'talk', value: key, checked: key === shown, on: {change: () => { location.hash = `#/comentarios/${key}`; }}}), `${name} ${whole(n)}`)));
    const answered = i => el('article', {className: 'comment'}, ...said(i), el('p', {className: 'answer'}, i.reply), el('div', {className: 'row'}, el('span', {className: 'faint'}, `${i.alone ? 'Automática' : 'Con tu visto bueno'}, ${ago(i.sent_at)}`), visit(i)));
    const groups = shown === 'hechas' ? [['Ya contestadas', 'Lo que se ha dicho en tu nombre. Si algo no te gusta, ábrelo en la red y bórralo.', data.done, answered]]
      : shown === 'solas' ? [data.alone ? ['Saldrán solas', 'Si prefieres contestar tú, dilo antes de que salga.', ready, card] : ['Saldrían solas', 'Esto contestaría la aplicación si enciendes las respuestas automáticas.', ready, card]]
      : data.alone ? [['Te esperan a ti', 'La aplicación no las envía sola. En cada una tienes el motivo.', mine, card]]
      : Object.entries(TALK).filter(([key]) => !shown || shown === key).map(([key, [name, hint]]) => [name, hint, data.items.filter(i => i.kind === key), card]);
    const rest = [data.quiet && `${whole(data.quiet)} sin nada que contestar`, data.unread && `${whole(data.unread)} por leer`].filter(Boolean), newest = i => i.sent_at || i.at;
    body.replaceChildren(...groups.filter(([, , items]) => items.length).map(([name, hint, items, show]) => el('section', {}, el('h2', {}, name), hint && el('p', {className: 'soft'}, hint), items.sort((a, b) => newest(b).localeCompare(newest(a))).map(show))),
      rest.length ? el('p', {className: 'faint'}, `Además, ${listed(rest)}.`) : '');
    drawAlone();
    foot();
  }
  function receive(next) {
    // Con el foco en un texto no se redibuja: se perdería lo que se está escribiendo.
    const typing = body.contains(document.activeElement?.closest('textarea')), changed = JSON.stringify(next) !== JSON.stringify(data);
    data = next;
    if (gone) return;
    if (changed && typing) { drawAlone(); foot(); } else if (changed) draw();
    look();
  }
  // Mientras lee o contesta, la página se pone al día cada pocos segundos; encendido y en reposo, cada minuto.
  function look() {
    clearTimeout(soon);
    if (!gone && (data.busy || data.alone)) soon = setTimeout(async () => { try { receive(await ask('/api/comments')); } catch { look(); } }, data.busy ? 4000 : 60000);
  }
  draw();
  look();
  return {title: 'Comentarios', leave: () => { gone = true; clearTimeout(soon); },
    node: el('div', {className: 'page today'}, el('header', {}, el('div', {}, el('h1', {}, 'Comentarios'), when), refresh), alone, tabs, body, bar)};
}

/* ---------- Guion ---------- */
const spoken = text => text.trim().split(/\s+/).filter(Boolean).length;
const MODELS = {'gemini-helium': 'Gemini Helium', 'gemini-4-hydrogen': 'Gemini Hydrogen', 'gemini-3.8-flash': 'Gemini 3.8 Flash', 'gemini-3.6-flash': 'Gemini 3.6 Flash', 'gemini-3.5-flash-lite': 'Gemini 3.5 Flash-Lite'};
/* Lo que cambió o discute el verificador, con la frase original a mano: también se equivoca. */
function remarkBox(remark, use) {
  if (!remark) return null;
  const [why, quote] = remark.why.split(/\s*Cita:\s*/);
  return el('div', {className: `remark ${remark.open ? 'open' : ''}`},
    el('b', {}, remark.open ? 'No está claro en el artículo' : 'El verificador cambió esta frase'), el('p', {}, why), quote && el('p', {}, el('span', {}, 'El artículo dice: '), el('q', {}, quote.trim())),
    remark.before && el('p', {}, el('span', {}, 'Antes decía: '), el('q', {}, remark.before)),
    remark.before && el('div', {className: 'row'}, button('Recuperar la frase original', () => use(remark.before))));
}

/* El guion entero para leerlo y corregirlo. Se guarda solo mientras se escribe. */
function scriptView(job, {record, again, discard}) {
  let saving = Promise.resolve();
  const status = el('span', {className: 'faint', 'aria-live': 'polite'}), count = el('span', {className: 'num'}), areas = [];
  const tally = () => {
    const total = areas.reduce((all, a) => all + spoken(a.value), 0), scenes = areas.filter(a => a.value.trim()).length;
    count.textContent = `${total} palabras · unos ${clock(total / 160 * 60)} de video · ${scenes} escenas`;
  };
  const save = (path, body) => {
    status.textContent = 'Guardando…';
    saving = saving.then(() => ask(path, body)).then(() => { status.textContent = 'Cambios guardados'; });
    return saving.catch(e => { saving = Promise.resolve(); status.textContent = ''; notify(e.message); });
  };
  const line = (s, i) => {
    const gone = el('p', {className: 'faint', hidden: Boolean(s.text)}, 'Sin texto: esta escena se quitará del video.');
    if (s.part && !/^(prueba|final)/.test(s.part)) gone.textContent = 'Sin texto. Esta parte hace falta: deja al menos una frase en ella.';
    let soon;
    const area = el('textarea', {className: 'input', name: `line-${s.n}`, id: `line-${s.n}`, rows: 2, maxLength: 320, autocomplete: 'off', lang: 'es', value: s.text, on: {input: () => {
      gone.hidden = Boolean(area.value.trim());
      tally();
      clearTimeout(soon);
      soon = setTimeout(() => save('/api/script', {id: job.id, lines: {[s.n]: area.value}}), 600);
    }}});
    const use = text => { area.value = text; area.dispatchEvent(new Event('input')); area.focus(); };
    area.dataset.part = s.part || '';
    areas.push(area);
    // Cada comienzo va con su titular. Los guiones antiguos solo tienen la frase.
    const others = s.n !== 1 ? [] : job.starts?.length > 1 ? job.starts.slice(1) : (job.openings || []).filter(o => o.trim() && o.trim() !== s.text).map(line => ({line}));
    const begin = o => { if (o.hook) { hook.value = o.hook; hook.dispatchEvent(new Event('change')); } use(o.line); };
    const leaves = s.leaves && el('div', {className: 'remark open'}, el('b', {}, 'Aquí podría irse la gente'), el('p', {}, `${s.leaves.replace(/^./, c => c.toUpperCase()).replace(/\.+$/, '')}.`), el('div', {className: 'row'}, button('Quitar esta escena', () => use(''))));
    return el('li', {}, s.part && s.part !== job.scenes[i - 1]?.part && el('h2', {}, partName(s.part)), el('label', {htmlFor: area.id, className: 'num'}, String(s.n), el('span', {className: 'sr'}, `. Frase de la escena ${s.n}`)), el('div', {}, area, gone, remarkBox(s.remark, use), leaves,
      others.length > 0 && el('div', {className: 'openings'}, el('p', {className: 'faint'}, 'Otros comienzos que propuso el guionista:'), others.map(o => el('button', {type: 'button', on: {click: () => begin(o)}}, o.line, o.hook && el('small', {}, `Titular: ${o.hook}`))))));
  };
  /* Antes de grabar se guarda todo otra vez: así no se pierde un cambio que fallara. */
  const send = async () => {
    if (areas.filter(a => a.value.trim()).length < 4) throw new Error('El guion necesita al menos 4 escenas con texto.');
    const lost = areas.find(({dataset: {part}}) => part && !/^(prueba|final)/.test(part) && !areas.some(b => b.dataset.part === part && b.value.trim()));
    if (lost) { lost.focus(); throw new Error(`Falta la parte «${partName(lost.dataset.part)}». Escribe su frase.`); }
    await saving.catch(() => {});
    await ask('/api/script', {id: job.id, lines: Object.fromEntries(areas.map((a, i) => [job.scenes[i].n, a.value]))});
    await record();
  };
  const hook = el('input', {className: 'input', name: 'hook', maxLength: 70, autocomplete: 'off', value: job.hook || '', on: {change: () => save('/api/edit', {id: job.id, hook: hook.value})}});
  const doubts = job.scenes.filter(s => s.remark?.open).length, changed = job.scenes.filter(s => s.remark && !s.remark.open).length;
  const summary = [doubts && `${doubts} ${doubts === 1 ? 'frase no está clara' : 'frases no están claras'} en el artículo`, changed && `${changed} ${changed === 1 ? 'la cambió' : 'las cambió'} el verificador`].filter(Boolean);
  /* Lo que dijo el espectador de prueba. Lo corregido se enseña plegado: se puede recuperar copiándolo. */
  const cut = job.viewer?.cut || [], left = job.scenes.filter(s => s.leaves).length, all = cut.length + left;
  const told = `Un espectador de prueba leyó el borrador y se habría ido en ${all === 1 ? 'un momento' : `${all} momentos`}. ${!cut.length ? 'Los verás señalados.' : !left ? 'Ya están corregidos.' : `${left === 1 ? 'Queda 1 señalado' : `Quedan ${left} señalados`} y el resto ya está corregido.`}`;
  const viewer = all > 0 && (cut.length ? el('details', {className: 'viewer'}, el('summary', {}, told), el('ul', {}, cut.map(c => el('li', {}, el('q', {}, c.line), el('span', {}, `${c.why.replace(/\.+$/, '')}.`))))) : el('p', {className: 'soft'}, told));
  const node = el('div', {className: 'script'}, el('header', {}, el('h1', {}, job.topic || job.title), el('p', {className: 'facts'}, el('span', {}, job.format === 'historia' ? 'Guion listo para grabar' : `${KINDS[job.format]?.name} · guion listo para grabar`), count, job.writer && el('span', {}, `Escrito por ${MODELS[job.writer] || job.writer}`)),
    job.unchecked ? el('p', {className: 'warning'}, 'No se encontró un artículo de referencia: comprueba tú los datos.') : summary.length > 0 && el('p', {className: 'soft'}, `Revisa sobre todo lo señalado: ${listed(summary)}.`), viewer),
    el('label', {className: 'field'}, el('span', {}, 'Titular de los primeros segundos'), hook), el('ol', {}, job.scenes.map(line)),
    el('footer', {}, button('Grabar y montar', send, 'main'), button('Escribir otro guion', again, 'quiet'), button('Descartar', discard, 'plain'), status));
  tally();
  return node;
}

/* ---------- Video ---------- */
const STATES_OF = {success: 'En camino', scheduled: 'Programado'};
async function videoPage(id) {
  let job = await ask(`/api/job?id=${id}`), score = null, open = 0, version = 0, saying = null;
  const player = new Player(t => mark(t));
  const desk = el('div', {className: 'desk'}), list = el('ol', {className: 'scenes'}), head = el('div', {className: 'title'}), panel = el('div'), log = el('pre', {className: 'log', tabIndex: 0});
  const studio = el('div', {className: `studio ${job.tall ? '' : 'wide'}`}, player.node, desk), node = el('div', {}, studio);
  const mine = () => taskOf(id);
  const building = () => ['create', 'script', 'record', 'repair'].includes(mine()?.kind);
  const exporting = () => mine()?.kind === 'export';
  const queued = () => work.waiting.find(o => o.job === id);

  const mark = t => {
    const now = job.scenes.findIndex(s => t >= s.a && t < s.b);
    if (now === mark.now) return;
    mark.now = now;
    [...list.children].forEach((li, i) => li.classList.toggle('now', i === now));
  };
  const change = guard(async body => {
    await ask('/api/edit', {id, ...body});
    await refresh();
  });
  const again = async () => {
    const now = await start('/api/create', {topic: job.topic, format: job.format, minutes: job.minutes || 1.15, tall: job.tall, review: job.status === 'script'});
    if (now) location.hash = '#/creando';
    else notify(QUEUED);
  };
  const discard = async () => {
    const away = job.status !== 'discarded';
    await ask('/api/discard', {id, away});
    await refresh();
    notify(away ? 'Descartado. Los archivos siguen en tu disco.' : 'Recuperado.', away && {name: 'Deshacer', run: guard(async () => { await ask('/api/discard', {id, away: false}); await refresh(); })});
  };
  const record = async () => {
    const now = await start('/api/record', {id});
    if (!now) notify(QUEUED);
    await refresh();
  };

  /* Cómo se ve cada escena en el montaje, según la partitura. */
  function shown(s) {
    if (score) {
      const kinds = new Set(score.shots.filter(k => k.scene === s.n - 1).map(k => k.kind === 'map' ? 'Mapa' : k.soft ? 'Texto' : 'Foto'));
      return [...kinds].join(' y ').toLowerCase().replace(/^./, c => c.toUpperCase());
    }
    return s.hidden || s.failing || s.audit === 'graphic' ? 'Sin foto' : 'Foto';
  }
  /* Las fotos que de verdad salen en una escena: la suya, si vale, y las que la acompañan. */
  function photosOf(s) {
    const own = s.image && !s.failing && s.audit !== 'rejected' && s.source !== 'procedural' ? [{id: String(s.n), image: s.image, credit: s.credit, dropped: s.dropped, clip: s.clip}] : [];
    return s.hidden ? [] : [...own, ...(s.more || [])];
  }
  const thumb = (photo, off) => el('img', {className: `thumb ${off ? 'off' : ''}`, src: `/thumb?id=${id}&n=${photo.id}&v=${encodeURIComponent(photo.image.split('v=').pop())}`, alt: '', loading: 'lazy', width: 54, height: 96});
  function sceneItem(s) {
    const photos = photosOf(s), seen = photos.filter(p => !p.dropped), usable = seen.length > 0, expanded = open === s.n;
    const origin = !s.source ? (building() ? 'Buscando imagen…' : '') : usable ? SOURCES[s.source] || 'Foto de archivo' : s.hidden ? 'Foto oculta por ti' : s.audit === 'graphic' ? '' : 'Sin imagen fiable';
    const item = el('li', {className: 'scene'},
      el('button', {type: 'button', 'aria-expanded': String(expanded), on: {click: () => {
        open = expanded ? 0 : s.n;
        if (score && s.a !== null) {
          // Pasada la transición de entrada, para ver el plano y no la mezcla.
          const first = score.shots.find(k => k.scene === s.n - 1);
          guard(() => player.seek(Math.min(first ? first.a + first.enter.d / 2 + .35 : s.a, s.b - .1)))();
        }
        drawScenes();
        const item = list.children[s.n - 1];
        item.firstChild.focus({preventScroll: true});
        item.scrollIntoView({block: 'nearest', behavior: 'smooth'});
      }}},
        usable ? thumb(seen[0]) : s.image && s.source !== 'procedural' ? thumb({id: s.n, image: s.image}, true) : el('span', {className: 'thumb'}),
        el('span', {className: 'line'}, s.text),
        el('span', {className: 'how num'}, s.part && el('span', {}, partName(s.part)), s.a !== null && s.a !== undefined && el('span', {}, clock(s.a)), job.previewable && el('span', {}, shown(s)), origin && el('span', {}, origin), seen.length > 1 && el('span', {}, `${seen.length} imágenes`), seen.some(p => p.clip) && el('span', {}, 'Con video'), s.place && el('span', {}, s.place))));
    if (expanded && job.previewable && !building()) item.append(tools(s, usable));
    return item;
  }
  function tools(s, usable) {
    const query = el('input', {className: 'input', name: 'query', autocomplete: 'off', value: s.query || s.place || '', placeholder: 'Lugar, persona u objeto…', 'aria-label': `Qué buscar para la escena ${s.n}`});
    const hunt = (how = {}) => { if (!query.value.trim()) { query.focus(); throw new Error('Escribe qué quieres ver en la escena.'); } return start('/api/scene/search', {id, n: s.n, query: query.value, ...how}); };
    const file = el('input', {type: 'file', accept: 'image/*,video/*,.mkv', className: 'sr', on: {change: guard(async () => {
      const chosen = file.files[0];
      if (chosen?.size > 250e6) throw new Error('Ese video pesa demasiado: máximo 250 MB. Recórtalo antes; solo se usan los primeros 20 segundos.');
      if (chosen) await start(`/api/scene/file?id=${id}&n=${s.n}&name=${encodeURIComponent(chosen.name)}`, chosen, true);
    })}});
    const line = el('textarea', {className: 'input', name: 'line', id: `say-${s.n}`, rows: 2, maxLength: 320, autocomplete: 'off', lang: 'es', value: saying?.n === s.n ? saying.text : s.text, on: {input: () => note()}});
    const say = el('button', {type: 'submit', className: 'button'}), spokenAs = saying?.n === s.n ? saying.tone : s.tone || '';
    const tone = job.acts && el('select', {className: 'input', name: 'tone', on: {change: () => note()}}, Object.entries(TONES).map(([value, name]) => el('option', {value, selected: value === spokenAs}, name)));
    const note = () => { saying = {n: s.n, text: line.value, tone: tone ? tone.value : ''}; ready(); };
    const ready = () => {
      const recording = mine()?.title === 'Regrabando la frase' && saying?.n === s.n;
      say.textContent = recording ? 'Grabando…' : 'Regrabar esta frase';
      line.readOnly = recording;
      say.disabled = !line.value.trim() || line.value.trim() === s.text && (!tone || tone.value === (s.tone || '')) || active();
    };
    ready();
    const made = /IA$/.test(SOURCES[s.source] || '');
    return el('div', {className: 'tools'},
      el('form', {className: 'say-again', on: {submit: guard(async e => { e.preventDefault(); say.disabled = true; try { await start('/api/scene/rewrite', {id, n: s.n, text: line.value, ...(tone ? {tone: tone.value} : {})}); } finally { ready(); } })}},
        el('label', {className: 'field', htmlFor: line.id}, el('span', {}, 'Lo que dice la voz')), line, el('div', {className: 'row'}, tone && el('label', {className: 'inline'}, el('span', {}, 'Tono'), tone), say, el('span', {className: 'faint'}, 'Se graba solo esta frase, con la misma voz.'))),
      s.remark && !s.remark.open && remarkBox(s.remark, text => { line.value = text; line.dispatchEvent(new Event('input')); line.focus(); }),
      el('div', {className: 'field'}, el('span', {}, 'Lo que se ve'),
        (s.source !== 'manual' && (s.credit || s.reason)) && el('p', {className: 'faint'}, [usable && s.source !== 'manual' && s.credit, usable && s.source !== 'manual' && s.license, !usable && s.reason].filter(Boolean).join(' · ')),
        el('form', {className: 'hunt', on: {submit: e => { e.preventDefault(); guard(hunt)(); }}}, query, button('Buscar foto', () => hunt()), button('Buscar video', () => hunt({clip: true})), button('Crear con IA', () => hunt({ai: true})))),
      (photosOf(s).length > 1 || photosOf(s).some(p => p.clip)) && el('ul', {className: 'gallery', 'aria-label': `Fotos de la escena ${s.n}`}, photosOf(s).map(p => el('li', {}, thumb(p, p.dropped), el('p', {className: 'faint'}, p.clip && el('b', {}, 'Video. '), p.credit || 'Foto de archivo'),
        button(p.dropped ? 'Volver a ponerla' : 'Quitar', () => change({photo: p.id, drop: !p.dropped}), 'plain', {'aria-label': `${p.dropped ? 'Volver a poner' : 'Quitar'} ${p.clip ? 'el video' : 'la foto'} ${p.credit || p.id}`})))),
      Object.keys(job.sounds || {}).length > 0 && el('label', {className: 'field heard'}, el('span', {}, 'Lo que se oye de fondo'), el('select', {className: 'input', name: 'sound', on: {change: e => change({scene: s.n, sound: e.target.value})}},
        [['', 'Nada'], ...Object.entries(job.sounds).sort((a, b) => a[1].localeCompare(b[1], 'es'))].map(([value, name]) => el('option', {value, selected: value === (job.quiet ? '' : s.sound || '')}, name)))),
      el('div', {className: 'row'}, el('label', {className: 'button quiet'}, file, 'Usar una foto o un video mío…'),
        usable && button('Contarla sin fotos', () => change({scene: s.n, hidden: true}), 'plain'),
        s.hidden && button('Volver a mostrar sus fotos', () => change({scene: s.n, hidden: false}), 'plain'),
        !usable && !s.hidden && s.image && s.source !== 'procedural' && !made && button('Usar esta imagen de todos modos', () => start('/api/scene/accept', {id, n: s.n}), 'plain')));
  }
  function drawScenes() {
    list.replaceChildren(...(job.scenes.length ? job.scenes.map(sceneItem) : [el('li', {className: 'soft'}, 'Aparecerán aquí en cuanto el guion esté escrito.')]));
    mark.now = -2;
    if (score) mark(player.at);
  }

  function drawHead() {
    const [label, tone] = STATUS[job.status] || ['', ''], busy = active(), waits = queued();
    const facts = [job.format !== 'historia' && el('span', {}, KINDS[job.format]?.name), job.twin && !job.twin.copy && el('span', {}, 'Otro comienzo'), el('span', {className: tone}, building() ? (mine().kind === 'script' ? 'Escribiendo el guion' : 'Creando el video') : waits ? 'En cola para grabarse' : label), job.seconds && el('span', {className: 'num'}, clock(job.seconds)), job.created && el('span', {}, day(job.created)),
      job.megabytes && el('span', {className: 'num'}, `${decimal(job.megabytes, 0)}\u00a0MB`)];
    const actions = building() ? [button('Detener', () => ask('/api/cancel', {task: mine().id}), 'quiet')] : waits ? [button('Quitar de la cola', async () => { await ask('/api/queue/remove', {task: waits.id}); await watch(); await refresh(); }, 'quiet')] : [
      job.previewable && (exporting() ? el('button', {type: 'button', className: 'button main num', id: 'exporting', disabled: true}, 'Montando…') : !job.current && button('Crear MP4', () => start('/api/export', {id}), 'main', {disabled: busy})),
      !job.previewable && job.topic && button('Empezar de nuevo', again, 'main'),
      job.video && button('Ver el MP4', () => ask('/api/open', {id, what: 'video'}), 'quiet'),
      button('Abrir carpeta', () => ask('/api/open', {id}), 'quiet'),
      job.plan && el('a', {className: 'button plain', href: '#/hoy'}, 'Videos de hoy'),
      job.current && job.previewable && job.format === 'historia' && button('Crónica para la web', () => start('/api/web', {id}), 'plain', {disabled: busy, title: 'Escribe un artículo largo con esta historia y lo publica en tu web'}),
      button(job.status === 'discarded' ? 'Recuperar' : 'Descartar', discard, 'plain'),
    ];
    head.replaceChildren(el('h1', {}, building() && !job.reviewed ? mine().title : job.title), el('p', {className: 'facts'}, facts.filter(Boolean)), el('div', {className: 'row'}, actions.filter(Boolean)));
  }
  function drawPanel() {
    const parts = [], task = mine();
    if (building()) {
      const {step, part, kind} = task, {scenes} = job, repair = kind === 'repair';
      const found = `${scenes.filter(s => s.source).length} de ${scenes.length}`;
      const stages = kind === 'script' ? [['Guion', false, 'Escribiendo']] : [['Guion', scenes.length > 0, 'Escribiendo'], ['Voz', repair || step >= 3, step === 2 && 'Grabando'], ['Subtítulos', repair || scenes.some(s => s.a !== null && s.a !== undefined), step === 3 && 'Sincronizando'],
        ['Imágenes', step >= 5, scenes.length > 0 && found], ['Montaje', step >= 6, step === 5 && `${Math.round(part * 100)}\u00a0%`]];
      parts.push(el('ol', {className: 'steps'}, stages.map(([name, done, doing]) => el('li', {'data-state': done ? 'done' : '', 'aria-current': !done && doing && 'step'}, el('span', {}, name), el('span', {className: 'num'}, done ? 'Hecho' : doing || '')))));
    } else if (job.previewable) {
      const hook = el('input', {className: 'input', name: 'hook', maxLength: 70, autocomplete: 'off', value: job.hook || '', on: {change: () => change({hook: hook.value})}});
      const mood = el('select', {className: 'input', name: 'mood', on: {change: () => change({mood: mood.value})}}, Object.entries(MOODS).map(([value, name]) => el('option', {value, selected: value === (job.silent ? 'none' : job.mood)}, name)));
      parts.push(el('div', {className: 'look'}, el('label', {className: 'field'}, el('span', {}, 'Titular de los primeros segundos'), hook), el('label', {className: 'field'}, el('span', {}, 'Música y color'), mood), soundsRow()));
      if (job.reasons?.length && job.status !== 'published') parts.push(el('div', {className: 'warning'}, el('b', {}, 'Antes de publicarlo'), job.reasons.map(r => el('p', {className: 'soft'}, r)),
        job.scenes.some(s => s.failing) && el('div', {className: 'row'}, button('Buscar las imágenes que faltan', () => start('/api/repair', {id}), '', {disabled: active()}))));
      parts.push(...[reviewBox(), leavingBox(), startsBox(), openingBox()].filter(Boolean), publishBox());
    }
    const lines = ['make', 'finish'].filter(d => work[d]?.job === id).flatMap(d => work.logs[d]);
    if (lines.length) {
      log.textContent = lines.slice(-300).join('\n');
      parts.push(el('details', {open: panel.querySelector('details')?.open}, el('summary', {}, 'Registro técnico'), log));
    }
    panel.replaceChildren(el('div', {style: {display: 'grid', gap: '20px'}}, parts));
  }

  /* Lo que vio el revisor final, con el arreglo a mano. Lo que ya se ha quitado no se repite. */
  function reviewBox() {
    const found = job.review, again = label => button(label, () => start('/api/review', {id}), 'quiet', {disabled: active()});
    const section = (...kids) => el('section', {className: 'review'}, el('h2', {}, 'Revisor'), ...kids);
    const gone = f => { const s = job.scenes[f.scene - 1]; return f.kind === 'photo' && (!s || s.hidden || (/[a-z]$/.test(f.photo) ? s.more?.find(m => m.id === f.photo)?.dropped !== false : s.dropped)); };
    if (mine()?.kind === 'review') return section(el('p', {className: 'soft'}, 'Mirando el video…'));
    if (!found) return job.current && section(el('p', {className: 'soft'}, 'Mira el video terminado y señala las fotos que no encajan y las faltas de ortografía.'), el('div', {className: 'row'}, again('Revisar el video')));
    if (found.error) return section(el('p', {className: 'soft'}, found.error), job.current && el('div', {className: 'row'}, again('Volver a intentarlo')));
    const left = found.findings.filter(f => !gone(f)), typos = left.filter(f => f.kind === 'spelling');
    if (!left.length) return section(el('p', {className: 'soft'}, found.findings.length || !job.current ? 'No queda nada por corregir. Crea el MP4 para que lo vuelva a mirar.' : found.unread ? `Ha mirado ${found.looks || 0} fotos y no ha visto fallos. Los textos no los ha podido repasar: léelos tú.` : `Ha mirado ${found.looks || 0} fotos y todos los textos, y no ha visto fallos. También se equivoca: míralo entero.`),
      found.unread && job.current && el('div', {className: 'row'}, again('Volver a revisar')));
    const show = (f, name) => {
      open = f.scene;
      drawScenes();
      const field = $(`[name=${name}]`, list.children[f.scene - 1]);
      if (name === 'query' && f.search) field.value = f.search;
      field.scrollIntoView({block: 'center', behavior: 'smooth'});
      field.focus({preventScroll: true});
    };
    return section(el('ul', {}, left.map(f => el('li', {}, button(clock(f.at), () => player.seek(f.kind === 'voice' ? Math.max(0, f.at - 1) : f.at + .3), 'quiet num', {'aria-label': `Ver el segundo ${clock(f.at)}`}), el('p', {}, f.what),
        f.kind === 'photo' && el('div', {className: 'row'}, !/[a-z]$/.test(f.photo) && button('Buscar otra', () => show(f, 'query'), 'plain'), button('Quitar la foto', () => change({photo: f.photo, drop: true}), 'plain')),
        f.kind === 'voice' && el('div', {className: 'row'}, button('Regrabar la frase', () => start('/api/scene/rewrite', {id, n: f.scene, text: job.scenes[f.scene - 1].text, again: true}), 'plain', {disabled: active()})),
        f.kind === 'word' && f.scene > 0 && el('div', {className: 'row'}, button('Cambiar la frase', () => show(f, 'line'), 'plain'))))),
      typos.length > 0 && el('div', {className: 'row'}, button(typos.length === 1 ? 'Corregir la falta' : 'Corregir las faltas', () => start('/api/spelling', {id}), '', {disabled: active()}), el('span', {className: 'faint'}, 'Cambia el texto en pantalla; la voz no se toca.')),
      el('p', {className: 'faint'}, 'El revisor también se equivoca. Si algo está bien, déjalo.'));
  }

  /* En qué momento se va la gente. YouTube da la curva entera; las demás, solo el tiempo medio. */
  function leavingBox() {
    const points = job.platforms?.youtube?.retention?.points || [], total = job.seconds, sceneAt = t => job.scenes.find(s => t >= s.a && t < s.b);
    const mean = ['instagram', 'tiktok', 'facebook'].map(n => [NETWORKS[n], job.platforms?.[n]?.metrics?.seconds]).filter(([, s]) => s && total);
    if (!total || !points.length && !mean.length) return false;
    const section = (...kids) => el('section', {className: 'review leaving'}, el('h2', {}, 'Dónde se va la gente'), ...kids), short = text => text.length > 70 ? `${text.slice(0, 68).replace(/\s\S*$/, '')}…` : text;
    const usual = mean.length > 0 && el('p', {className: 'soft'}, `De media se ven ${listed(mean.map(([n, s]) => `${decimal(s, 0)} segundos en ${n}`))}${sceneAt(Math.max(...mean.map(([, s]) => s))) ? `: hasta «${short(sceneAt(Math.max(...mean.map(([, s]) => s))).text)}»` : ''}.`);
    if (!points.length) return section(usual, !job.youtube && el('p', {className: 'faint'}, 'Con YouTube conectado verás el segundo exacto. ', el('a', {href: '#/ajustes'}, 'Conectar YouTube')));
    const at = t => { const x = t / total, n = points.findIndex(([p]) => p >= x); return points[n < 0 ? points.length - 1 : n][1]; };
    const drops = job.scenes.filter(s => s.b > s.a).map(s => ({s, lost: (at(s.a) - at(s.b)) / Math.max(.01, at(s.a))})).filter(d => d.lost > .05).sort((a, b) => b.lost - a.lost).slice(0, 2);
    const top = Math.max(1, ...points.map(([, r]) => r)), path = points.map(([x, r], n) => `${n ? 'L' : 'M'}${(x * 100).toFixed(1)} ${(40 - r / top * 40).toFixed(1)}`).join('');
    const chart = el('div', {}), [end] = points.slice(-1);
    chart.innerHTML = `<svg viewBox="0 0 100 40" preserveAspectRatio="none" role="img" aria-label="Al final queda el ${percent(end[1])} de quienes empezaron"><line x1="0" y1="40" x2="100" y2="40"/><path d="${path}"/></svg>`;
    return section(chart, el('ul', {}, drops.map(({s, lost}) => el('li', {}, button(clock(s.a), () => player.seek(s.a + .3), 'quiet num', {'aria-label': `Ver el segundo ${clock(s.a)}`}), el('p', {}, `Aquí se va el ${percent(lost)}: «${short(s.text)}»`)))), usual,
      el('p', {className: 'faint'}, 'La curva es la de YouTube. Lo que pierde a mucha gente conviene acortarlo la próxima vez.'));
  }

  /* Los sonidos de fondo del video: quitarlos todos o ponerlos si se hizo sin ellos. Cada uno se cambia en su escena. */
  function soundsRow() {
    if (!Object.keys(job.sounds || {}).length) return false;
    const used = [...new Set(job.scenes.map(s => job.sounds[s.sound]).filter(Boolean))];
    return el('div', {className: 'row sounds'}, used.length ? el('label', {className: 'check'}, el('input', {type: 'checkbox', name: 'sounds', checked: !job.quiet, on: {change: e => change({quiet: !e.target.checked})}}), el('span', {}, `Sonidos de fondo: ${listed(used.map(n => n.toLowerCase()))}`))
      : button('Poner sonidos de fondo', () => start('/api/sounds', {id}), 'quiet', {disabled: active(), title: 'Campanas, lluvia, un mercado… según lo que cuente cada escena'}));
  }

  /* Tres maneras de empezar, dibujadas con el mismo motor que monta el video. Se rehacen solo si cambia algo de ellas. */
  const starts = {node: el('section', {className: 'review'}), key: '', films: []};
  const dropStarts = () => starts.films.splice(0).forEach(f => f.dispose());
  function startsBox() {
    const sent = Object.values(job.platforms || {}).some(p => ['success', 'scheduled'].includes(p.status));
    if (job.format !== 'historia' || sent || !job.previewable) { dropStarts(); starts.key = ''; return false; }
    paintStarts();
    return starts.node;
  }
  function paintStarts() {
    const doing = ['Cambiando el comienzo', 'Escribiendo otros comienzos'].includes(mine()?.title) && mine().title, key = JSON.stringify([job.starts, score?.heroes, active(), doing]);
    if (!score) return starts.node.replaceChildren(el('h2', {}, 'Comienzo'), el('p', {className: 'soft'}, 'Lo verás aquí en cuanto esté lista la vista previa.'));
    if (key === starts.key) return;
    starts.key = key;
    dropStarts();
    const hint = text => el('p', {className: 'soft'}, text), free = new Set((score.heroes || []).slice(1));
    // La foto de la escena que más se parece a la frase; si no la hay, la siguiente más llamativa.
    const photoOf = s => { const mine = [...free].find(id => parseInt(id, 10) === s.scene) || [...free][0] || ''; free.delete(mine); return mine; };
    const more = el('div', {className: 'row'}, button('Proponer otros comienzos', () => start('/api/start/more', {id}), '', {disabled: active()}));
    starts.node.replaceChildren(el('h2', {}, 'Comienzo'), ...(doing ? [el('p', {className: 'soft', role: 'status'}, doing === 'Cambiando el comienzo' ? 'Grabando la primera frase…' : 'Escribiendo otros comienzos…')]
      : job.starts.length < 2 ? [hint('La mayoría decide en los tres primeros segundos. Pide otras dos maneras de empezar y quédate con la que más te pare.'), more]
      : [hint('La mayoría decide en los tres primeros segundos. Quédate con el que te haría parar a ti: solo se graba la primera frase.'), el('div', {className: 'starts'}, job.starts.map((s, n) => startCard(s, n, n ? photoOf(s) : ''))), job.starts.length < 3 && more].filter(Boolean)));
  }
  function startCard({line, hook}, n, photo) {
    const canvas = el('canvas', {}), still = .7;
    let film, running = 0;
    // Se ve al pasar por encima o al pulsarlo; con las animaciones desactivadas, se queda en la imagen.
    const play = () => {
      if (!film || matchMedia('(prefers-reduced-motion: reduce)').matches) return;
      const turn = ++running, from = performance.now();
      const step = now => {
        const t = (now - from) / 1000;
        if (turn !== running || !starts.films.includes(film)) return;
        film.draw(t < 2.8 ? t : still);
        if (t < 2.8) requestAnimationFrame(step);
      };
      requestAnimationFrame(step);
    };
    guard(async () => {
      const plan = await ask(`/api/start?id=${id}&hook=${encodeURIComponent(hook || '')}${photo ? `&photo=${photo}` : ''}`);
      if (player.gone || !canvas.isConnected) return;
      const made = await new Film({...plan, shots: plan.shots.filter(k => k.a < 3), texts: plan.texts.filter(x => x.type === 'hook' && !x.loop), captions: []}, {scale: .25, canvas}).open(still);
      if (player.gone || !canvas.isConnected) return made.dispose();
      film = made;
      starts.films.push(film);
      film.draw(still);
    })();
    return el('div', {}, el('button', {type: 'button', className: 'start', 'aria-label': `Ver el comienzo ${n + 1}: ${hook}`, on: {click: play, pointerenter: play}}, canvas), el('p', {}, `«${line}»`),
      n ? button('Usar este', () => start('/api/start', {id, line, hook, photo}), 'quiet', {disabled: active(), 'aria-label': `Usar el comienzo ${n + 1}`}) : el('b', {className: 'ok'}, 'En uso'));
  }

  /* Dos comienzos para el mismo video: Instagram los enseña primero a quien no sigue la cuenta. */
  function openingBox() {
    const {twin} = job, own = job.platforms?.instagram, theirs = twin?.platforms?.instagram, section = (...kids) => el('section', {className: 'review'}, el('h2', {}, 'Probar dos comienzos'), ...kids);
    if (job.format !== 'historia' || !twin && (own?.status === 'success' || own?.status === 'scheduled' || !job.current)) return false;
    if (mine()?.kind === 'variant') return section(el('p', {className: 'soft', role: 'status'}, 'Creando otro comienzo. Tarda unos minutos.'));
    if (!twin) return section(el('p', {className: 'soft'}, 'La mayoría decide en los primeros segundos. Crea otra versión con otra primera frase, publica las dos como prueba en Instagram y quédate con la que se ve más.'),
      el('div', {className: 'row'}, button('Crear otro comienzo', () => start('/api/variant', {id}), '', {disabled: active()})));
    const version = (name, line, poster, info, seconds, link) => el('div', {}, poster ? el('img', {src: poster, alt: '', width: 54, height: 96}) : el('span', {className: 'thumb'}), el('b', {}, name), el('p', {}, `«${line}»`),
      el('p', {className: 'faint num'}, info?.metrics ? `${whole(info.metrics.views || 0)} vistas${watched(info, seconds) !== null ? ` · ${percent(watched(info, seconds))} visto` : ''}` : info ? STATES_OF[info.status] || 'No llegó' : link || ''));
    const pair = el('div', {className: 'versus'}, version('Este', job.scenes[0]?.text || '', `/poster?id=${id}&v=${job.megabytes || 0}`, own, job.seconds), version(el('a', {href: `#/video/${twin.id}`}, 'El otro'), twin.line || '', twin.poster, theirs, twin.seconds));
    const went = info => ['success', 'scheduled'].includes(info?.status);
    if (went(own) && went(theirs)) {
      const [a, b] = [watched(own, job.seconds), watched(theirs, twin.seconds)], enough = Math.min(own.metrics?.views || 0, theirs.metrics?.views || 0) >= 200 && a !== null && b !== null;
      const best = enough && Math.abs(a - b) >= .03 && (a > b ? ['Este', own] : ['El otro', theirs]);
      return section(pair, el('p', {className: 'soft'}, best ? `${best[0]} retiene más. Ábrelo en Instagram y compártelo con tus seguidores; el que pierde puedes borrarlo.` : enough ? 'Van casi igual: comparte el que más te guste.' : 'Todavía es pronto. Con al menos 200 vistas en cada uno se podrán comparar; suele hacer falta un par de días.'),
        best?.[1].link && el('div', {className: 'row'}, button('Abrir en Instagram', () => ask('/api/browse', {url: best[1].link}), '')));
    }
    const seen = el('input', {type: 'checkbox', name: 'trial'}), ready = job.current && twin.current;
    return section(pair, ready ? el('label', {className: 'check'}, seen, 'He visto los dos, y en mi Instagram sale la opción «Prueba» al crear un Reel') : el('p', {className: 'soft'}, 'Uno de los dos tiene cambios sin montar. Crea su MP4 para poder publicarlos.'),
      ready && el('div', {className: 'row'}, button(went(own) || went(theirs) ? 'Publicar el que falta' : 'Publicar los dos como prueba', () => { if (!seen.checked) { seen.focus(); throw new Error('Marca antes la casilla.'); } return start('/api/trial', {id, confirmed: true}); }, '', {disabled: active()})),
      el('p', {className: 'faint'}, 'Hacen falta al menos 200 seguidores. Los tuyos no los verán hasta que compartas el que gane.'));
  }

  /* Cómo va cada red: lo que ya salió con sus cifras, lo programado y lo que falta por enviar. */
  function network(key, name) {
    const info = job.platforms?.[key], sent = ['success', 'scheduled'].includes(info?.status), offline = key === 'youtube' && !job.youtube;
    if (!sent) return el('div', {}, el('label', {className: 'check'}, el('input', {type: 'checkbox', name: 'network', value: key, checked: !offline}), name),
      info ? el('p', {className: 'bad'}, info.message) : offline && el('p', {}, 'Buffer ya no lo publica gratis.'), offline && el('p', {}, el('a', {href: '#/ajustes'}, 'Conectar YouTube')));
    const facts = info.metrics && [`${whole(info.metrics.views || 0)} vistas`, watched(info, job.seconds) !== null && `${percent(watched(info, job.seconds))} visto`, info.metrics.shares && `${whole(info.metrics.shares)} compartidos`].filter(Boolean).join(' · ');
    return el('div', {}, el('b', {className: 'check'}, el('i', {className: `dot ${info.status === 'scheduled' ? 'faint' : 'ok'}`, 'aria-hidden': 'true'}), name),
      info.trial && el('p', {}, 'Como prueba: lo ve primero quien no te sigue.'),
      el('p', {}, info.status === 'scheduled' ? `Programado: ${moment(info.due_at)}` : info.confirmed || info.link ? 'Publicado' : 'Enviado. Comprobando que llegue…'), facts && el('p', {className: 'num'}, facts),
      info.status === 'scheduled' && info.post_id && button('Quitar', async () => { await ask('/api/unschedule', {id, platform: key}); await refresh();
        notify(`Ya no se publicará en ${name}.`, {name: 'Volver a programar', run: guard(() => start('/api/publish', {id, platforms: [key], confirmed: true, at: local(new Date(info.due_at).getTime())}))}); }, 'plain', {'aria-label': `Quitar la publicación programada de ${name}`}),
      info.link && button(info.status === 'scheduled' ? 'Abrir en YouTube' : 'Ver publicación', () => ask('/api/browse', {url: info.link}), 'plain', {'aria-label': `Abrir la publicación de ${name}`}));
  }
  function publishBox() {
    const doubtful = job.reasons?.length || job.status === 'needs_review', mine = Object.keys(NETWORKS).filter(k => k !== 'facebook' || job.facebook || job.platforms?.facebook), left = mine.filter(k => !['success', 'scheduled'].includes(job.platforms?.[k]?.status));
    const boxes = el('div', {className: 'networks'}, mine.map(key => network(key, NETWORKS[key])));
    if (!left.length) return el('section', {className: 'publish'}, el('h2', {}, 'En todas tus redes'), boxes);
    const confirm = el('input', {type: 'checkbox', name: 'confirm'}), go = el('button', {type: 'submit', className: 'button main'}, 'Publicar');
    const at = el('input', {type: 'datetime-local', className: 'input', name: 'at', 'aria-label': 'Fecha y hora de publicación', min: local(Date.now() + 20 * 6e4), max: local(Date.now() + 89 * 864e5), value: evening()});
    const note = el('span', {className: 'faint'});
    const form = el('form', {className: 'publish', on: {change: () => label(), submit: guard(async e => {
      e.preventDefault();
      const platforms = chosen();
      if (!platforms.length) throw new Error('Elige al menos una red.');
      if (doubtful && !confirm.checked) { confirm.focus(); throw new Error('Marca que has visto el video completo.'); }
      if (later() && !at.value) { at.focus(); throw new Error('Elige el día y la hora.'); }
      go.disabled = true;
      await start('/api/publish', {id, platforms, confirmed: confirm.checked, at: later() ? at.value : ''}).finally(() => { go.disabled = false; });
    })}}, el('h2', {}, 'Publicar'), boxes,
      doubtful && el('label', {className: 'check'}, confirm, 'He visto el video completo y lo quiero publicar así'),
      job.current && el('fieldset', {className: 'when'}, el('legend', {className: 'sr'}, 'Cuándo'), radio('when', [['now', 'Ahora'], ['later', 'Programar']], 'now'), at),
      job.current ? el('div', {className: 'row'}, go, note) : el('p', {className: 'soft'}, job.video ? 'Hay cambios sin montar. Crea el MP4 para poder publicarlo.' : 'Crea el MP4 para poder publicarlo.'));
    const chosen = () => [...form.querySelectorAll('[name=network]:checked')].map(b => b.value);
    const later = () => form.querySelector('[name=when]:checked')?.value === 'later';
    const label = () => {
      const names = chosen().map(n => NETWORKS[n]);
      at.hidden = !later();
      go.textContent = names.length ? `${later() ? 'Programar' : 'Publicar'} en ${listed(names)}` : 'Elige una red';
      go.disabled = !names.length || active();
      note.textContent = later() ? 'Se envía ya y sale a esa hora, aunque apagues el equipo.' : 'Sale al momento y es público.';
    };
    label();
    return form;
  }
  function draw() {
    // Un guion por revisar se lee a página completa; lo demás, junto a la vista previa.
    const reading = job.status === 'script' && !building() && !queued();
    if (reading) node.replaceChildren(scriptView(job, {record, again, discard}));
    else if (!studio.isConnected || node.firstChild !== studio) node.replaceChildren(studio);
    if (reading) return;
    drawHead();
    drawPanel();
    drawScenes();
    more.hidden = !job.previewable || building() || !job.scenes.some(s => s.image);
    more.disabled = active();
    player.marks(job.scenes.filter(s => s.a !== null && s.a !== undefined));
  }

  async function preview() {
    const turn = ++version;
    if (!score) player.message('Preparando la vista previa…', 'La primera vez se mide la profundidad de cada foto.', job.scenes.find(s => s.image)?.image);
    try {
      const next = await ask(`/api/plan?id=${id}`);
      if (turn !== version || player.gone) return;
      await player.load(next, job.voice);
      if (turn !== version || player.gone) return;
      score = next;
      drawScenes();
      if (starts.node.isConnected) paintStarts();
      const {audio} = await ask(`/api/mix?id=${id}`);
      if (turn === version && !player.gone) player.sound(audio);
    } catch (e) {
      if (turn === version && !player.gone) player.message('No se pudo abrir la vista previa', e.message);
    }
  }
  async function refresh() {
    job = await ask(`/api/job?id=${id}`);
    work.images = job.scenes.length ? job.scenes.filter(s => s.source).length / job.scenes.length : 0;
    draw();
    if (job.previewable && !building()) await preview();
    else if (!building()) player.message(queued() ? 'En cola' : 'Este trabajo no llegó a terminarse', queued() ? 'Empezará cuando termine el video en marcha.' : failure || 'Puedes empezarlo de nuevo con el mismo tema.', job.scenes.findLast(s => s.image)?.image);
  }
  let seen = '', busy = active(), was = '', failure = '';
  const state = () => `${mine()?.id || 0}|${Boolean(queued())}`;
  const tick = guard(async endings => {
    const ended = endings.find(e => e.job === id);
    if (ended) failure = ended.error;
    if (ended?.kind === 'scene' && ended.code === 0) saying = null; // si falló, lo escrito se conserva para volver a intentarlo
    if (ended || was !== state()) { was = state(); busy = active(); return refresh(); }
    // Con el foco en un texto no se redibuja: se perdería lo que se está escribiendo.
    if (busy !== active() && !node.contains(document.activeElement?.closest('textarea, input'))) { busy = !busy; if (job.status !== 'script') draw(); }
    if (exporting() && $('#exporting')) $('#exporting').textContent = `Montando… ${Math.round(mine().part * 100)} %`;
    if (!building()) return;
    const task = mine(), last = job.scenes.findLast(s => s.image && s.source !== 'procedural');
    player.pause();
    player.message(task.note || 'Trabajando…', `${clock(task.seconds || 0)} en marcha`, last?.image, share(task));
    const now = `${task.step}|${Math.floor((task.seconds || 0) / 4)}`;
    if (now !== seen) {
      seen = now;
      job = await ask(`/api/job?id=${id}`);
      work.images = job.scenes.length ? job.scenes.filter(s => s.source).length / job.scenes.length : 0;
      draw();
    }
  });
  const more = button('Buscar más fotos y videos', () => start('/api/scene/more', {id}), 'quiet', {title: 'Añade fotos distintas y clips de video a las escenas donde quepan'});
  desk.append(head, panel, el('section', {}, el('header', {className: 'scenes-head'}, el('h2', {}, 'Escenas'), more), list));
  was = state();
  draw();
  if (building()) tick([]);
  else refresh().catch(e => notify(e.message));
  const keys = event => {
    if (event.target.closest('input, textarea, select, button, a, summary, dialog')) return;
    if (event.key === ' ') { event.preventDefault(); player.toggle(); }
    if (score && ['ArrowLeft', 'ArrowRight'].includes(event.key)) player.seek(Math.min(score.dur - .1, Math.max(0, player.at + (event.key === 'ArrowLeft' ? -5 : 5))));
  };
  addEventListener('keydown', keys);
  const synced = guard(async () => { if (building() || job.status === 'script') return; job.platforms = (await ask(`/api/job?id=${id}`)).platforms; drawPanel(); });
  return {title: job.title, node, tick, synced, leave: () => { version++; removeEventListener('keydown', keys); player.close(); dropStarts(); }};
}

/* ---------- Ajustes ---------- */
/* Conectar YouTube una sola vez. Cada paso se marca cuando está hecho. */
function youtubeBox({key, connected, channel}, reload) {
  const file = el('input', {type: 'file', accept: '.json,application/json', className: 'sr', on: {change: guard(async () => {
    const chosen = file.files[0];
    if (!chosen) return;
    await ask('/api/youtube/key', chosen, true);
    notify('Clave guardada. Ya puedes conectar tu canal.');
    await reload();
  })}});
  const connect = label => button(label, async () => { await start('/api/youtube/connect', {}); notify('Se ha abierto el navegador. Elige la cuenta de tu canal y acepta los tres permisos.'); }, connected ? 'quiet' : 'main', {disabled: active() || !key});
  const visit = (label, url) => button(label, () => ask('/api/browse', {url}), 'quiet');
  if (connected) return el('section', {id: 'youtube'}, el('h2', {}, 'YouTube'), el('p', {}, el('i', {className: 'dot ok', 'aria-hidden': 'true'}), ' Conectado', channel && [' a ', el('b', {translate: 'no'}, channel)], '. Los videos salen directamente, sin pasar por Buffer.'), el('div', {className: 'row'}, connect('Conectar otra cuenta')));
  return el('section', {id: 'youtube'}, el('h2', {}, 'Conecta YouTube'), el('p', {className: 'soft'}, 'Buffer ha dejado de publicar en YouTube con su plan gratuito. Con tu propia clave, los videos salen desde aquí. Es gratis y se hace una vez.'),
    el('ol', {className: 'guide'},
      el('li', {}, el('p', {}, 'Entra en Google con la cuenta de tu canal. Elige ', el('b', {translate: 'no'}, 'Desktop app'), ' (Aplicación de escritorio), acepta las condiciones, pulsa ', el('b', {translate: 'no'}, 'Continue'), ' y después ', el('b', {translate: 'no'}, 'Download JSON'), '.'), visit('Crear mi clave', 'https://console.cloud.google.com/auth/overview/personal')),
      el('li', {}, el('p', {}, 'En ese mismo proyecto, pulsa ', el('b', {translate: 'no'}, 'Enable'), ' (Habilitar) en las dos páginas: una sube los videos y la otra dice en qué segundo se va la gente.'),
        el('span', {className: 'row'}, visit('Activar YouTube', 'https://console.cloud.google.com/apis/library/youtube.googleapis.com'), visit('Activar estadísticas', 'https://console.cloud.google.com/apis/library/youtubeanalytics.googleapis.com'))),
      el('li', {className: key ? 'done' : ''}, el('p', {}, key ? 'Clave guardada.' : 'Elige aquí el archivo que has descargado.'), el('label', {className: 'button quiet'}, file, key ? 'Cambiar la clave…' : 'Elegir el archivo…')),
      el('li', {}, el('p', {}, 'Da permiso a la aplicación en el navegador.'), connect('Conectar mi canal'))));
}
/* La página de Facebook se conecta en Buffer. El plan gratuito admite tres cuentas: con YouTube conectado aquí, allí sobra. */
function facebookBox(connected, youtube, inBuffer, reload) {
  const visit = (label, url) => button(label, () => ask('/api/browse', {url}), 'quiet'), look = button('Comprobar', async () => { look.disabled = true; try { await ask('/api/channels', {}); await reload(); } finally { look.disabled = false; } }, 'quiet');
  if (connected) return el('section', {}, el('h2', {}, 'Facebook'), el('p', {}, el('i', {className: 'dot ok', 'aria-hidden': 'true'}), ' Conectado. Los videos de hasta 90 segundos salen como Reel; los demás, como video normal.'));
  return el('section', {}, el('h2', {}, 'Añade Facebook'), el('p', {className: 'soft'}, 'Es opcional. Los mismos videos pueden salir también en tu página de Facebook.'),
    el('ol', {className: 'guide'},
      el('li', {}, el('p', {}, 'Crea una página, si no la tienes. Un perfil personal no sirve.'), visit('Crear una página', 'https://www.facebook.com/pages/create')),
      inBuffer && el('li', {}, el('p', {}, youtube ? 'Quita YouTube de Buffer: ya sale desde aquí, y el plan gratuito solo admite tres cuentas.' : 'Conecta antes YouTube aquí arriba y luego quítalo de Buffer: su plan gratuito solo admite tres cuentas.'), youtube ? visit('Abrir Buffer', 'https://publish.buffer.com/settings/channels') : el('span')),
      el('li', {}, el('p', {}, 'Conecta la página en Buffer.'), visit('Abrir Buffer', 'https://publish.buffer.com/settings/channels')),
      el('li', {}, el('p', {}, 'Comprueba que ya aparece.'), look)));
}
async function settingsPage() {
  const body = el('div', {className: 'sheet'}, el('p', {className: 'soft'}, 'Comprobando claves y programas…'));
  const theme = el('select', {className: 'input', name: 'theme', on: {change: () => { localStorage.setItem('tema-visual', theme.value); dress(); }}},
    [['', 'El de Windows'], ['light', 'Claro'], ['dark', 'Oscuro']].map(([value, name]) => el('option', {value, selected: value === (localStorage.getItem('tema-visual') || '')}, name)));
  const load = guard(async () => {
    const {items, youtube, facebook, youtube_in_buffer, free_gb, work: folder, queue} = await ask('/api/checks'), low = free_gb !== null && free_gb < 3;
    body.replaceChildren(
      el('div', {className: 'stack'}, youtubeBox(youtube, load), facebookBox(facebook, youtube.connected, youtube_in_buffer, load),
        el('section', {}, el('h2', {}, items.every(i => i.ok || !i.needed) ? 'Todo listo para crear' : 'Falta algo para funcionar'), el('ul', {className: 'checks'}, items.map(i =>
          el('li', {}, el('i', {className: `dot ${i.ok ? 'ok' : i.needed ? 'bad' : 'faint'}`, 'aria-hidden': 'true'}), el('span', {}, i.name, el('span', {className: 'sr'}, i.ok ? ', correcto' : i.needed ? ', falta' : ', opcional')), i.fix && el('p', {}, i.fix)))))),
      el('div', {className: 'stack'},
        el('section', {}, el('h2', {}, 'Espacio en disco'), el('p', {className: `big num ${low ? 'bad' : ''}`}, free_gb === null ? 'Sin datos' : `${decimal(free_gb)}\u00a0GB`),
          el('p', {className: 'soft'}, low ? 'Queda poco. Libera espacio antes de crear más videos: cada uno ocupa unos 150\u00a0MB.' : 'Suficiente para seguir creando.'), el('p', {className: 'faint', style: {'overflow-wrap': 'anywhere'}}, folder)),
        queue.length > 0 && el('section', {}, el('h2', {}, 'Pendientes de revisión'), el('p', {className: 'soft'}, 'No se publicaron porque faltaba cuota para revisar sus imágenes.'),
          el('ul', {className: 'checks'}, queue.map(q => el('li', {}, el('i', {className: 'dot faint', 'aria-hidden': 'true'}), el('span', {}, q.topic || 'Video'), el('p', {}, q.error || `En espera desde ${day(q.since)}`)))), el('div', {className: 'row'}, button('Revisar y publicar', () => start('/api/queue', {}), 'main', {disabled: active()}))),
        el('section', {}, el('label', {className: 'field'}, el('span', {}, 'Aspecto'), theme))));
  });
  load();
  return {title: 'Ajustes', tick: endings => { if (endings.length) load(); }, node: el('div', {className: 'page'}, el('header', {}, el('h1', {}, 'Ajustes'), button('Comprobar de nuevo', load, 'quiet')), body)};
}

/* ---------- Navegación ---------- */
const PAGES = {'': createPage, hoy: todayPage, comentarios: commentsPage, creando: startingPage, biblioteca: libraryPage, resultados: resultsPage, video: videoPage, ajustes: settingsPage};
let page, visit = 0;
async function route() {
  const turn = ++visit, [, name = '', param] = location.hash.split('/');
  let next;
  try { next = await (PAGES[name] || createPage)(param); } catch (e) {
    next = {title: 'Aviso', node: el('div', {className: 'empty'}, el('h2', {}, 'No se pudo abrir'), el('p', {}, e.message), el('div', {className: 'row', style: {'justify-content': 'center'}}, el('a', {className: 'button', href: '#/biblioteca'}, 'Ir a la biblioteca')))};
  }
  if (turn !== visit) return next.leave?.();
  page?.leave?.();
  page = next;
  document.title = `${page.title} · Videos Educativos`;
  const moved = $('#main').hasChildNodes();
  $('#main').replaceChildren(page.node);
  // Una página nueva empieza por arriba; si solo se ha actualizado, se queda donde estaba.
  if (route.last !== location.hash) scrollTo(0, 0);
  route.last = location.hash;
  // Quien navega con teclado o lector de pantalla sigue desde el principio de la página nueva.
  if (moved) $('#main').focus({preventScroll: true});
  page.shown?.();
  const section = `#/${name === 'creando' ? '' : name === 'video' ? 'biblioteca' : name}`;
  for (const link of document.querySelectorAll('.bar nav a')) {
    if (link.getAttribute('href') === section) link.setAttribute('aria-current', 'page');
    else link.removeAttribute('aria-current');
  }
}
function dress() {
  const chosen = localStorage.getItem('tema-visual');
  if (chosen) document.documentElement.dataset.theme = chosen;
  else delete document.documentElement.dataset.theme;
}
window.askToClose = () => $('#closing').open || $('#closing').showModal();
$('#closing').addEventListener('close', event => { if (event.target.returnValue === 'stop') ask('/api/quit', {}); });
$('.skip').addEventListener('click', event => { event.preventDefault(); $('#main').focus(); });
addEventListener('hashchange', route);
dress();
await watch();
route();
