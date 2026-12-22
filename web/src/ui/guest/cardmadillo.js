/* oxlint-disable -- a drawing by hand; its movement was approved as it is */
/* Cardmadillo, the guest on Home. Own drawing, no dependencies. The drawing and its movement.
   mount(bar, heading) -> { visit(), tap(), stop(), destroy(), seek(ms, tapMs) }
   run({ bottom, over, done }) -> { stop() } or false
   hide(el, start, free) -> remove()   five quick taps */
const PI = Math.PI, sin = Math.sin, cos = Math.cos, rad = PI / 180;
const clamp = (x, a = 0, b = 1) => Math.min(b, Math.max(a, x)), mix = (a, b, t) => a + (b - a) * t;
const ease = t => (t = clamp(t), t * t * (3 - 2 * t));                       // soft start and stop
const span = (t, a, b) => ease((t - a) / (b - a));                          // 0..1 between two times
const bump = (t, a, up, hold, down) => span(t, a, a + up) - span(t, a + up + hold, a + up + hold + down);

/* ---------- drawing, in the units of walk-full.svg: ground at 824, faces right ---------- */
const GROUND = 824, CX = 440, HEIGHT = 500, GAP = '#100e15';
// tail to neck: x, y, angle, width
const CARDS = [[-52,799,-84,34],[-14,795,-83,46],[34,789,-81,60],[92,781,-79,78],[160,771,-76,98],[240,759,-73,124],[328,748,-66,146],
  [418,738,-54,176],[500,726,-37,224],[577,713,-14,242],[627,694,3,211]];
