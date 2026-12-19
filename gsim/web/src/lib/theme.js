/**
 * Theme selection: default (navy), graphite (dark mode) or light.
 *
 * The switch itself is one attribute on <html>; every colour follows from the
 * matching `:root` block in styles.css, which redefines Tailwind's `--color-*`
 * variables. No component reads this.
 *
 * Applied to `document.documentElement` rather than held only in React state
 * so `<body>`'s own background follows -- body sits outside the React tree, and
 * a dark body behind a light app shows through as a flash on load and as a
 * band under short content.
 */

const STORAGE_KEY = 'gsim.theme';

// The order the title bar button cycles through. Dark mode is stored as
// 'graphite' because older versions saved 'dark' for what is now the default.
export const THEMES = ['default', 'graphite', 'light'];

/** Stored choice, else the default. */
export function initialTheme() {
  try {
    const saved = localStorage.getItem(STORAGE_KEY);
    if (THEMES.includes(saved)) return saved;
  } catch {
    /* storage blocked (private mode); use the default */
  }
  return 'default';
}

export function nextTheme(theme) {
  return THEMES[(THEMES.indexOf(theme) + 1) % THEMES.length];
}

export function applyTheme(theme) {
  const root = document.documentElement;
  // The default is the ABSENCE of the attribute, so first paint needs no script.
  if (theme === 'default') root.removeAttribute('data-theme');
  else root.setAttribute('data-theme', theme);
  // Lets the browser paint native widgets (scrollbars, form controls, the
  // canvas behind the page) to match instead of assuming dark.
  root.style.colorScheme = theme === 'light' ? 'light' : 'dark';
  try {
    localStorage.setItem(STORAGE_KEY, theme);
  } catch {
    /* not persisting is survivable; the session still looks right */
  }
}
