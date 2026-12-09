// ---------------- sound design: a quiet newsroom reading an online graphic. Times mirror explainer(). ----------------
function scoreSound(k) {
  const D = DURATION;
  const pan = (px) => H.clamp((px / 1280) * 2 - 1, -1, 1) * 0.6;
  const when = (t0, t1, ease, u) => { for (let i = 0; i <= 400; i++) { const t = t0 + ((t1 - t0) * i) / 400; if (ease(i / 400) >= u - 1e-6) return t; } return t1; };
  // felt pen: nib touch + a stroke for the draw-on span
  const pen = (a, b, g = 1, p = 0, minor = true) => {
    k.noise(a, { dur: 0.018, filter: 'bandpass', f: 1600, q: 1.3, gain: 0.12 * g, a: 0.001, pan: p, minor });
    k.play('stroke', a, { material: 'pen', dur: b - a, gain: 1.5 * g, pan: p, minor });
  };
  const type = (t, g, p) => k.withMinor(() => { k.noise(t, { dur: 0.016, filter: 'bandpass', f: 2300, q: 1.6, gain: 0.2 * g, a: 0.001, pan: p }); k.tone(t, { f: 240, dur: 0.03, gain: 0.05 * g, pan: p }); });
  const scroll = (t0, t1, dist) => {
    k.noise(t0, { dur: t1 - t0 + 0.1, color: 'pink', filter: 'bandpass', f: [[0, 260], [(t1 - t0) * 0.5, 520], [t1 - t0 + 0.1, 240]], q: 0.7, gain: 0.09, a: (t1 - t0) * 0.45 });
    for (let s = 120; s <= dist; s += 120) {
      const tn = when(t0, t1, H.ease.inOut, s / dist);
      k.withMinor(() => { k.noise(tn, { dur: 0.012, filter: 'bandpass', f: 1900, q: 2, gain: 0.22, a: 0.001, pan: 0.35 }); k.tone(tn, { f: 330, dur: 0.025, gain: 0.05, pan: 0.35 }); });
    }
  };
  // counter ticks: one per step of the eased progress, never closer than 1/12 s (slows as it settles)
  const counter = (t0, t1, ease, steps, p) => {
    let last = -1, lastT = -1;
    for (let t = t0; t <= t1 + 1e-6; t += 1 / 120) {
      const v = Math.floor(ease(seg(t, t0, t1)) * steps);
      if (v !== last && t - lastT >= 1 / 12) { type(t, 0.8 + 0.3 * (v / steps), p); last = v; lastT = t; }
    }
  };
  const typed = (t0, t1, n, p, g = 1) => { for (let i = 0; i < n; i++) k.play('key', t0 + ((t1 - t0) * i) / n, { gain: 0.8 * g, pan: p, minor: true }); };
  const steps = (t0, t1, p0, p1) => { let i = 0; for (let t = t0; t < t1; t += 0.21, i++) k.play('tock', t, { f: i % 2 ? 170 : 190, gain: 0.2, pan: H.lerp(p0, p1, (t - t0) / (t1 - t0)) + (i % 2 ? 0.08 : -0.08), minor: true }); };
  const clink = (t, f, p) => { k.tone(t, { f, dur: 0.22, gain: 0.07, a: 0.001, pan: p, verb: 0.2, minor: true }); k.tone(t, { f: f * 2.4, dur: 0.08, gain: 0.03, a: 0.001, pan: p, minor: true }); };

  k.bed('room', 0, D, { gain: 0.35 });
  const CH = [['C4', 'E4', 'G4', 'B4'], ['A3', 'C4', 'E4', 'G4'], ['F3', 'A3', 'C4', 'E4'], ['G3', 'B3', 'D4', 'G4']];
  k.music('pad', 0.3, 66.0, { bpm: 84, gain: 0.45, chords: CH });
  k.music('pad', 66.0, D - 0.25, { bpm: 60, gain: 0.45, chords: [['C4', 'E4', 'G4', 'C5']] });

  // ---- beat 1: the hook
  k.noise(0.0, { dur: 0.6, filter: 'bandpass', f: [[0, 500], [0.6, 900]], q: 0.8, gain: 0.06, a: 0.1, pan: -0.1, minor: true });
  k.play('pop', 0.14, { f: 520, gain: 0.7, pan: pan(176) });
  pen(0.5, 1.6, 0.7, pan(176));
  k.play('tock', 0.95, { f: 300, gain: 0.5 });
  scroll(3.4, 4.5, 720);

  // ---- beat 2: Alice pays the full price
  k.play('tock', 4.62, { f: 340, gain: 0.28, pan: pan(125), minor: true });
  k.play('pop', 5.02, { f: 700, gain: 0.5, pan: pan(250), minor: true });
  counter(5.4, 10.4, H.ease.inOut, 36, pan(340));
  [0.16, 0.36, 0.55, 0.76].forEach((f, i) => {
    const tc = when(5.4, 10.4, H.ease.inOut, f);
    pen(tc, tc + 0.14, 1.6, pan(220 + 350 * f), false);
    k.tone(tc, { f: ['D4', 'C4', 'D4', 'B3'][i], type: 'triangle', dur: 0.22, gain: 0.1, hold: 0.06, filter: 'lowpass', f2: 1000, pan: pan(220 + 350 * f), minor: true });
  });
  k.play('tock', 10.4, { f: 260, gain: 0.6, pan: pan(340) });
  pen(10.4, 10.8, 1.2, pan(560));
  k.play('ding', 10.62, { f: 'G5', gain: 0.22, pan: pan(560), minor: true });

  // ---- beat 3: it becomes a craft
  pen(12.0, 12.6, 0.9, pan(250));
  typed(12.2, 13.0, 10, pan(390));
  k.play('paper', 12.8, { dur: 0.3, gain: 0.7, pan: pan(330), minor: true });
  k.play('tock', 13.05, { f: 300, gain: 0.45, pan: pan(330) });
  typed(13.2, 13.75, 7, pan(250), 0.6);
  for (let i = 0; i < 3; i++) typed(13.7 + i * 0.4, 14.15 + i * 0.4, 6, pan(280), 0.55);
  k.play('stamp', 15.02, { gain: 0.75, pan: pan(480) });
  k.noise(15.8, { dur: 0.5, color: 'pink', filter: 'bandpass', f: [[0, 300], [0.5, 520]], q: 0.8, gain: 0.07, a: 0.2, pan: pan(955), minor: true });
  k.play('tock', 16.1, { f: 220, gain: 0.5, pan: pan(955) });
  typed(16.4, 17.2, 9, pan(1110));
  k.play('swish', 17.3, { dur: 0.7, gain: 0.45, pan: 0.1, minor: true });
  k.play('slap', 18.2, { gain: 0.6, pan: pan(1172) });
  pen(18.5, 18.9, 1.1, pan(1172));

  // ---- beat 4: Bob's shortcut
  k.play('tock', 20.12, { f: 340, gain: 0.28, pan: pan(765), minor: true });
  k.play('pop', 20.62, { f: 700, gain: 0.5, pan: pan(1172), minor: true });
  typed(21.4, 22.2, 12, pan(1020));
  pen(22.0, 22.8, 0.9, pan(1180));
  k.play('swish', 23.05, { dur: 0.6, gain: 0.4, pan: pan(1172), minor: true });
  k.play('tock', 24.0, { f: 520, gain: 0.45, pan: pan(1172) });
  counter(24.4, 25.6, H.ease.out, 10, pan(1000));
  k.play('impact', 25.6, { gain: 0.85, pan: pan(1000) });
  k.play('ding', 25.62, { f: 'C5', gain: 0.55, pan: pan(1000) });
  pen(25.8, 26.5, 1.3, pan(1000), false);

  // ---- beat 5: Bob's report improves it
  pen(29.6, 30.6, 0.9, pan(650));
  k.play('tick', 31.3, { gain: 0.6, pan: pan(610), minor: true });
  typed(31.4, 32.4, 11, pan(260));
  k.play('paper', 32.6, { dur: 0.25, gain: 0.5, pan: pan(440), minor: true });
  k.play('stamp', 33.02, { gain: 0.75, pan: pan(440) });
  k.play('success', 33.35, { f: 'G5', gain: 0.45, pan: pan(440) });
  scroll(35.0, 36.0, 720);

  // ---- beat 6: over coffee
  steps(36.6, 38.2, pan(170), pan(520));
  k.noise(38.05, { dur: 0.7, filter: 'highpass', f: [[0, 3000], [0.7, 6500]], q: 0.7, gain: 0.07, a: 0.2, pan: 0, verb: 0.2, minor: true });
  clink(38.22, 2350, pan(500)); clink(38.34, 2800, pan(420)); clink(38.47, 2550, pan(790));
  pen(38.8, 40.2, 1.0, pan(640));
  pen(40.4, 41.3, 0.55, pan(880));
  pen(41.3, 41.45, 2.0, pan(946), false);
  k.tone(41.3, { f: 'D4', type: 'triangle', dur: 0.24, gain: 0.2, hold: 0.08, filter: 'lowpass', f2: 1200, pan: pan(946) });
  k.tone(41.48, { f: 'A3', type: 'triangle', dur: 0.4, gain: 0.2, hold: 0.12, filter: 'lowpass', f2: 900, pan: pan(946) });
  k.play('erase', 42.0, { dur: 1.1, gain: 0.55, minor: true });
  steps(43.2, 44.8, pan(520), pan(170));

  // ---- beat 7: agents learn alone
  for (let i = 0; i < 6; i++) k.play('pop', 45.22 + i * 0.22, { f: 560 + i * 45, gain: 0.55, pan: pan(DESKS[i][0]) });
  pen(46.6, 47.4, 0.8, -0.45); pen(46.62, 47.4, 0.8, 0.45);
  for (let c = 0; c < 3; c++) { k.play('tick', 47.45 + c * 0.6, { f: 3600 + c * 300, gain: 0.55, pan: -0.45, minor: true }); k.play('tick', 47.72 + c * 0.6, { f: 3800 + c * 300, gain: 0.55, pan: 0.45, minor: true }); }

  // ---- beat 8: CSP connects them
  k.play('erase', 50.5, { dur: 0.8, gain: 0.6, minor: true });
  k.play('pop', 51.05, { f: 480, gain: 0.8 });
  k.play('ding', 51.4, { f: 'E5', gain: 0.35 });
  pen(51.8, 52.6, 0.55, 0);
  pen(53.0, 53.4, 1.2, pan(205));
  k.play('ding', 53.2, { f: 'G5', gain: 0.2, pan: pan(205), minor: true });
  k.play('swish', 53.65, { dur: 0.8, gain: 0.4, pan: -0.3, minor: true });
  k.play('tock', 54.6, { f: 460, gain: 0.5 });
  k.play('ding', 54.62, { f: 'C5', gain: 0.3 });
  k.play('swish', 55.05, { dur: 0.8, gain: 0.4, pan: 0.1, minor: true });
  k.play('ding', 56.0, { f: 'G5', gain: 0.38, pan: pan(1065) });
  k.play('ding', 56.08, { f: 'B5', gain: 0.32, pan: pan(215) });

  // ---- beat 9: pull back to the network
  k.play('riser', 59.0, { dur: 2.5, gain: 0.55 });
  const net = buildNet(); let lastA = -1, lastB = -1;
  for (const e of net.ev) {
    const p = pan(net.pos[e.s][0]), a = e.t0 + EV_D, b = e.t0 + 2 * EV_D + 0.15;
    if (a - lastA > 0.14) { k.play('tick', a, { f: 3400, gain: 0.45, pan: p, minor: true }); lastA = a; }
    if (b - lastB > 0.3) { k.tone(b, { f: ['G5', 'A5', 'C6', 'E6'][Math.floor(b * 7) % 4], dur: 0.5, gain: 0.05, a: 0.003, pan: p, verb: 0.3, minor: true }); lastB = b; }
  }
  pen(63.4, 64.2, 1.2, 0, false);

  // ---- beat 10: the takeaway
  k.noise(66.0, { dur: 0.5, filter: 'bandpass', f: [[0, 400], [0.5, 800]], q: 0.8, gain: 0.07, a: 0.1, pan: -0.3, minor: true });
  k.play('pop', 66.14, { f: 520, gain: 0.55, pan: pan(116), minor: true });
  k.play('tock', 66.3, { f: 280, gain: 0.55 });
  ['F4', 'C5', 'A5'].forEach((f, i) => k.play('ding', 66.5 + i * 0.09, { f, gain: 0.42 - i * 0.07, pan: (i - 1) * 0.25 }));
}
