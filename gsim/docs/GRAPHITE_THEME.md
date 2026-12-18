# Task: make Graphite the dark theme

Replace GSim's navy dark theme with Graphite: neutral grey surfaces, periwinkle for sent and
interactive, moss for received and live, amber for pending, coral for errors. This is a colour
change only.

Paths are relative to the `gsim/` folder.

## Scope

- Graphite **replaces** the current dark theme. It is not a third theme, and the theme toggle stays
  as it is.
- Light mode does not change. Leave the `:root[data-theme='light']` block alone.
- No component, layout, text, spacing or behaviour changes. No `.jsx` file needs an edit: every
  class already goes through the `--color-*` variables.
- Keep each file's line endings. `styles.css` is LF; `index.html` and `__main__.py` are CRLF.

## Edits

Three files hold the dark theme. All three must change together: the second and third paint the
window before the stylesheet loads, so missing one gives a navy flash at launch.

### 1. `web/src/styles.css`

Replace the whole "Dark: lifted navy." comment **and** the `:root:not([data-theme='light'])` rule
that follows it, down to that rule's closing `}`, with this:

```css
/* ---------------------------------------------------------------------------
   Dark: graphite.

   Neutral grey surfaces, so colour is left to mean something: periwinkle for
   sent and interactive, moss for received and live, amber for pending, coral
   for errors. The positional roles are unchanged (950 ground, 900 panel, 800
   raised/borders, 700 control borders, 600 dimmest text ... 50 brightest), so
   no component changes. Text measured on slate-900 / slate-800:

       600  #9a9da3   5.8 / 4.7      400  #b4b7bc   7.8 / 6.4
       500  #a6a9af   6.7 / 5.5      200  #dadbde  11.4 / 9.3

   Every accent text step stays >= 4.5:1 on slate-800. sky-600/700 are the
   primary button and its (darker) hover, at 5.5 and 7.1:1 under white text.

   The dark end of each accent (600-950) is set too: left at Tailwind's values
   those tints and borders keep the old blue and green hues.

   Scoped to "not light" so nothing set here can leak into a step the light
   block does not redefine.
--------------------------------------------------------------------------- */
:root:not([data-theme='light']) {
    --color-slate-950: #18191b;
    --color-slate-900: #222326;
    --color-slate-800: #303236;
    --color-slate-700: #42454a;
    --color-slate-600: #9a9da3;
    --color-slate-500: #a6a9af;
    --color-slate-400: #b4b7bc;
    --color-slate-300: #cacccf;
    --color-slate-200: #dadbde;
    --color-slate-100: #e8e9ea;
    --color-slate-50: #f5f5f6;

    --color-sky-200: #d5dbff;
    --color-sky-300: #b9c3ff;
    --color-sky-400: #a1aefc;
    --color-sky-500: #7f8ef0;
    --color-sky-600: #4f5fc9;
    --color-sky-700: #414fad;
    --color-sky-800: #36428f;
    --color-sky-900: #2d3774;
    --color-sky-950: #20264b;
    --color-emerald-300: #bfe08c;
    --color-emerald-400: #a6cf6b;
    --color-emerald-500: #8fba52;
    --color-emerald-600: #6b9136;
    --color-emerald-700: #53722a;
    --color-emerald-800: #415922;
    --color-emerald-900: #35481d;
    --color-emerald-950: #232f15;
    --color-amber-300: #f5c77e;
    --color-amber-400: #ecb053;
    --color-amber-500: #d89b3d;
    --color-amber-900: #5a4016;
    --color-amber-950: #36270f;
    --color-rose-200: #ffc9c4;
    --color-rose-300: #ffa39b;
    --color-rose-400: #f6877d;
    --color-rose-500: #e66a60;
    --color-rose-900: #6d2a25;
    --color-rose-950: #401a18;
}
```

This block sets more steps than the one it replaces (sky 800-950, emerald 600-950, amber 900-950,
rose 900-950). Keep them all. The app uses them for tints, borders and the on/off switch, and they
previously fell through to Tailwind's own blues and greens.

### 2. `web/index.html`

In the inline `<style>`, change the dark background only:

```diff
-      html { background: #070d19; color-scheme: dark; }
+      html { background: #18191b; color-scheme: dark; }
```

### 3. `__main__.py`

In the `webview.create_window(...)` call:

```diff
-                          background_color="#070D19")
+                          background_color="#18191B")
```

## Leave as they are

These hold colours too, but are not part of this change:

- The delete button in `ConfirmDialog.jsx` uses `rose-600` / `rose-700`, which neither theme defines.
  It keeps Tailwind's red, as today. White text on it is 4.8:1.
- The select arrow's `%2394a3b8` stroke in `styles.css`.
- The literal fallbacks in `.dot-live` and `.dot-pending`. `color-mix` overrides them.
- `web/public/favicon.svg` and everything in `assets/`.

## Build and check

1. `cd web && npm run build`. FastAPI serves `web/ui_dist`, so the app stays navy until this runs.
2. This must print nothing:
   `grep -rniE "070d19|111a2c|1c2740" web/src web/index.html web/ui_dist __main__.py`
3. Start the desktop app in dark mode. The window should open on dark grey, with no navy or white
   flash.
4. In dark mode, look at:
   - Sidebar: running dots are moss, waiting dots are amber, stopped dots are grey.
   - Compose: the Send button is periwinkle, and the selected message row has a periwinkle tint.
   - Console: names are periwinkle in Sent and moss in Received.
   - Dialogs: connection, behaviour, received filters, delete.
5. Switch to light mode. It should look exactly as it did before.

## Measured contrast

Lowest text contrast in each group, on panels (`slate-900`) and raised surfaces (`slate-800`).
The target is 4.5:1.

| Text | Panel | Raised |
| --- | --- | --- |
| Dimmest grey, `slate-600` | 5.8 | 4.7 |
| Body, `slate-200` | 11.4 | 9.3 |
| Sky 300-400 | 7.5 | 6.1 |
| Emerald 300-500 | 7.0 | 5.7 |
| Amber 300-500 | 6.5 | 5.3 |
| Rose 300-400 | 6.5 | 5.3 |
| White on the primary button, `sky-600` | 5.5 | |
| White on its hover, `sky-700` | 7.1 | |