const N = CARDS.length, FOIL = 8, LAST = N - 1;
const n1 = x => +x.toFixed(1);
function card(i) {
  const w = CARDS[i][3], h = w * 1.43, r = w * .075, g = 5 + w * .035, m = w * .11, x = -w / 2, y = -h;
  const box = (X, Y, W, H, R, f, o) => `<rect x="${n1(X)}" y="${n1(Y)}" width="${n1(W)}" height="${n1(H)}" rx="${n1(R)}" fill="${f}"${o ? ` opacity="${o}"` : ''}/>`;
  let s = box(x - g, y - g, w + 2 * g, h + 2 * g, r + g, GAP);
  if (i === FOIL) return s + box(x, y, w, h, r, '#fff6e6') + box(x + w * .085, y + w * .085, w * .83, h - w * .17, r * .4, 'url(#ID-f)')
    + `<path d="M${n1(x + w * .085)} ${n1(y + h * .52)}L${n1(x + w * .915)} ${n1(y + h * .16)}v${n1(h * .11)}L${n1(x + w * .085)} ${n1(y + h * .63)}Z" fill="#fff" opacity=".5"/>`;
  const d = i > 7 ? '#c9b1aa' : '#bca4a6';
  s += box(x, y, w, h, r, 'url(#ID-c)');
  if (w > 90) s += box(x + m, y + m, w * .52, r, r * .4, d, .75);
  return s + box(x + m, y + w * .26, w - 2 * m, w * .67, r * .35, d) + (w > 90 ? box(x + m, y + h * .76, w - 2 * m, h * .15, r * .3, d, .35) : '');
}
const limb = (l, a, b) => `M${-a} 0A${a} ${a} 0 0 1 ${a} 0L${b} ${l}A${b} ${b} 0 0 1 ${-b} ${l}Z`;
const UP = 60, LOW = 58;
function leg(c, claw) {                                                     // hip at 0,0; shin and foot nested
  return `<path d="${limb(UP, 42, 33)}" fill="${c}"/><g><path d="${limb(LOW, 33, 25)}" fill="${c}"/><g>`
    + `<path d="M-25 -12C-29 6 -32 20 -25 27C-22 30 -16 30 -10 30H34C48 30 55 21 49 10C43 0 31 -4 25 -14Z" fill="${c}"/>`
    + `<path d="M10 23C14 12 27 12 35 32C27 28 18 28 11 31ZM27 20C32 9 46 11 54 32C45 27 36 27 29 30ZM43 15C49 6 63 11 70 32C61 26 53 25 46 27Z" fill="${claw}"/></g></g>`;
}
// the head starts further forward than in walk-full, so no jaw shows behind the front card
const HEAD = 'M-62 -74C-14 -101 50 -96 104 -62C152 -33 206 -8 276 14C297 21 298 44 278 48C226 58 176 64 130 82C84 100 20 108 -40 84C-66 72 -80 -30 -62 -74Z';
const ART = `<defs><linearGradient id="ID-c" x1="0" y1="0" x2="0" y2="1"><stop stop-color="#fbf0e1"/><stop offset=".8" stop-color="#d6c3bd"/></linearGradient>
<linearGradient id="ID-f" x1="0" y1="0" x2="1" y2="1"><stop stop-color="#ffd9a8"/><stop offset=".25" stop-color="#f7a8c4"/><stop offset=".5" stop-color="#b9a2f6"/><stop offset=".75" stop-color="#8fd6ea"/><stop offset="1" stop-color="#d9f4e2"/></linearGradient>
<linearGradient id="ID-h" x1="0" y1="0" x2="0" y2="1"><stop offset=".08" stop-color="#f1d9c0"/><stop offset=".95" stop-color="#b59998"/></linearGradient><clipPath id="ID-k"><path d="${HEAD}"/></clipPath></defs>`;
const FAR = '#4d3f63', NEAR = '#8d7280', FARC = '#9a8794', NEARC = '#ead9c5';
// legs: hip x, hip y, phase in the walk, bend of the joint (knee forward, elbow back)
const LEGS = [[478, 704, .75, 1, FAR, FARC], [690, 704, .25, -1, FAR, FARC], [432, 700, 0, 1, NEAR, NEARC], [640, 700, .5, -1, NEAR, NEARC]];
const PARTS = `<ellipse data-p="shade" rx="330" ry="15" fill="#08060c"/>`
  + LEGS.slice(0, 2).map((l, i) => `<g data-p="leg${i}">${leg(l[4], l[5])}</g>`).join('')
  + `<path data-p="belly" d="M-160 -18C-40 42 200 42 270 -20L240 -138L-70 -118Z" fill="#6d5872"/>`
  + LEGS.slice(2).map((l, i) => `<g data-p="leg${i + 2}">${leg(l[4], l[5])}</g>`).join('')
  + `<circle data-p="core" r="190" fill="#54455f"/>`
  + CARDS.map((c, i) => (i === LAST ? `<g data-p="head"><path d="${HEAD}" fill="${GAP}" stroke="${GAP}" stroke-width="24" stroke-linejoin="round"/><path d="${HEAD}" fill="url(#ID-h)"/>
<g clip-path="url(#ID-k)"><path d="M300 38C236 40 176 44 122 58C66 73 10 74 -120 52V140H300Z" fill="#87697a" opacity=".6"/><path d="M300 0L262 -4C252 14 254 38 262 60L300 60Z" fill="#4a3446" opacity=".8"/></g>
<g data-p="eye"><path d="M-22 1C-12 -17 14 -17 24 5C13 19 -11 17 -22 1Z" fill="#1d1428"/><circle cx="-3" cy="-5" r="5" fill="#fff6e8"/></g><path data-p="lid" d="M-23 3C-10 9 11 10 24 5" fill="none" stroke="#4a3446" stroke-width="7" stroke-linecap="round"/></g>` : '')
    + `<g data-p="c${i}">${card(i)}</g>`).join('');

