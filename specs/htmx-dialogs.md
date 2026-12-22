# Dialogs with htmx and a thin JavaScript layer

Replace the hand-written AJAX modals (Bootstrap's `.modal`, `fetch()` with
`X-Requested-With`, special status codes) with a `<dialog>` loaded by htmx,
like Governance (`frontend/modal.js`, `governance/modals.py`). Split
`main.js` (2000 lines) into modules first, and retire `request.is_ajax()`
and the `X-Requested-With` header at the end.

Each step is one or a few commits on `main`, deployable on its own.
`specs/frontend.md` moves the sources into `frontend/` first.

## Today

- `main.js`: `initModal(html)` puts the response into the body, shows it
  with `bootstrap.Modal`, keeps changed forms open on Escape (pressing
  again closes them), focuses the first field, then runs `initWidgets()`
  on the whole document.
- `[data-ajaxmodal]` links (119 in templates, 5 in Python, 12 in the
  planning's and absence calendar's JSX, 2 in tests) and
  `window.openModalFromUrl(url)` (hotkeys, `open-modal.html`, the 404
  fallback of `history_fallback`, `planning/drag.js`, the timer) load a
  modal with `X-Requested-With`.
- The other bundles depend on the modal, too:
  - `timer/actions.js` posts the logbook and break forms itself (`postForm()`, with `X-Requested-With`). It treats 201 as saved, shows other answers with `window.initModal(html)` if they contain a `.modal`, and alerts when the request was redirected (an expired session).
  - `timer/index.js` resets the activity on the `modalform` event (dispatched after saving) and forgets it on Bootstrap's `hide.bs.modal`.
- Templates call `addInlineForm()` from `onclick` attributes, so it stays global.
- Forms in `.modal-dialog` are submitted with `fetch()`. The answers:
  - 201, 202 or 204: success, the page reloads.
  - 299 with `{"redirect": url}`: go there, and reload when only the hash changes. This is used by the project, person and note selection, and by copying offers.
  - 200: the form again, with errors or warnings.
  - 302: the next step in the same modal (choosing a project, then logging hours: `logbook/views.py:create`). `fetch()` follows it. A redirect to the login page (expired session) is followed too, and its page has no `.modal`, so nothing happens.
- `request.is_ajax()` (monkeypatched onto `HttpRequest` in
  `workbench/middleware.py`, 19 uses) decides:
  - success statuses instead of redirects (`generic.py`, several views);
  - `modal.html` instead of a redirect when access is denied (`generic.py`, `accounts/features.py`);
  - modal-only views, which redirect plain requests elsewhere (`get_redirect_url()` of logged hours and costs, services, absences, invoice services; `select` views). Opening their URL directly therefore doesn't show the form. (Removed since, they show in the page layout.)
- Templates:
  - `modalform.html` (16 forms and `modal_confirm_delete.html` extend it);
  - `modal.html` (14 extend it: `history_modal.html`, the detail views of logged hours and costs, breaks, absences, holidays and planning, four report modals);
  - `generic/select_object.html`, with markup of its own.
  - Inline Bootstrap modals (`data-bs-toggle="modal"`, 7 triggers, 14 `data-bs-dismiss`) are in `reporting/squeeze.html`, `reporting/logging.html` and `awt/year_detail.html`.
- Tests send `HTTP_X_REQUESTED_WITH`/`x-requested-with` 278 times in 20
  files and check the status codes.

## Step 1: Split `main.js` into modules

No change in behaviour. Modules in `frontend/` (after step 1 of
`specs/frontend.md`, which moves the sources there), imported by
`main.js`, like Governance's `frontend/`:

