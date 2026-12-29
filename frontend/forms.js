// Before the session check below: it stops the submission, afterwards the text of
// a searching autocomplete would be forgotten and the previous object saved
import "./widgets/autocomplete.js"
import {
  $,
  debounce,
  doSubmit,
  findAll,
  gettext,
  on,
  onLoad,
  setValue,
} from "./utils.js"
import { initWeeksWidgets } from "./weeks.js"

// Shift-click on a checkbox of a list sets all checkboxes between it and the
// previously clicked one to its state
let lastRangeCheckbox = null
on("mousedown", "[data-range-select] .form-check", (e) => {
  // Shift-clicking the label would select its text otherwise
  if (e.shiftKey) e.preventDefault()
})
on("click", '[data-range-select] input[type="checkbox"]', (e, el) => {
  const boxes = [
    ...el
      .closest("[data-range-select]")
      .querySelectorAll('input[type="checkbox"]:not(:disabled)'),
  ]
  const last = boxes.indexOf(lastRangeCheckbox)
  if (e.shiftKey && last !== -1) {
    const current = boxes.indexOf(el)
    for (const box of boxes.slice(
      Math.min(last, current),
      Math.max(last, current) + 1,
    )) {
      box.checked = el.checked
    }
  }
  lastRangeCheckbox = el
})

// Number and total amount of the checked checkboxes with a data-amount
document.addEventListener("DOMContentLoaded", () => {
  for (const el of document.querySelectorAll("[data-selection-total]")) {
    const form = el.closest("form")
    const unit = el.dataset.unit
    const update = () => {
      const checked = form.querySelectorAll("input[data-amount]:checked")
      let sum = 0
      for (const box of checked) sum += Number.parseFloat(box.dataset.amount)
      const [int, frac] = sum.toFixed(unit === "h" ? 1 : 2).split(".")
      el.querySelector("[data-selection-count]").textContent = checked.length
      el.querySelector("[data-selection-amount]").textContent =
        `${int.replace(/\B(?=(\d{3})+$)/g, "’")}.${frac}${unit}`
    }
    update()
    form.addEventListener("change", update)
  }
})

on("click", "[data-field-value]", (e, el) => {
  e.preventDefault()
  // The field of the help text, or the one named by data-field-target
  const fields = el.dataset.fieldTarget
    ? document.querySelectorAll(el.dataset.fieldTarget)
    : el.closest(".form-group").querySelectorAll("input, textarea, select")
  for (const field of fields) {
    // Percentage inputs in help texts follow the field
    if (field.closest(".wb-percentage")) continue
    setValue(field, el.dataset.fieldValue, { change: true })
  }
})

on("click", "[data-set-period]", (e, el) => {
  e.preventDefault()
  const value = el.dataset.setPeriod.split(":")
  // An empty start keeps the current one, e.g. for "until today"
  if (value[0]) setValue($("#id_date_from"), value[0])
  setValue($("#id_date_until"), value[1], { change: true })
})

on("click", "[data-select-receivers]", (e, el) => {
  e.preventDefault()
  const arr = el.dataset.selectReceivers.split(",")
  for (const input of el
    .closest(".widget--checkboxselectmultiple")
    .querySelectorAll("input")) {
    input.checked = arr.includes(input.value)
  }
})

// Checkboxes changing all checkboxes of their table section (or form) at
// once, and links selecting the radio buttons with their value, e.g. the
// services of an offer when creating invoices
on("change", "[data-check-all]", (_e, el) => {
  for (const input of (
    el.closest("tbody, table") || el.closest("form")
  ).querySelectorAll(el.dataset.checkAll)) {
    if (!input.closest("[hidden]")) input.checked = el.checked
  }
})

on("click", "[data-select-all]", (e, el) => {
  e.preventDefault()
  for (const input of (
    el.closest("tbody, table") || el.closest("form")
  ).querySelectorAll(`input[type=radio][value="${el.dataset.selectAll}"]`)) {
    if (input.closest("[hidden]")) continue
    input.checked = true
    input.dispatchEvent(new Event("change", { bubbles: true }))
  }
})

// Saving with an expired session leads to the login page and everything which
// has been entered is lost: check it first if the page has been open for a
// while. Runs before all other handlers, also those of dialogs.
const loadedAt = Date.now()
const CHECK_SESSION_AFTER = 10 * 60 * 1000

async function isSignedIn() {
  try {
    const response = await fetch("/api/me/", { cache: "no-store" })
    return response.status !== 401
  } catch {
    // Offline: submitting reports it
    return true
  }
}

function currentToken(form) {
  // Signing in again in another tab changes the token
  const token = document.cookie.match(/\bcsrftoken=([^;]+)/)?.[1]
  const field = form.querySelector("input[name=csrfmiddlewaretoken]")
  if (token && field) field.value = token
}

// With a link instead of opening the tab: browsers only allow that for a few
// seconds after a click
function askToSignIn() {
  const dialog = document.createElement("dialog")
  dialog.className = "modal wb-modal"
  dialog.innerHTML = `<div class="modal-dialog"><div class="modal-content">
    <div class="modal-body"></div>
    <div class="modal-footer">
      <button type="button" class="btn btn-quiet" data-modal-close></button>
      <a class="btn btn-primary" href="/accounts/login/" target="_blank"></a>
    </div>
  </div></div>`
  dialog.querySelector(".modal-body").textContent = gettext(
    "You have been signed out, nothing has been saved yet. Sign in again in a new tab, then come back and save again.",
  )
  dialog.querySelector("button").textContent = gettext("Cancel")
  const link = dialog.querySelector("a")
  link.textContent = gettext("Sign in")
  link.addEventListener("click", () => setTimeout(() => dialog.close()))
  dialog.addEventListener("close", () => dialog.remove())
  document.body.append(dialog)
  dialog.showModal()
  link.focus()
}

