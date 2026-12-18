# Task: make Graphite light the light theme

Replace GSim's blue-grey light theme with Graphite light: neutral grey surfaces, periwinkle for sent
and interactive, moss for received and running, burnt orange for waiting, brick for errors. This is
a colour change only.

Paths are relative to the `gsim/` folder.

## Scope

- Graphite light **replaces** the current light theme. It is not a third theme, and the theme toggle
  stays as it is.
- This file covers light mode only. Leave the `:root:not([data-theme='light'])` block alone. The
  dark theme has its own file, `docs/GRAPHITE_THEME.md`. The two touch different lines, so they can
  be applied in either order, or only one of them.
- No component, layout, text, spacing or behaviour changes. No `.jsx` file needs an edit: every
  class already goes through the `--color-*` variables.
- Keep each file's line endings. `styles.css` is LF; `index.html` is CRLF.

## Edits

### 1. `web/src/styles.css`

Replace the whole `:root[data-theme='light'] { ... }` rule that defines the `--color-*` variables,
including the comments inside it, with the block below. Keep the "Light mode." comment above it: it
is still accurate. Do not touch the other `[data-theme='light']` rules (`select`, `.dot-live`,
`.dot-pending`).

```css
:root[data-theme='light'] {
    /* Graphite light: neutral greys, the light partner to the Graphite dark
       theme. No pure white, so it stays easy in a dim room. Same roles as the
       dark ramp (950 ground, 900 panel, 800 raised/borders, 700 control
       borders, 600 the dimmest text ... 50 the brightest). Measured on panel /
       raised: 600 at 5.5 / 4.9, 500 at 6.2 / 5.5, body (200) at 12.6 / 11.1. */
    --color-slate-950: #dcdde0;
    --color-slate-900: #eeeef0;
    --color-slate-800: #e0e1e4;
    --color-slate-700: #c2c4c9;
    --color-slate-600: #5c5f66;
    --color-slate-500: #54575e;
    --color-slate-400: #42454b;
    --color-slate-300: #34373c;
    --color-slate-200: #27292d;
    --color-slate-100: #1b1d20;
    --color-slate-50: #101113;

    /* Accents, mid-tone rather than near-black, each on its own hue so the
       console's sky=sent / emerald=received coding survives the switch:
       periwinkle, moss, burnt orange, brick. Moss and orange are held well
       apart because they are the running and waiting dots. Every text step is
       >= 4.5 on both panel and raised, measured as PAINTED where a class adds
       alpha (`emerald-500/80`, `amber-500/90`). sky-600/700 are the primary
       button and its hover: white on them is 5.5 / 7.1. */
    --color-sky-700: #414fad;
    --color-sky-600: #4f5fc9;
    --color-sky-500: #5664cf;
    --color-sky-400: #4250b4;
    --color-sky-300: #3845a3;
    --color-sky-200: #2d388c;
    --color-emerald-600: #4c8530;
    --color-emerald-500: #234a12;
    --color-emerald-400: #376a20;
    --color-emerald-300: #2f5a1c;
    --color-rose-500: #c2493c;
    --color-rose-400: #ad3529;
    --color-rose-300: #9c2d22;
    --color-rose-200: #86241a;
    --color-amber-500: #6b3400;
    --color-amber-400: #994c00;
    --color-amber-300: #824000;

    /* The dark end of each accent is only ever a tint (`bg-rose-950/30`,
       `border-sky-900/50`). Left at Tailwind's values those composite to muddy
       slabs, so in light they become pale tints of the same hue. */
    --color-sky-950: #d5daf8;
    --color-sky-900: #b5bdf0;
    --color-sky-800: #8f9ae6;
    --color-emerald-950: #d8e9cb;
    --color-emerald-900: #b7d5a2;
    --color-emerald-800: #93bd77;
    --color-emerald-700: #58933b;
    --color-rose-950: #f7d9d5;
    --color-rose-900: #eab0a8;
    --color-amber-950: #fae3c6;
    --color-amber-900: #f0c38a;
}
```

This sets two steps the old block did not, `emerald-600` and `rose-500`. Keep them. The app uses them
for the on/off switch and for error badges and borders, and they fell through to Tailwind's own
colours.

### 2. `web/index.html`

In the inline `<style>`, change the light background only. It paints before the stylesheet loads, so
missing it gives a blue-grey flash:

```diff
-      html[data-theme='light'] { background: #d6dce4; color-scheme: light; }
+      html[data-theme='light'] { background: #dcdde0; color-scheme: light; }
```

## Leave as they are

- `background_color` in `__main__.py`. It is the dark theme's background, and the window shows it
  briefly at launch in both modes, as today.
- The delete button in `ConfirmDialog.jsx` uses `rose-600` / `rose-700`, which neither theme defines.
  It keeps Tailwind's red, as today.
- The select arrow's `%23475569` stroke in `styles.css`.
- The literal fallbacks in `.dot-live` and `.dot-pending`. `color-mix` overrides them.

## Build and check

1. `cd web && npm run build`. FastAPI serves `web/ui_dist`, so nothing changes until this runs.
2. This must print nothing:
   `grep -rniE "d6dce4|e4e9ef|d4dbe4" web/src web/index.html web/ui_dist`
3. Start the app and switch to light mode, then look at:
   - Sidebar: running dots are green, waiting dots are orange, stopped dots are grey. Running and
     waiting must be easy to tell apart.
   - Compose: the Send button is periwinkle, and the selected message row has a pale periwinkle tint.
   - Console: names are periwinkle in Sent and green in Received.
   - Dialogs: connection, behaviour, received filters, delete.
4. Switch to dark mode. This task must not have changed it.

## Measured contrast

Lowest text contrast in each group, on panels (`slate-900`) and raised surfaces (`slate-800`).
The target is 4.5:1.

| Text | Panel | Raised |
| --- | --- | --- |
| Dimmest grey, `slate-600` | 5.5 | 4.9 |
| Body, `slate-200` | 12.6 | 11.1 |
| Sky 200-400 | 6.0 | 5.3 |
| Emerald 300-500, including `emerald-500/80` | 5.2 | 4.8 |
| Amber 300-500 | 5.3 | 4.7 |
| Rose 200-400 | 5.5 | 4.8 |
| White on the primary button, `sky-600` | 5.5 | |
| White on its hover, `sky-700` | 7.1 | |
