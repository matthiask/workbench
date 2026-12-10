import * as bootstrap from "bootstrap"
import "@fontsource-variable/inter"
import "./styles/main.scss"

// Dark mode as early as possible
import "./theme.js"

import "./forms.js"
import "./modal.js"
import "./shortcuts.js"
import "./absence-form.js"
import "./percentages.js"
import "./invoices.js"
import "./logbook.js"
import "./ui.js"
import "./formsets.js"
import "./widgets/combobox.js"
import "./widgets/suggestions.js"
import "./widgets/autocomplete.js"
import "./offers.js"
import "./sortable.js"
import "./celebration.js"
import { runOnLoad } from "./utils.js"

// The other bundles (timer, planning) use window.initModal and
// window.openModalFromUrl, see modal.js; window.addInlineForm is called by
// templates, see formsets.js.
window.bootstrap = bootstrap

// Widgets of the page, those of dialogs and added forms are initialized
// when they appear (modal.js, formsets.js)
document.addEventListener("DOMContentLoaded", () => runOnLoad(document))

// The apps are chunks of their own (with their CSS) loaded on their pages.
// The script is deferred, the page is parsed already.
const timer = document.querySelector('[data-app="timer"]')
if (timer) {
  import(/* webpackChunkName: "timer" */ "./timer/index.js").then(({ mount }) =>
    mount(timer),
  )
}

const planning = document.querySelector("#planning-root")
if (planning) {
  import(/* webpackChunkName: "planning" */ "./planning/index.js").then(
    ({ mount }) => mount(planning),
  )
}

const absences = document.querySelector("#absences-root")
if (absences) {
  import(/* webpackChunkName: "absences" */ "./absences/index.js").then(
    ({ mount }) => mount(absences),
  )
}
