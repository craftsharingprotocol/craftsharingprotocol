const { chromium } = require('playwright');
const fs = require('fs');
const { spawn } = require('child_process');
const FPS = 30, dir = __dirname;
(async () => {
  const b = await chromium.launch();
  const p = await b.newPage({ viewport: { width: 1280, height: 800 } });
  p.on('console', (m) => { if (m.type() === 'error') console.log('ERR', m.text()); });
  p.on('pageerror', (e) => console.log('PAGEERR', e.message));
  await p.goto('file://' + dir + '/explainer-wrapped.html');
  await p.waitForFunction('window.__ready', null, { timeout: 90000 });
  const D = await p.evaluate('window.DURATION');
  // audio
  const au = await p.evaluate(async () => {
    const r = await SOUND.renderOffline(window.scoreSound, window.DURATION, 48000, { voiceover: false });
    const g = r.peak > 0.97 ? 0.97 / r.peak : 1, pcm = new Int16Array(r.inter.length);
    for (let i = 0; i < pcm.length; i++) pcm[i] = Math.max(-32768, Math.min(32767, Math.round(r.inter[i] * g * 32767)));
    const u8 = new Uint8Array(pcm.buffer); let s = ''; const CH = 0x8000;
    for (let i = 0; i < u8.length; i += CH) s += String.fromCharCode.apply(null, u8.subarray(i, i + CH));
    return { b64: btoa(s), peak: r.peak };
  });
  const pcm = Buffer.from(au.b64, 'base64'), hd = Buffer.alloc(44);
  hd.write('RIFF', 0); hd.writeUInt32LE(36 + pcm.length, 4); hd.write('WAVEfmt ', 8); hd.writeUInt32LE(16, 16); hd.writeUInt16LE(1, 20); hd.writeUInt16LE(2, 22);
  hd.writeUInt32LE(48000, 24); hd.writeUInt32LE(48000 * 4, 28); hd.writeUInt16LE(4, 32); hd.writeUInt16LE(16, 34); hd.write('data', 36); hd.writeUInt32LE(pcm.length, 40);
  fs.writeFileSync(dir + '/csp-explainer.wav', Buffer.concat([hd, pcm]));
  console.log('audio peak', au.peak.toFixed(3));
  if (process.argv[2] === 'audio') { await b.close(); return; }
  // video
  const ff = spawn('ffmpeg', ['-y', '-loglevel', 'error', '-f', 'image2pipe', '-framerate', String(FPS), '-c:v', 'mjpeg', '-i', '-', '-i', dir + '/csp-explainer.wav',
    '-c:v', 'libx264', '-preset', 'medium', '-crf', '21', '-pix_fmt', 'yuv420p', '-c:a', 'aac', '-b:a', '192k', '-shortest', '-movflags', '+faststart', dir + '/csp-explainer.mp4'], { stdio: ['pipe', 'inherit', 'inherit'] });
  const N = Math.round(D * FPS); let worst = 0;
  for (let i = 0; i < N; i++) {
    const r = await p.evaluate((t) => { const t0 = performance.now(); window.seek(t); const ms = performance.now() - t0; return { ms, d: document.getElementById('cv').toDataURL('image/jpeg', 0.95) }; }, i / FPS);
    worst = Math.max(worst, r.ms);
    if (!ff.stdin.write(Buffer.from(r.d.split(',')[1], 'base64'))) await new Promise((res) => ff.stdin.once('drain', res));
    if (i % 300 === 0) console.log('frame', i, '/', N);
  }
  ff.stdin.end();
  await new Promise((res) => ff.on('close', res));
  console.log('done; slowest frame ms', worst.toFixed(1));
  await b.close();
})();
