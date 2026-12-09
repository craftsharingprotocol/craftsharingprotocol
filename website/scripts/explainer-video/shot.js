const { chromium } = require('playwright');
const fs = require('fs');
(async () => {
  const b = await chromium.launch();
  const p = await b.newPage({ viewport: { width: 1300, height: 900 } });
  p.on('console', (m) => { if (m.type() === 'error') console.log('ERR', m.text()); });
  p.on('pageerror', (e) => console.log('PAGEERR', e.message));
  const html = '<!doctype html><html><head><meta charset=utf8></head><body>' + fs.readFileSync(__dirname + '/csp-storyboard-v2.html', 'utf8') + '</body></html>';
  fs.writeFileSync(__dirname + '/wrapped.html', html);
  await p.goto('file://' + __dirname + '/wrapped.html');
  await p.waitForFunction('window.__done', null, { timeout: 90000 });
  console.log('fonts', await p.evaluate(() => [document.fonts.check('700 36px "Caveat"'), document.fonts.check('700 46px "Libre Baskerville"')].join()));
  // two contact sheets of five stills each
  for (let s = 0; s < 2; s++) {
    const d = await p.evaluate((s) => {
      const cvs = [...document.querySelectorAll('canvas')].slice(s * 5, s * 5 + 5);
      const o = document.createElement('canvas'); o.width = 1280; o.height = 720 * 5 / 2 * 1; o.width = 1280 * 2 / 2;
      const w = 640, h = 360; o.width = w * 2; o.height = h * 3;
      const c = o.getContext('2d'); c.fillStyle = '#888'; c.fillRect(0, 0, o.width, o.height);
      cvs.forEach((cv, i) => c.drawImage(cv, (i % 2) * w, Math.floor(i / 2) * h, w, h));
      return o.toDataURL('image/jpeg', 0.9);
    }, s);
    fs.writeFileSync(__dirname + `/sheet${s + 1}.jpg`, Buffer.from(d.split(',')[1], 'base64'));
  }
  const cvs = await p.$$('canvas');
  for (const i of [1, 3, 5, 7]) { const d = await cvs[i].evaluate((c) => c.toDataURL('image/jpeg', 0.88)); fs.writeFileSync(__dirname + `/beat${i + 1}.jpg`, Buffer.from(d.split(',')[1], 'base64')); }
  await b.close();
})();