| Module | Contents (lines of today's `main.js`) |
|---|---|
| `utils.js` | `$`/`_sel`, `on()`, `setValue()`, `isoDate()`, `debounce()`, `gettext`, `doSubmit()` |
| `theme.js` | dark mode (13–107) |
| `modal.js` | AJAX modals (186–341), replaced in step 3 |
| `forms.js` | the double submit guard, autosubmit, range and check-all checkboxes, checked totals, textareas, number fields (120–165, 342–400, 673–694, parts of `initWidgets`) |
| `shortcuts.js` | hotkeys, restoring searches (401–512) |
| `percentages.js` | percentage inputs (604–653) |
| `absences.js` | suggested days, hours button (513–578) |
| `logbook.js` | cost multiplier, currency conversion, new service, service progress bars (579–603, 835–869, part of `initWidgets`) |
| `offers.js`, `invoices.js` | offer totals, invoice services and totals (695–819, offer part of `initWidgets`) |
| `widgets/combobox.js`, `widgets/suggestions.js`, `widgets/autocomplete.js` | with `keepInViewport()` (1366–1748) |
| `formsets.js` | sortable formsets, `addInlineForm` (1266–1365, stays `window.addInlineForm`) |
| `sortable.js` | sortable lists and tables, SortableJS as a chunk of its own, loaded only where used (1749–1898) |
| `ui.js` | show more, speed dial, pins, clear, foldable and clamped descriptions, service actions menu (870–952, 1942–2006) |
| `celebration.js` | (1899–1941) |

`initWidgets()` becomes a registry: modules register `onLoad((root) => …)`
which runs on `DOMContentLoaded` for the document and later for each
loaded dialog, with `root.querySelectorAll()` instead of
`document.querySelectorAll()`. Step 3 needs this so that a dialog's
widgets don't initialize those of the page again.

`window.initModal` and `window.openModalFromUrl` stay as they are: the
timer and the planning use them. Step 1 only touches `main.js` and its new
modules, not `timer/`, `planning/` or `absences/`.

Pure helpers (offer and invoice totals, rounding to 5 cents, percentages)
move into functions with `node --test` tests like `weeks.test.js`. Check
everything else in a browser (AGENTS.md, Screenshots): the logbook forms,
offers, invoices, absences, comboboxes, autocompletes, sorting, hotkeys.

## Step 2: Mark modal requests on the server

Add `workbench/tools/modals.py` with `is_modal(request)`: `HX-Modal: true`
(sent by step 3) or `X-Requested-With` (sent by today's `main.js` and the
tests). Replace the 19 `request.is_ajax()` calls with it and keep the
monkeypatch as an alias for now. No change in behaviour.

Success answers get helpers instead of bare status codes, still with the
status codes the tests check:

- `modal_saved(request, status)`: today's 201/202/204, plus `HX-Refresh: true`;
- `modal_redirect(url)`: today's 299 JSON, plus `HX-Redirect`.

A middleware answers redirects of modal requests to the login page with
`HX-Redirect`, so that an expired session loads the login page instead of
showing it in the dialog (htmx follows redirects like `fetch()`); its
`next` is the page behind the dialog (`HX-Current-URL`, same host only).
Other redirects stay as they are.

## Step 3: htmx and `<dialog>`

- **Dependency:** add `htmx.org` 4 to `package.json`, as in Governance (it does nothing on pages without `hx-` attributes).
- **`modal.js`:** take Governance's version and adapt it:
  - `a[data-modal]` loads into one `<dialog id="modal">` with `HX-Modal: true`; modifier keys open the link normally.
  - It shows the dialog after the swap and focuses the first field.
  - Escape on a changed form shakes the dialog, pressing again closes it (the `cancel` event, as today).
  - It runs the `onLoad` registry for the dialog.
  - It keeps an API for the other bundles: `window.openModal(url)` (hotkeys, `open-modal.html`, `planning/drag.js`, the timer) and `window.showModal(html)` (the timer's answers). The dialog dispatches `modal:saved` and `modal:closed` on the document, replacing `modalform` and `hide.bs.modal` for the timer.
  - `HX-Redirect` to the current page with another hash only changes the hash. Like today, `modal.js` reloads in that case: compare with the current URL before htmx follows the header.
  - Error answers (4xx, 5xx) and network errors alert and keep the form, like today. Governance navigates to the form's page instead, which doesn't work here: many forms only exist in a modal.
- **Links:** rename `data-ajaxmodal` to `data-modal` (119 in templates, 5 in Python, 12 in JSX, 2 in tests), mechanically, in one commit.
- **The timer and the planning:** switch them to `openModal()`, `showModal()` and the new events. `postForm()` sends `HX-Modal` and checks for `.wb-modal-content` (or whatever marks a dialog's content) instead of `.modal`.
- **Templates:**
  - `modal.html` and `modalform.html` lose `.modal`/`.modal-dialog`/`.modal-content`. They keep a header with `id="modal-title"`, body and footer, so the 31 templates extending them need no changes. `generic/select_object.html` is converted by hand.
  - `data-bs-dismiss="modal"` becomes `data-modal-close`.
  - Forms get `hx-post` (`hx-get` for GET forms), `hx-target="#modal"` and `hx-headers='{"HX-Modal": "true"}'`, like Governance's `generic/object_form.html`.
  - Sizes (`modal-xl`) become a class on the dialog, set from the content.
- **Answers:**
  - `HX-Refresh` reloads the page after saving, as today.
  - `HX-Redirect` replaces the 299 JSON.
  - The 302 of `logbook/views.py:create` stays inside the dialog (htmx follows it with `fetch()`). So, unlike Governance, a middleware must **not** turn every redirect into `HX-Redirect`.
  - Denied access keeps rendering `modal.html` with the message.
- **Double submit:** htmx's own request synchronization (`hx-sync`) and `hx-disable`; style its `htmx-request` class like `wb-submitting`. Check that the page-wide guard in `forms.js` (it marks full page forms as submitted) leaves htmx's forms alone: today it skips events whose default was prevented.
- **CSS:** `.wb-modal` styles from Governance (`frontend/styles/main.css`), adapted to `main.scss`, light and dark.
- **Inline modals:** the inline Bootstrap modals in squeeze, logging and the year view become `<dialog>` elements opened with `commandfor`/`command="show-modal"` (no JavaScript).
- **Bootstrap:** `bootstrap.Modal` is gone; dropdowns and tooltips stay.

Check in a browser:
- every kind of dialog: create, update, delete with a confirmation form, warnings with ignore, choosing a project and logging hours, the history with its related links, the selection dialogs with their redirect;
- the 404 fallback opening a history;
- the timer: logging hours and breaks directly, with warnings, after saving and after closing the dialog;
- the planning: dragging over weeks opens the batch form, the links in the grid;
- an expired session (delete the session cookie, then open and submit a dialog);
- autocompletes and comboboxes inside the dialog (top layer, `keepInViewport()`);
- Escape on changed forms.

Consider a few Playwright tests for these flows, like Governance's
`test_modals`.

## Step 4: Retire `is_ajax` and `X-Requested-With`

- **Server:** `is_modal()` only accepts `HX-Modal`; remove the monkeypatch from `middleware.py`.
- **Tests:** the 278 test uses (and the timer's `postForm()`) send `HX-Modal: true` through a helper (e.g. `self.client.get(url, **MODAL)` / `headers=MODAL`). It's a mechanical replacement.
- **Status codes:** the special status codes go: `modal_saved()` answers 200
  with `HX-Refresh`, `modal_redirect()` 200 with `HX-Redirect`. The tests check
  the headers instead (decided). The timer treats `HX-Refresh` as saved
  instead of 201, without reloading. `create_timestamp`'s JSON answer (201
  or 400) isn't a modal answer and stays.
- **Docs:** update AGENTS.md (web interface: dialogs, `data-modal`, `is_modal()`).

## State

- Step 1 (e0a152bf, 12096f9d), step 2 (ee092a2f, cf84d0c8) and step 3 are
  done.
- Step 4 is done: `is_modal()` only accepts `HX-Modal`, `is_ajax` and
  `X-Requested-With` are gone, `modal_saved()` and `modal_redirect()` answer
  200 with `HX-Refresh` / `HX-Redirect`, the timer sends `HX-Modal`.
- Dialogs opened in their own tab (modifier keys, middle click, links from
  the API or `wb`) are shown in the page layout (`modal_page_middleware()`,
  `modal_page.html`; decided 2026-12-10): answers starting with
  `.modal-dialog` are wrapped, `HX-Redirect` and `HX-Refresh` of requests
  without `HX-Modal` become redirects (to the URL, or back to the dialog's
  page). Their close buttons are hidden.
- Updating an object shown on the page behind the dialog (its URL has a
  hash, e.g. `#service123`, and `HX-Current-URL` is its page) answers with
  `HX-Redirect` to the current page with the object's hash
  (`modal_saved_object()`): the page reloads at the saved object instead of
  highlighting the one from the previous hash. `modal.js` reloads redirects
  to the same path.

## Verified

Against the code and htmx 4.0.1 (Governance's `node_modules`), 2026-12-10:

- htmx 4 handles `HX-Refresh`, `HX-Redirect` and `HX-Location` before
  swapping. It sends `HX-Request`, `HX-Target` and `HX-Current-URL`, and
  follows redirects (`fetch()`'s default). It doesn't swap 204 or 304
  answers, and it signals 4xx and 5xx answers with `htmx:response:error`.
- `hx-sync` and `hx-disable` exist; `htmx-request` is the class set
  while a request runs.
- The counts above come from `grep` before the switch (historic): 19 `is_ajax()` calls outside tests,
  138 `data-ajaxmodal`, 278 test uses of `X-Requested-With` in 20 files.

## Decisions

- The success status codes (201/202/204, 299) are removed in step 4.
- htmx is loaded on every page, like in Governance.