/* ---------- walk: everything follows the distance walked, so feet cannot slide ---------- */
const STRIDE = 212, STANCE = .75, PACE = 262, RAMP = 800;                   // units, share, units per s, ms
function gait(D, SPEED = PACE) {                                                          // distance, speed (0..1) and push at time t
  const T = D / SPEED * 1000 + RAMP, I = u => u * u * u - u * u * u * u / 2;
  return { T, D, at(t) {
    t = clamp(t, 0, T); const a = t / RAMP, b = (T - t) / RAMP, V = SPEED / 1000;
    const s = a < 1 ? V * RAMP * I(a) : b < 1 ? D - V * RAMP * I(b) : V * (t - RAMP / 2);
    return { s, v: Math.min(ease(a), ease(b)), push: a < 1 ? sin(PI * a) : b < 1 ? -sin(PI * b) : 0 };
  } };
}
function foot(s, phase) {                                                   // x against the body, height, tilt
  const u = s / STRIDE + phase, f = u - Math.floor(u), reach = STANCE * STRIDE / 2;
  if (f < STANCE) return [reach - f * STRIDE, 0, 0];
  const q = (f - STANCE) / (1 - STANCE), e = ease(q);
  return [mix(-reach, reach, e), 34 * sin(PI * Math.pow(q, .8)), 26 * sin(PI * Math.min(1, q * 1.25)) * (1 - q)];
}

/* ---------- run: a bound. Hind feet push, long flight, front feet catch, gathered flight ---------- */
const LEAP = 640, DOWN = .2, HIT = [.05, .37, 0, .43], TAU = 2 * PI;          // units per bound, share a foot is down, when each lands
function paw(ph, start) {                                                   // as foot(), for the run
  const f = ph - start - Math.floor(ph - start), reach = DOWN * LEAP / 2;
  if (f < DOWN) return [reach - f * LEAP, 0, f > DOWN * .6 ? (f / DOWN - .6) * 60 : 0];
  const q = (f - DOWN) / (1 - DOWN), e = ease(q);
  return [mix(-reach, reach, e) - 46 * sin(TAU * q) * (1 - q * .3), 74 * Math.pow(sin(PI * q), .8), 24 * (1 - q) + 40 * sin(PI * q) * (1 - q) - 14 * sin(PI * q) * q];
}
const spring = ph => ({ e: cos(TAU * (ph - .34)), p: 7.5 * sin(TAU * (ph - .01)) * rad, up: 6 + 21 * (1 + cos(2 * TAU * (ph - .34))) });
function flex(b, x, y) {                                                    // stretch, tilt and lift a point of the body
  x = (x - 520) * (1 + .095 * b.e); y = (y - 700) * (1 - .05 * b.e); const c = cos(b.p), n = sin(b.p);
  return [520 + x * c + y * n, 700 - x * n + y * c - b.up];
}

/* ---------- ball: seven large cards make a wheel, the tail is tucked under them ---------- */
const R = 212, BW = 172, STEP = 360 / 7, FIRST = 62;
const CORNER = Math.hypot(R, BW / 2), HALF = Math.atan2(BW / 2, R) / rad;
const BALL = CARDS.map((c, i) => {
  const k = LAST - i;
  if (k > 6) return [CX, 0, FIRST - 6 * STEP - (k - 6) * 9, 1, 40];          // hidden tail
  const sc = BW / c[3]; return [CX, 0, FIRST - k * STEP, sc, R - BW * 1.43];
});
function hub(rot) {                                                         // height of the centre: it rolls over its corners
  let m = 0; for (let k = 0; k < 7; k++) for (const s of [-1, 1]) m = Math.max(m, -CORNER * cos((FIRST - k * STEP + s * HALF + rot) * rad));
  return mix(R + 4, m, .8);
}

const QUIET = '(prefers-reduced-motion: reduce)';
let uid = 0;
function build(svg) {
  const id = 'cm' + ++uid; svg.innerHTML = (ART + `<g data-p="root">${PARTS}</g>`).replace(/ID-/g, id);
  const p = {}; svg.querySelectorAll('[data-p]').forEach(e => p[e.dataset.p] = e);
  return p;
}
let flip = 1;                                                               // 1 as drawn, -1 mirrored about the body's centre
const put = (e, x, y, r = 0, sx = 1, sy = sx) => { e.style.transform = `${flip === 1 ? '' : `translate(${CX}px,0) scale(${flip.toFixed(4)},1) translate(${-CX}px,0) `}translate(${x.toFixed(2)}px,${y.toFixed(2)}px) rotate(${r.toFixed(2)}deg) scale(${sx.toFixed(4)},${sy.toFixed(4)})`; };
const show = (e, o) => { e.style.opacity = o.toFixed(2); };

