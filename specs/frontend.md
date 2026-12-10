# One frontend in `frontend/`

Move Workbench's JavaScript and styles into `frontend/` with one entry
point, like Governance and biwak: `rspack.library.js` (identical in all
three) already defaults to `frontend/` as context and `main` as the only
entry. Pages load the bigger apps lazily with `import()`.

## Today

- Sources in four places:
  - `workbench/static/workbench/`: `main.js` (2000 lines), `main.scss`, `weeks.js` with its test, and `lib/` (favicon, timestamp icons);
  - `timer/`: React with redux, react-redux, redux-localstorage, react-draggable, 17 modules (the project and service dropdowns are comboboxes, `timer/combobox.js`), its tests and `index.scss`;
  - `absences/`: React, the absence calendar, `utils.js` with its test, `index.scss`;
  - `planning/`: React, `index.js` (1268 lines), `drag.js`, `style.scss`.
- `rspack.config.js` overrides the library's context and entry with four
  entries (`main`, `timer`, `absences`, `planning`), each with an HTML
  fragment for `{% rspack_assets %}`. `site_base.html` loads `main`; then
  `timer.html`, `planning/_planning.html` and `awt/absence_calendar.html`
  load their own bundle on top.
- Every app bundle contains React and the core-js polyfills of its own
  (`swcWithReactRule()` with `mode: "usage"`). Sizes of today's build
  (minified, gzipped):

  | Bundle | Code of its own | Size |
  |---|---|---|
  | `main` | `main.js`, `weeks.js` | 190 KB, 57 KB |
  | `timer` | about 2,100 lines | 393 KB, 126 KB |
  | `planning` | about 1,600 lines | 270 KB, 85 KB |
  | `absences` | about 330 lines | 251 KB, 80 KB |

  The absence calendar's 330 lines cost 80 KB because of React.
- Nothing else depends on the paths: the Containerfile only runs
  `collectstatic` on the built `static/`, `fl deploy` runs `rspack build`,
  `fl mm` scans everything except `node_modules`, `tmp` etc. The paths
  appear in `package.json`'s `test` script and in AGENTS.md.

## Target

```
frontend/
  main.js            entry: imports the modules, lazily loads the apps
  utils.js, theme.js, forms.js, modal.js, shortcuts.js, ...   (htmx-dialogs.md, step 1)
  weeks.js, weeks.test.js
  widgets/           combobox, suggestions, autocomplete
  timer/             index.js exports mount(el), the rest as today
  absences/          index.js exports mount(el)
  planning/          index.js exports mount(el), drag.js
  styles/            main.scss (and the partials split from it), timer.scss, absences.scss, planning.scss
```

`main.js` mounts the apps where their element is, like Governance's
circle browser:

```js
const planning = document.querySelector("#planning")
if (planning) {
  import(/* webpackChunkName: "planning" */ "./planning/index.js").then(
    ({ mount }) => mount(planning),
  )
}
```

The extra `{% rspack_assets %}` tags in the three templates go. The
data they read stays in the page (`json_script`, data attributes). Each
lazily loaded chunk brings its CSS, which is loaded before the module runs.

## Steps

1. **Move the files** with `git mv` (no changes to their contents
   except imports), let `rspack.config.js` use the library's defaults,
   and keep the four entries for now (`entry` in the config, the paths
   pointing into `frontend/`). Update `package.json`'s `test` script
   (`frontend/**/*.test.js`) and AGENTS.md. Check that `static/` builds
   the same files and that `yarn test` passes.
2. **Split `main.js`** into modules (htmx-dialogs.md, step 1), now in
   `frontend/`.
3. **One entry:** the apps export `mount(el)`, `main.js` imports them
   lazily, the three templates lose their `{% rspack_assets %}`, the
   config loses `entry` and the extra HTML fragments.
   `lazyCompilation: false` like in Governance and biwak: the dev server's
   lazy compilation requests would end up in Django. Check every app in a
   browser, also with the dev server (`fl dev`).
4. **Smaller bundles (optional):**
   - Preact instead of React through `resolvePreactAsReact()`, like Governance. react-redux 9 (`useSyncExternalStore`) and react-draggable with `nodeRef` (as `timer/movable.js` uses it) work with `preact/compat`. That's about 40 KB less per app (gzipped).
   - No core-js: Governance and biwak set `swcRule.options.env = {}`, because all browsers we support have what the scripts use. Check Workbench's scripts for this first: build with and without it and compare which polyfills drop out.

## State

- Steps 1 to 3 are done (8522b593, e0a152bf, 12096f9d, 816c1133). React
  is a shared chunk of the three apps now; `main` doesn't load any app.
- `workbench/static/workbench/lib/` (favicon, timestamp icons) stays: the
  templates load it with `{% static %}`, Governance and biwak have no
  `STATICFILES_DIRS` either.
- Step 4 is done: Preact through `resolvePreactAsReact()` (React's shared
  chunk of 218 KB became 26 KB), no core-js (`main` 198 KB → 165 KB).
- Open: trying `fl dev` (rspack's dev server with
  `lazyCompilation: false`).

## Not in scope

- Rewriting the timer's redux store or the planning grid.
- Sharing modules between Workbench, Governance and biwak beyond
  `rspack.library.js` (fh-fablib).