window.addEventListener(
  "submit",
  async (e) => {
    const form = e.target
    if (!(form instanceof HTMLFormElement) || form.method !== "post") return
    // The login page is shown without the navigation
    if (!document.querySelector(".wb-navbar")) return
    if (form.dataset.sessionChecked !== undefined) {
      delete form.dataset.sessionChecked
      return
    }
    if (Date.now() - loadedAt < CHECK_SESSION_AFTER) return
    e.preventDefault()
    e.stopImmediatePropagation()
    if (form.dataset.checkingSession !== undefined) return
    form.dataset.checkingSession = ""
    const { submitter } = e
    const signedIn = await isSignedIn()
    delete form.dataset.checkingSession
    if (signedIn) {
      currentToken(form)
      form.dataset.sessionChecked = ""
      form.requestSubmit(submitter)
      // Invalid fields keep it from being submitted
      delete form.dataset.sessionChecked
    } else {
      askToSignIn()
    }
  },
  true,
)

// Don't submit full page forms twice (double clicks, impatience): a second
// submission cancels the first navigation but not its request, e.g. a fixed
// amount invoice would be created twice. The form stays inert until the page
// unloads. Registered on the window so that it runs after all other handlers
// and leaves alone what they handle themselves (modal forms, confirmations).
// Forms which don't leave the page (a new tab, a download) stay usable.
window.addEventListener("submit", (e) => {
  const form = e.target
  if (!(form instanceof HTMLFormElement)) return
  if (form.dataset.submitted !== undefined) {
    e.preventDefault()
    return
  }
  if (e.defaultPrevented || "download" in form.dataset) return
  const method = e.submitter?.getAttribute("formmethod") || form.method
  const target = e.submitter?.getAttribute("formtarget") || form.target
  if (method.toLowerCase() !== "post" || (target && target !== "_self")) return
  form.dataset.submitted = ""
  form.inert = true
  form.classList.add("wb-submitting")
})
// Going back restores the page from the bfcache, including the inert form
window.addEventListener("pageshow", (e) => {
  if (!e.persisted) return
  for (const form of document.querySelectorAll("form[data-submitted]")) {
    delete form.dataset.submitted
    form.inert = false
    form.classList.remove("wb-submitting")
  }
})

// Going back shows the page as it was left, with the filter chosen last: show
// the one which is applied. Browsers restore fields without the bfcache too.
window.addEventListener("pageshow", (e) => {
  const [navigation] = performance.getEntriesByType("navigation")
  if (!e.persisted && navigation?.type !== "back_forward") return
  for (const form of document.querySelectorAll("form[data-autosubmit]")) {
    if (form.method === "get") form.reset()
  }
})

// Autosubmit forms
function autosubmit(_e, el) {
  const form = el.form
  if (form.method !== "get") {
    doSubmit(form)
    return
  }

  const fd = new FormData(form)
  let params = new URLSearchParams()
  for (const part of fd) {
    if (part[1]) params.append(part[0], part[1])
  }
  params.sort()
  params = params.toString()
  window.location.href = params ? `?${params}` : "."
}
on(
  "change",
  "form[data-autosubmit] select, form[data-autosubmit] input:not([type=date])",
  autosubmit,
)
on(
  "change",
  "form[data-autosubmit] input[type=date]",
  debounce(autosubmit, 1000),
)

on("click", "[data-clear]", (_e, el) => {
  const scope = el.closest("form") || document
  for (const field of scope.querySelectorAll(el.dataset.clear)) {
    setValue(field, "", { change: true })
  }
})

onLoad((root) => {
  initWeeksWidgets(root)

  for (const el of findAll(root, "[data-autofill]:not(.initialized)")) {
    el.classList.add("initialized")
    const data = JSON.parse(el.dataset.autofill)
    el.querySelector("select")?.addEventListener("change", (e) => {
      for (const [key, value] of Object.entries(data[e.target.value] || {})) {
        for (const field of el.querySelectorAll(`[name$='${key}']`)) {
          setValue(field, value ?? "")
        }
      }
    })
  }

  // Textareas grow with their content; CSS does it where field-sizing is
  // supported (see main.scss)
  if (!CSS.supports("field-sizing", "content")) {
    for (const el of root.querySelectorAll(
      "textarea:not(.wb-no-autogrow, .initialized)",
    )) {
      el.classList.add("initialized")
      const resize = () => {
        el.style.height = "auto"
        el.style.height = `${el.scrollHeight + el.offsetHeight - el.clientHeight}px`
      }
      resize()
      el.addEventListener("input", resize)
    }
  }

  // Some browsers when set to some languages do not accept decimal values with
  // the point but require a comma (which is annoying). Make all number fields
  // use the en-US locale to work around this misbehavior.
  for (const el of root.querySelectorAll('input[type="number"]')) {
    el.setAttribute("lang", "en-US")
  }
})