/* q: x (px), face(lag) -> -1..1, k (px per unit), ground (px), walk(lag) -> {s,v,push}, curl(lag) -> 0..1, rot, peek, look, nod, blink, breath */
function pose(p, q) {
  const G = q.run, b0 = G && spring(G(0)), hop = q.hop || 0;
  const w = q.walk(0), c0 = q.curl(0), cB = q.curl(260);
  const bob = l => { const m = q.walk(l); return -5 * m.v * cos(4 * PI * m.s / STRIDE); };
  const by = bob(0) + q.breath * 2 * (1 - c0), cy = GROUND - hub(q.rot) - hop, high = clamp((hop + (G ? b0.up * (1 - c0) : 0)) / 170);
  p.root.style.transform = `translate(${q.x.toFixed(2)}px,${q.ground}px) scale(${q.k}) translate(${-CX}px,${-GROUND}px)`;
  const side = l => { const f = q.face(l); flip = Math.abs(f) < .04 ? .04 : f; };
  side(160); put(p.shade, mix(CX + 10, CX, c0), GROUND + 5, 0, mix(1, .42, cB) * (1 - high * .45), 1); show(p.shade, .5 * (1 - high * .7));
  LEGS.forEach((l, i) => {
    const g = p['leg' + i], ft = G ? paw(G(0), HIT[i]) : foot(w.s, l[2]), hp = G ? flex(b0, l[0], l[1]) : [l[0], l[1] + by], t = ease(clamp(q.curl(i % 2 ? 60 : 130) * 1.5));
    const hx = mix(hp[0], CX, t * .8), hy = mix(hp[1] - hop, cy + 20, t);
    const ax = mix(l[0] + ft[0] - 4, hx + 24, t), ay = mix(GROUND - 28 - ft[1] - hop, hy + 34, t);
    const dx = ax - hx, dy = ay - hy, d = clamp(Math.hypot(dx, dy), 24, UP + LOW - .5);
    const A = Math.acos(clamp((UP * UP + d * d - LOW * LOW) / (2 * UP * d), -1, 1)), B = Math.acos(clamp((UP * UP + LOW * LOW - d * d) / (2 * UP * LOW), -1, 1));
    const th = (Math.atan2(-dx, dy) - l[3] * A) / rad, kn = l[3] * (180 - B / rad);
    side(i % 2 ? 15 : 95); put(g, hx, hy, th); flip = 1; const shin = g.children[1]; put(shin, 0, UP, kn); put(shin.children[1], 0, LOW, -th - kn + ft[2]);
    show(g, 1 - span(t, .6, 1));
  });
  side(45); put(p.belly, mix(480, CX, c0), mix(740 + by - hop - (G ? b0.up : 0), cy + 40, c0), G ? -b0.p / rad * (1 - c0) : 0, mix(1, .5, c0) * mix(.45, 1, Math.abs(q.face(0))), mix(1, .5, c0)); show(p.belly, 1 - span(c0, .7, 1));
  put(p.core, CX, cy, 0, mix(.4, 1, cB)); show(p.core, span(cB, .25, .8));
  CARDS.forEach((c, i) => {
    const k = LAST - i, lag = k * 48, m = q.walk(lag), t = q.curl(k * 24), far = k / LAST;
    // each step passes down the back as a small wave; when it stops the cards swing on and settle
    const wave = 4 * PI * m.s / STRIDE, sway = m.v * sin(wave) * mix(1.5, 2.8, far) - m.push * mix(2.2, 3.4, far) + q.breath * .7 * sin(1 + k * .5);
    const y = c[1] + bob(lag) * mix(1, .7, far) - far * far * 9 * m.v * (1 + sin(2 * PI * m.s / STRIDE - k * .3));
    let X = c[0], Y = y, A = c[2] + sway;
    if (G) {                                                                // cards stream back, flap in a wave and rattle; the tail swings
      const g = G(k * 26), v = spring(g), tail = clamp((far - .3) / .7);
      [X, Y] = flex(v, c[0] - 26 * tail, c[1] - 58 * tail - 44 * tail * sin(TAU * g - .6));
      Y += 11 * v.e * sin(PI * clamp((k + .5) / 7)) - hop;
      A = c[2] - v.p / rad - 9 - 5 * sin(TAU * g + .4) - (k < 7 ? 5 * v.e : 0) + 1.7 * sin(TAU * 4 * g + k * 2.1) + 20 * tail * cos(TAU * g - .6);
    }
    const b = BALL[i], ang = b[2] + q.rot - (k === 0 ? q.peek * 13 : 0), r = b[4];
    side(k * 27); put(p['c' + i], mix(X, CX + sin(ang * rad) * r, t), mix(Y, cy - cos(ang * rad) * r, t), mix(A, ang, t), mix(1, b[3], t));
  });
  const hm = q.walk(90), nod = 1.6 * hm.v * sin(4 * PI * hm.s / STRIDE + .6) + 2 * hm.push, t = ease(clamp(q.curl(0) * 1.35)), o = q.peek;
  // tucked in: small and under the front card. Peeking: slides out past the rim
  const pa = (FIRST + q.rot) * rad, tx = CX + sin(pa) * 50, ty = cy - cos(pa) * 50;
  const hd = G ? flex(spring(G(20)), 748, 628) : [735, 638 + by + q.nod * 11], ha = G ? 9 - .55 * b0.p / rad + 3 * sin(TAU * G(60)) : 20 + nod + q.nod * 8;
  const hx = mix(hd[0], mix(tx, CX + 92, o), t), hy = mix(hd[1] - hop, mix(ty, cy + 34, o), t);
  side(0); put(p.head, hx, hy, mix(ha + q.look, mix(FIRST - 90 + q.rot, 10 + q.look, o), t), mix(1, mix(.42, .80, o), t)); show(p.head, 1 - span(t, .85, 1) * (1 - span(o, 0, .12)));
  flip = 1; put(p.eye, 124, -4, 0, 1.12, 1.12 * (1 - q.blink)); put(p.lid, 124, -4, 0, 1.12); show(p.lid, span(q.blink, .55, .95));
}

