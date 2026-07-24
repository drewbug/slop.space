const views = { tdcs: q("#tdcs"), load: q("#load"), player: q("#player") };
const vid = q('#vid');
const cap = q('#cap');
const rate = q('#rate');
const stars = [...document.querySelectorAll('#stars span')];

const PARTY_LEAN = { REP: "R", DEM: "L" };

let items = [];
let queue = [];
let at = 0;
let current = null;
const state = { party: null, ratings: [] };

function q(s) { return document.querySelector(s); }
function show(name) {
  Object.values(views).forEach(v => v.classList.remove('on'));
  views[name].classList.add('on');
}

function shuffle(a) {
  for (let i = a.length - 1; i > 0; i--) {
    const j = Math.floor(Math.random() * (i + 1));
    [a[i], a[j]] = [a[j], a[i]];
  }
  return a;
}

function record(done) {
  if (window.jatos) jatos.submitResultData(JSON.stringify(state), done);
  else { console.log('result', JSON.parse(JSON.stringify(state))); if (done) done(); }
}
function finish() {
  if (window.jatos) jatos.endStudy(true);
  else console.log('study finished');
}

function begin(party) {
  state.party = party || null;
  const want = PARTY_LEAN[party] || null;
  fetch('feed.json')
    .then(r => r.json())
    .then(d => {
      items = d.items;
      const rank = it => (want && it.lean === want ? 0 : 1);
      queue = shuffle([...items]).sort((a, b) => rank(a) - rank(b));
      at = 0;
      bringOnline();
    })
    .catch(() => { q('#l1').textContent = 'Could not load clips.'; show('tdcs'); });
}

if (window.jatos) jatos.onLoad(() => begin(jatos.urlQueryParameters.data));
else begin(new URLSearchParams(location.search).get('data') || 'REP');

const CONNECT_MS = 1750;

function bringOnline() {
  const l1 = q('#l1'), l2 = q('#l2'), l3 = q('#l3'), begin = q('#begin');

  [l1, l2, l3, begin].forEach(el => el.classList.remove('on'));
  views.tdcs.classList.remove('live');
  show('tdcs');
  l1.classList.add('on');

  setTimeout(() => l2.classList.add('on'), CONNECT_MS);
  setTimeout(() => {
    l3.classList.add('on');
    views.tdcs.classList.add('live');
  }, CONNECT_MS + 225);
  setTimeout(() => begin.classList.add('on'), CONNECT_MS + 1900);
}

q('#begin').addEventListener('click', next);

const LOAD_MS = 2200;

function next() {
  if (at >= queue.length) { finish(); return; }
  current = queue[at++];
  const item = current;

  show('load');

  let fired = false;
  const started = Date.now();
  const probe = document.createElement('video');

  const go = () => {
    if (fired) return;
    fired = true;
    clearTimeout(bail);
    probe.removeAttribute('src');
    probe.load();
    setTimeout(() => play(item), Math.max(0, LOAD_MS - (Date.now() - started)));
  };

  const bail = setTimeout(go, LOAD_MS + 3000);
  probe.preload = 'auto';
  probe.addEventListener('canplaythrough', go, { once: true });
  probe.addEventListener('error', go, { once: true });
  probe.src = `videos/${item.id}.mp4`;
}

function play(item) {
  cap.textContent = item.claim;
  cap.style.display = '';
  q('#ctrl').style.display = '';
  rate.classList.remove('on');
  score.value = 0;
  paintStars();
  vid.src = `videos/${item.id}.mp4`;
  show('player');
  vid.play().catch(() => {});
}

const OUTRO_LEN = 5;
const STARS_AFTER = 2;

vid.addEventListener('timeupdate', () => {
  if (!vid.duration) return;
  const outroStart = vid.duration - OUTRO_LEN;
  cap.style.display = vid.currentTime >= outroStart ? 'none' : '';
  rate.classList.toggle('on', vid.currentTime >= outroStart + STARS_AFTER);
});

vid.addEventListener('click', () => {
  if (rate.classList.contains('on')) return;
  vid.paused ? vid.play().catch(() => {}) : vid.pause();
});

const pp = q('#pp'), seek = q('#seek'), now = q('#now'), dur = q('#dur');
let scrubbing = false;

const body = () => Math.max(0, (vid.duration || 0) - OUTRO_LEN);
const clock = s => (isFinite(s) ? `${Math.floor(s / 60)}:${String(Math.floor(s % 60)).padStart(2, '0')}` : '0:00');

pp.addEventListener('click', () => {
  vid.paused ? vid.play().catch(() => {}) : vid.pause();
});
vid.addEventListener('play', () => { pp.textContent = '❚❚'; });
vid.addEventListener('pause', () => { pp.textContent = '▶'; });
vid.addEventListener('loadedmetadata', () => { dur.textContent = clock(body()); });

vid.addEventListener('timeupdate', () => {
  if (scrubbing || !body()) return;
  const pct = Math.min(1, vid.currentTime / body());
  seek.value = Math.round(pct * 1000);
  seek.style.setProperty('--p', `${pct * 100}%`);
  now.textContent = clock(Math.min(vid.currentTime, body()));
});

seek.addEventListener('input', () => {
  scrubbing = true;
  const pct = seek.value / 1000;
  seek.style.setProperty('--p', `${pct * 100}%`);
  now.textContent = clock(pct * body());
});
seek.addEventListener('change', () => {
  if (!scrubbing) return;
  if (body()) vid.currentTime = (seek.value / 1000) * body();
  scrubbing = false;
});

const score = q('#score');

function paintStars() {
  const n = +score.value;
  stars.forEach((s, i) => s.classList.toggle('lit', i < n));
  score.style.setProperty('--p', `${(n / 5) * 100}%`);
  q('#done').classList.toggle('on', n > 0);
}
score.addEventListener('input', paintStars);

q('#stars').addEventListener('click', e => {
  const i = stars.indexOf(e.target);
  if (i === -1) return;
  score.value = i + 1;
  paintStars();
});

q('#stars').addEventListener('mouseover', e => {
  const i = stars.indexOf(e.target);
  stars.forEach((s, n) => s.classList.toggle('hov', i !== -1 && n <= i));
});
q('#stars').addEventListener('mouseleave', () => {
  stars.forEach(s => s.classList.remove('hov'));
});

q('#done').addEventListener('click', () => {
  if (current) {
    state.ratings.push({
      id: current.id,
      lean: current.lean,
      veracity: current.veracity,
      rating: +score.value,
      position: state.ratings.length + 1,
    });
    current = null;
  }
  stop();
  if (at >= queue.length) record(finish);
  else { record(); next(); }
});

function stop() {
  vid.pause();
  vid.removeAttribute('src');
  vid.load();
  rate.classList.remove('on');
}
