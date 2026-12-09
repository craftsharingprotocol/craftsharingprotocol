
// ---------------- player ----------------
(async function () {
  const specs = ['700 96px "Libre Baskerville"', '700 64px "Libre Baskerville"', '700 46px "Libre Baskerville"', '700 32px "Libre Baskerville"', '600 30px "Inter"', '600 28px "Inter"', '400 28px "Inter"', '700 40px "Caveat"', '700 34px "Caveat"'];
  try { await Promise.all(specs.map((f) => document.fonts.load(f, 'AaZz09’“”'))); await document.fonts.ready; } catch (e) {}
  const cv = document.getElementById('cv'), ctx = cv.getContext('2d', { willReadFrequently: true });
  const bPlay = document.getElementById('play'), bSnd = document.getElementById('snd'), bLoop = document.getElementById('loop');
  const scrub = document.getElementById('scrub'), time = document.getElementById('time');
  scrub.max = DURATION;
  let t = 0, playing = false, soundOn = true, loop = true, last = 0, stopSound = null, started = false;
  const mmss = (s) => Math.floor(s / 60) + ':' + String(Math.floor(s % 60)).padStart(2, '0');
  const draw = (tt) => {
    ctx.setTransform(1, 0, 0, 1, 0, 0); ctx.globalAlpha = 1; ctx.textAlign = 'left'; ctx.textBaseline = 'alphabetic';
    explainer(ctx, 1280, 720, tt);
  };
  const ui = () => { scrub.value = t; time.textContent = mmss(t) + ' / ' + mmss(DURATION); bPlay.textContent = playing ? 'Pause' : 'Play'; };
  const silence = () => { if (stopSound) { stopSound(); stopSound = null; } };
  const sound = () => { silence(); if (playing && soundOn) { try { stopSound = SOUND.live(scoreSound, t, { voiceover: false }); } catch (e) {} } };
  const frame = (ts) => {
    if (!playing) return;
    t += Math.min(0.1, (ts - last) / 1000); last = ts;
    if (t >= DURATION) {
      if (loop) { t = 0; sound(); } else { t = DURATION; playing = false; silence(); }
    }
    draw(Math.min(t, DURATION - 0.001)); ui();
    if (playing) requestAnimationFrame(frame);
  };
  const play = () => { if (t >= DURATION - 0.01) t = 0; started = true; playing = true; last = performance.now(); sound(); ui(); requestAnimationFrame(frame); };
  const pause = () => { playing = false; silence(); ui(); };
  const toggle = () => (playing ? pause() : play());
  bPlay.addEventListener('click', toggle);
  cv.addEventListener('click', toggle);
  document.addEventListener('keydown', (e) => { if (e.code === 'Space' && e.target === document.body) { e.preventDefault(); toggle(); } });
  scrub.addEventListener('input', () => { t = Number(scrub.value); started = true; draw(Math.min(t, DURATION - 0.001)); ui(); sound(); });
  bSnd.addEventListener('click', () => { soundOn = !soundOn; bSnd.setAttribute('aria-pressed', String(soundOn)); if (soundOn) sound(); else silence(); });
  bLoop.addEventListener('click', () => { loop = !loop; bLoop.setAttribute('aria-pressed', String(loop)); });
  // frame-by-frame rendering hooks
  window.seek = (tt) => { playing = false; silence(); t = H.clamp(tt, 0, DURATION); draw(Math.min(t, DURATION - 0.001)); ui(); };
  window.DURATION = DURATION; window.scoreSound = scoreSound;
  buildNet();
  draw(2.6);   // poster frame until the first play
  ui();
  window.__ready = true;
})();
</script>