/* ---------- the visit as a pure function of time, so any moment can be drawn ---------- */
const TURN = 1180, TIMES = { pause: 4300, shut: 900, roll: 1900, rest: 1100, peek: 620, look: 2000, open: 900, stand: 900 };
const blinkAt = (t, ...at) => Math.max(0, ...at.map(a => bump(t, a, 70, 40, 110)));
function plan(o) {                                                          // o: k, ground, from, stop, max (px; furthest right the ball may stand)
  const C = { ...TIMES, ...o.times }, PAUSE = C.pause;
  const inn = gait(Math.round((o.from - o.stop) / o.k / (STRIDE / 4)) * STRIDE / 4, o.speed), start = o.stop + inn.D * o.k;
  const still = { s: 0, v: 0, push: 0 }, t1 = inn.T, t2 = t1 + PAUSE;
  const base = { k: o.k, ground: o.ground, face: () => -1, rot: 0, peek: 0, look: 0, nod: 0, blink: 0, breath: 0, curl: () => 0, walk: () => still };
  // from a stand at x, facing f: turn if needed, walk out to the right
  const leave = (x, f) => {
    const D = Math.ceil((o.from - x) / o.k / (STRIDE / 4)) * STRIDE / 4, g = gait(D, o.speed), T0 = f < 0 ? TURN : 0;
    return { T: T0 + g.T, at(t) {
      const m = l => g.at(t - T0 - l), turn = l => f < 0 ? -cos(PI * ease((t - l) / (TURN - 320))) : 1;
      return { ...base, x: x + m(0).s * o.k, face: turn, walk: m, nod: f < 0 ? .5 * bump(t, 0, 300, 60, 400) : 0, blink: blinkAt(t, 300, T0 + 3600) };
    } };
  };
  const out = leave(o.stop, -1);
  const calm = t => {
    if (t < t1) return { ...base, x: start - inn.at(t).s * o.k, walk: l => inn.at(t - l), blink: blinkAt(t, t1 * .55) };
    if (t < t2) { const u = t - t1;
      return { ...base, x: o.stop, walk: l => inn.at(t - l), breath: sin(u / 900 * PI / 1.6) * span(u, 0, 600) * (1 - span(u, PAUSE - 500, PAUSE)),
        nod: bump(u, 500, 520, 900, 560) + .16 * bump(u, 900, 380, 0, 380) * sin(u / 62), look: -17 * bump(u, 2450, 520, 700, 520), blink: blinkAt(u, 1050, 2900, 3160) }; }
    return out.at(t - t2);
  };
  const total = t2 + out.T;
  function tapped(at) {
    const z = calm(at), f = z.face(0) < 0 ? -1 : 1, F = () => f;
    const full = 2 * PI * R * 1.02 * o.k, dir = 1, go1 = z.x + full <= o.max, len = go1 ? full : 0, x2 = z.x + dir * len;
    const a = C.shut, b = a + C.roll, c = b + C.rest, d = c + C.peek, e = d + C.look, g = e + C.open, h = g + C.stand, go = leave(x2, f);
    return { T: at + h + go.T, at(t) {
      const u = t - at; if (u < 0) return calm(t); if (u >= h) return go.at(u - h);
      // roll: heavy start, long run-out, then it rocks and settles
      const r = clamp((u - a) / C.roll), run = r < .3 ? r * r / .3 : 1 - (1 - r) * (1 - r) / .7, v = u - b, rock = v > 0 ? 7 * Math.exp(-v / 260) * sin(v / 120) : 0, sway = go1 ? 0 : 20 * sin(PI * 4 * r) * (1 - r);          // no room: it only rocks
      const turn = dir * f * ((u > c || !go1 ? 0 : 360 * run) + rock + sway);
      return { ...base, face: F, x: z.x + dir * len * run + dir * (rock + sway) * rad * R * o.k, rot: turn,
        walk: u < e ? l => { const m = z.walk(l), q = 1 - span(u, 0, 260); return { s: m.s, v: m.v * q, push: m.push * q }; } : () => still,
        curl: l => u < c ? ease((u - l * .8) / (a - 300)) : 1 - ease((u - e - l) / (C.open - 380)),
        peek: span(u, c, d) - span(u, e + 150, g), look: -9 * bump(u, d + 300, 380, 500, 420), blink: Math.max(blinkAt(u, d + 60, d + 1320, d + 1540, g + 300), u < a ? span(u, 0, 110) : 0),
        breath: .8 * sin((u - e) / 620) * span(u, g, g + 300) * (1 - span(u, h - 300, h)) };
    } };
  }
  return { total, calm, tapped, marks: { t1, t2 }, C };
}

