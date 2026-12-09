# CSP explainer video

A 70-second animated explainer in the "Artificial intelligence" editorial style. It is drawn on a 1280x720 canvas, and every frame is a pure function of time.

The homepage serves the checked-in [`website/static/media/csp-explainer.mp4`](../../static/media/csp-explainer.mp4). To publish a replacement, copy the finished MP4 to that path.

## Files

| File | What it is |
| --- | --- |
| `csp-storyboard-v2.html` | The storyboard page. It also holds the **drawing code**: the H helper library, `explainer()`, the figures, the logo and the network. |
| `score.js` | `scoreSound(k)`, the sound design. Its times mirror `explainer()`. |
| `sound.js` | The SOUND kit, unchanged. |
| `player_head.html` | The page shell, styles and control bar. |
| `player_tail.js` | The player loop, plus `window.seek`, `window.DURATION` and `window.scoreSound`. |
| `assemble.py` | Builds the player, `csp-explainer.html`, from the files above. |
| `render.js` | Renders the WAV and the MP4 with headless Chromium (Playwright) and ffmpeg. |
| `shot.js`, `mid.js` | Checks that save still frames: storyboard contact sheets and mid-motion frames. |

The build writes `csp-explainer.html`, `explainer-wrapped.html`, the WAV, the MP4 and the still frames into this folder. They are generated, so git ignores them.

## Edit and rebuild

1. Change the drawing code in `csp-storyboard-v2.html`. `assemble.py` copies everything between `// ---------------- H helper library` and `// ---------------- storyboard ----------------`, so keep both markers.
2. Change sound in `score.js` and the player in `player_head.html` or `player_tail.js`.
3. Rebuild the player. Open `csp-explainer.html` in a browser to watch it.

```bash
cd website/scripts/explainer-video
uv run assemble.py
```

4. Render the video. This writes `csp-explainer.wav` and `csp-explainer.mp4`. It needs Node, Playwright with Chromium, and ffmpeg.

```bash
npm install --no-save playwright
npx playwright install chromium
node render.js
```

To render only the audio:

```bash
node render.js audio
```

`assemble.py` also writes `explainer-wrapped.html`, a full HTML document that `render.js` and `mid.js` load.

## How the published video differs

The MP4 on the website was post-processed with ffmpeg after rendering. A fresh render does not reproduce this edit:

- The last scene is held for 2 seconds, then crossfades into the "Solve it once." title card, which is held at the end.

## Voiceover mix

`render.js` renders the full mix, with no voiceover. For a mix to sit under the narration, change `voiceover: false` to `voiceover: true` in `render.js`. That drops the room bed and music, and plays minor effects at about 60%.

## Fonts

The page loads Caveat, Inter and Libre Baskerville from Google Fonts. Rendering needs network access to fonts.googleapis.com, or the text falls back to system fonts.
