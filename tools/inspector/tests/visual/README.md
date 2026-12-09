# Inspector visual regression tests

Install the locked npm dependencies and Chromium:

```sh
npm ci --prefix tools/inspector
npx --prefix tools/inspector playwright install chromium
```

The runner serves the actual frontend with deterministic local API fixtures.
It exercises desktop and mobile states, publication identity editing, batch editing and
discovery, automatic media previews, large-file confirmation, and unsupported files.
No backend credentials or real store writes are used. Python tests exercise
the HTTP and stdio boundary.

`baselines.json.gz` is a local, ignored archive of screenshot PNGs.
Capture and review a baseline, then compare subsequent runs against it:

```sh
npm run --prefix tools/inspector test:visual -- --update
npm run --prefix tools/inspector test:visual
```

Screenshot archives and generated reports stay local and must not be committed.
Comparisons require equal dimensions and no pixels differing by more than two
levels per color channel. This accommodates Chromium gradient dithering. The
duration field and editor caret are masked. Duration geometry is fixed so elapsed
time cannot move neighboring fields. Other content and layout are compared.

Failures write before and after PNGs to `output/`. Inspect those images before
changing a baseline. An intentional visual change can regenerate the archive with
`npm run --prefix tools/inspector test:visual -- --update`. Use the same Chromium
version and operating system when comparing screenshots.

Add `-- --artifacts` to retain every before and after image and an HTML comparison
report in `output/`.