/* ---------- the run across the window: in, leaps into a ball, rolls, leaps out, gone ---------- */
const ONCE = TAU * R * 1.02;                                                // one turn of the ball
function dash(o) {                                                          // k, ground, width (px), secs, over { x, h } (px)
  const pad = 640 * o.k, end = (o.width + 2 * pad) / o.k, pace = end / o.ms, n = Math.max(1, Math.round(end * .3 / ONCE)), FOLD = 430;
  const A = (Math.round((end - n * ONCE - 300) / 2 / LEAP - .26) + .26) * LEAP, B = A + n * ONCE, mid = o.over ? (o.over.x + pad) / o.k : 0;
  const arc = (s, a, l, h) => { const u = (s - a) / l; return u > 0 && u < 1 ? 4 * h * u * (1 - u) : 0; };
  return { T: o.ms, A, B, when: s => s / pace, at(t) {
    const s = t * pace, ph = z => (z < (A + B) / 2 ? z : z - B + .2 * LEAP) / LEAP;
    return { k: o.k, ground: o.ground, face: () => 1, x: -pad + s * o.k, peek: 0, look: 0, nod: 0, breath: 0, blink: blinkAt(t, (B + 900) / pace),
      walk: () => ({ s: 0, v: 0, push: 0 }), run: l => ph(s - l * pace), rot: s < A ? 0 : s < B ? (s - A) / (B - A) * 360 * n % 360 : 46 * (1 - Math.pow(1 - clamp((s - B) / FOLD), 2)),
      hop: o.over ? arc(s, A, mid - 380 - A, 70) + arc(s, mid - 380, 760, o.over.h / o.k + 60) : arc(s, A, 640, 120) + arc(s, A + 640, 330, 30) + arc(s, B - 90, 720, 105),
      curl: l => ease((s - l * pace * .6 - A) / FOLD) - ease((s - l * pace * .5 - B) / FOLD) };
  } };
}
/* run({ bottom, over, height, into, done }): one-shot layer over the page. Lets every click through and removes itself. */
let layer = null;
function run(opt = {}) {
  if (layer || document.hidden) return false;
  const el = document.createElement('div'), into = opt.into || document.body, quiet = matchMedia(QUIET), still = opt.still || quiet.matches;
  el.className = 'cm-run'; el.setAttribute('aria-hidden', 'true'); el.innerHTML = '<svg focusable="false"></svg>'; if (opt.into) el.style.position = 'absolute'; into.append(el);
  const W = el.offsetWidth, H = opt.height || (W < 700 ? 66 : clamp(W / 15, 84, 124)), k = H / HEIGHT;
  el.style.height = Math.ceil(H * 1.6 + (opt.over ? opt.over.h : 0)) + 'px'; el.style.bottom = (opt.bottom || 0) + 'px';
  const p = build(el.firstChild), d = dash({ k, ground: el.offsetHeight - 2, width: W, ms: W < 700 ? 3100 : 4500, over: opt.over }), T = still ? 3000 : d.T;
  let raf = 0, last = 0, now = 0;
  const clean = () => { if (layer !== api) return; layer = null; cancelAnimationFrame(raf); document.removeEventListener('visibilitychange', gone); quiet.removeEventListener('change', clean); removeEventListener('resize', wide); removeEventListener('keydown', key); el.remove(); if (opt.done) opt.done(); };
  const gone = () => { if (document.hidden) clean(); }, wide = () => { if (el.offsetWidth !== W) clean(); }, key = e => { if (e.key === 'Escape') clean(); };
  function draw(t) {                                                        // reduced motion: only the head and first cards look in, faded
    if (still) { pose(p, { ...d.at(0), run: null, hop: 0, rot: 0, blink: 0, curl: () => 0, x: -250 * k }); el.style.opacity = bump(t, 0, 350, 2300, 350).toFixed(2); } else pose(p, d.at(t));
  }
  function frame(ts) { now += last ? Math.min(50, ts - last) : 0; last = ts; if (now >= T) return clean(); draw(now); raf = requestAnimationFrame(frame); }
  const api = layer = { stop: clean, seek(t) { cancelAnimationFrame(raf); draw(t); }, T, plan: d, el };
  document.addEventListener('visibilitychange', gone); quiet.addEventListener('change', clean); addEventListener('resize', wide); addEventListener('keydown', key);
  draw(0); raf = requestAnimationFrame(frame); return api;
}

