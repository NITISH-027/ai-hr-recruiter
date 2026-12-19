# Shortlist — the black / glass / light build

Four screens (Today, Queue, Answer, Approve) plus the phone anchor, in the
language drawn from the reference: pure black canvas, glass surfaces with a
1px inner light, two shapes only (circles for icon buttons, pills for anything
with a label), one iridescent hero object per screen, accent in light
(violet #AF31E1 -> magenta #C534FE -> red-magenta #E12643) with the single flat
accent fill reserved for the primary action.

The orb is live: assets/webgl-orb.js mounts a raw-WebGL shader into a canvas in
each orb slot (no library, no build step), with assets/orb.png underneath as the
rendered fallback. Each screen mounts with its own seed, so no two orbs match.
The shader animates itself at 30fps, pauses off-screen and on hidden tabs, and
renders one still frame under `prefers-reduced-motion: reduce`. If WebGL is
missing or the shader will not compile, `mount` returns null, the canvas is
hidden and the PNG carries the screen. The bloom sits behind the canvas; the
score ring and the digit sit above it. Slots stay 340 / 232 / 172.

## Run

Static files. Any static host, or:

    python3 -m http.server 8099

Then `?view=today|queue|answer|approve`.

## Changing the orb art

The fallback still is `assets/orb.png` (600px, transparent). The live shader is
`assets/webgl-orb.js`: `WebglOrb.mount(canvas, {seed, maxFps, k, dprCap})`.
Seeds per screen live in `ORB_SEEDS` in assets/app.js.

## Interaction

- The three stat pills on Today are the queue's filters (waiting / blocked /
  draft). Clicking one filters the queue and puts a removable chip above the
  row; the active pill stays pressed. Each pill and chip is a real button with
  hover, a 1px violet focus ring and `aria-pressed`.
- Queue cards are buttons: the middle card is the active candidate, the side
  cards lift it on click. Filtered sets keep the active card centred.
- Keys: H today, J queue, K answer, A approve, Enter opens the active candidate.
- Every transition is disabled under `prefers-reduced-motion: reduce`; the slow
  orb drift only runs when motion is welcome.

## Files

    index.html          the four screens
    assets/style.css    the whole language, plus the 390-wide phone layout
    assets/app.js       data binding, filters, keys, screen swaps
    assets/api.js       every backend call; demo mode runs on the fixtures
    assets/fixtures.js  demo data
    assets/fonts.css    General Sans, inlined
    assets/webgl-orb.js the live orb shader
    assets/orb.png      the rendered fallback orb

## Backend

api.js is the only place that talks to a server. Demo mode is the default and
needs no server. Live is the default; ?demo=1 or mode:"demo" switches
to /api/today, /api/candidates, /api/candidates/:id, /api/candidates/:id/draft,
/drafts/:id/send. Field aliases are normalised in one place.

The previous cream/glass build is kept untouched at ../ai-hr-recruiter/.
