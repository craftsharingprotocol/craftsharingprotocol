const { chromium } = require('playwright');
const fs = require('fs');
(async () => {
  const b = await chromium.launch();
  const p = await b.newPage({ viewport: { width: 1280, height: 800 } });
  p.on('pageerror', (e) => console.log('PAGEERR', e.message));
  await p.goto('file://' + __dirname + '/explainer-wrapped.html');
  await p.waitForFunction('window.__ready', null, { timeout: 90000 });
  const times = [0.7, 4.0, 7.5, 13.1, 17.7, 23.5, 30.8, 37.4, 42.7, 46.9, 60.2, 61.0];
  const d = await p.evaluate((times) => {
    const w = 640, h = 360, o = document.createElement('canvas'); o.width = w * 3; o.height = h * 4;
    const c = o.getContext('2d'), cv = document.getElementById('cv');
    times.forEach((t, i) => { window.seek(t); c.drawImage(cv, (i % 3) * w, Math.floor(i / 3) * h, w, h); });
    return o.toDataURL('image/jpeg', 0.85);
  }, times);
  fs.writeFileSync(__dirname + '/mid.jpg', Buffer.from(d.split(',')[1], 'base64'));
  await p.screenshot({ path: __dirname + '/ui.png' });
  await b.close();
})();