/* hide(el, start, free): five quick taps on el start the run. Nothing is prevented or delayed; the count survives a page change. */
const busy = () => { const a = document.activeElement; return !!(a && a.matches('input,textarea,select,[contenteditable]')) || !!document.querySelector('dialog[open],[role=dialog],[role=alertdialog]'); };
function hide(el, start, free = () => true) {
  const tap = e => { let s = []; try { s = JSON.parse(sessionStorage.cmTaps || '[]'); } catch (x) {}
    s = s.filter(t => Date.now() - t < 2200).concat(Date.now()); if (s.length > 4) { s = []; if (free() && !busy()) start(); } try { sessionStorage.cmTaps = JSON.stringify(s); } catch (x) {} };
  el.addEventListener('click', tap); return () => el.removeEventListener('click', tap);
}

function mount(bar, heading, opt = {}) {
  const host = document.createElement('div'); host.className = 'cm'; host.setAttribute('aria-hidden', 'true');
  host.innerHTML = '<svg focusable="false"></svg><i></i>';
  bar.append(host);
  const svg = host.firstChild, btn = host.lastChild, p = build(svg), quiet = matchMedia(QUIET);
  let pl, now = 0, tap = null, play = null, raf = 0, last = 0, on = false, seen = true, wide = 0;
  const H = opt.height || 52, k = H / HEIGHT, W = 1100 * k;
  function fit() {                                                          // free strip right of the heading
    const s = host.offsetWidth, rg = document.createRange(), box = host.getBoundingClientRect(); rg.selectNodeContents(heading);
    const free = (rg.getBoundingClientRect().right - box.left) * s / box.width + 20, len = 2 * PI * R * 1.02 * k;
    const max = s - R * k - 4, stop = Math.max(free + W / 2, max - len - 1);
    if (stop + W / 2 > s) return false;
    pl = plan({ k, ground: host.offsetHeight, from: s + W / 2 + 6, stop, max }); return true;
  }
  const run = () => play || { T: pl.total, at: pl.calm };
  function draw() { const q = run().at(now); pose(p, q); btn.style.transform = `translate(${(q.x - W / 2).toFixed(1)}px,0)`; }
  function frame(ts) {
    raf = 0; if (!on || !seen || document.hidden) return;
    now += last ? Math.min(50, ts - last) : 0; last = ts;
    if (now >= run().T) return stop();
    draw(); raf = requestAnimationFrame(frame);
  }
  const wake = () => { if (on && seen && !document.hidden && !raf) { last = 0; raf = requestAnimationFrame(frame); } };
  function stop() { const was = on; on = false; cancelAnimationFrame(raf); raf = 0; host.classList.remove('on', 'still', 'bye'); if (was && opt.done) opt.done(); }
  const shown = () => host.classList.contains('on');
  function bye() { if (shown()) { host.classList.add('bye'); setTimeout(() => { if (host.classList.contains('bye')) stop(); }, 260); } }   // fades out where it stands
  function visit(still) {
    stop(); if (!fit()) return false; now = 0; tap = play = null; wide = host.offsetWidth; host.classList.add('on');
    if (still || quiet.matches) { host.classList.add('still'); pose(p, { ...pl.calm(pl.marks.t1), walk: () => ({ s: 0, v: 0, push: 0 }) }); return true; }
    on = true; draw(); wake(); return true;
  }
  function poke() { if (!on || tap != null) return; const q = run().at(now); if (Math.abs(q.face(320) + q.face(0)) < 1.999 || q.x > host.offsetWidth - 20) return; tap = now; play = pl.tapped(now); }
  const calmer = () => { if (quiet.matches) stop(); }, sized = () => { if (host.offsetWidth !== wide) bye(); }, key = e => { if (e.key === 'Escape') bye(); };
  btn.addEventListener('mousedown', e => e.preventDefault());                // a tap never takes the focus from a field
  btn.addEventListener('click', poke); document.addEventListener('visibilitychange', wake); quiet.addEventListener('change', calmer); addEventListener('resize', sized); addEventListener('keydown', key);
  const watch = new IntersectionObserver(e => { seen = e[e.length - 1].isIntersecting; wake(); }, { threshold: .9 }); watch.observe(bar);
  function destroy() { stop(); watch.disconnect(); document.removeEventListener('visibilitychange', wake); quiet.removeEventListener('change', calmer); removeEventListener('resize', sized); removeEventListener('keydown', key); host.remove(); }
  return { visit, tap: poke, stop, destroy, host, get plan() { return pl; }, get on() { return on; }, get at() { return now; }, jump(ms) { if (on) { now = ms; draw(); } },
    seek(ms, at) { on = false; fit(); host.classList.add('on'); play = at == null ? null : pl.tapped(at); now = ms; draw(); } };
}
export { hide, mount, run };
