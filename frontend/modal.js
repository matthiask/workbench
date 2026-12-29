// Dialogs (specs/htmx-dialogs.md): links with data-modal load their content
// with htmx into one <dialog id="modal">, forms in it are submitted with htmx
// too. The views answer with the content again (errors, warnings, the next
// step), or with HX-Refresh (saved, the page reloads) or HX-Redirect
// (workbench/tools/modals.py). The <dialog> takes the place of Bootstrap's
// .modal element, the content keeps .modal-dialog, .modal-content etc.
//
// The timer and the planning use window.openModal(url) and
// window.showModal(html); the timer listens to modal:saved and modal:closed.
import htmx from "htmx.org"
import { gettext, on, runOnLoad } from "./utils.js"

const HEADERS = { "HX-Modal": "true" }

let dialog = null
let initial = null
// The action of the form which has been submitted
let submitted = null
// The field to return to when submitting failed
let focused = null
let lastEscape = Number.NEGATIVE_INFINITY

const postForm = () => dialog.querySelector("form[method=post]")
const serialize = () => {
  const form = postForm()
  return form ? new URLSearchParams(new FormData(form)).toString() : null
}
const changed = () => initial !== null && serialize() !== initial

// The same hint as Bootstrap's for static backdrops
function keep() {
  dialog.classList.add("modal-static")
  setTimeout(() => dialog.classList.remove("modal-static"), 300)
}

function getDialog() {
  if (dialog) return dialog
  dialog = document.createElement("dialog")
  dialog.id = "modal"
  dialog.className = "modal wb-modal"
  dialog.setAttribute("aria-labelledby", "modal-title")
  document.body.append(dialog)

  dialog.addEventListener("close", () => {
    dialog.replaceChildren()
    initial = null
    submitted = null
    document.dispatchEvent(new CustomEvent("modal:closed"))
  })
  // Not while waiting for the answer, the form may come back
  dialog.addEventListener("cancel", (e) => {
    if (dialog.querySelector("form.wb-submitting")) e.preventDefault()
  })
  // Forms only close on escape as long as nothing has been changed, pressing
  // escape again shortly after closes changed forms anyway. Comboboxes and
  // autocompletes prevent the default when they close their menu.
  dialog.addEventListener("keydown", (e) => {
    if (e.key !== "Escape" || e.defaultPrevented) return
    const repeated = e.timeStamp - lastEscape < 1500
    lastEscape = e.timeStamp
    if (changed() && !repeated) {
      e.preventDefault()
      keep()
    }
  })
  return dialog
}

function focusFirstField() {
  const autofocus = dialog.querySelector("[autofocus]")
  if (autofocus) {
    autofocus.focus()
    return
  }
  for (const input of dialog.querySelectorAll(
    ":is(input, select):not([type=hidden])",
  )) {
    if (!input.closest(".d-none")) {
      input.focus()
      return
    }
  }
}

// New content: show the dialog, initialize the widgets. Forms which come back
// with errors or warnings aren't saved, what has been entered still counts as
// changed.
function loaded({ unsaved = false } = {}) {
  if (!dialog.open) dialog.showModal()
  runOnLoad(dialog)
  // Widgets may set values while initializing
  setTimeout(() => {
    focusFirstField()
    initial = unsaved && postForm() ? "" : serialize()
  }, 100)
}

// Shortcuts don't replace a dialog with unsaved changes
export function openModalUnlessChanged(url) {
  if (dialog?.open && changed()) keep()
  else openModal(url)
}

let opening = false

async function load(url) {
  opening = true
  document.documentElement.classList.add("wb-opening")
  try {
    await htmx.ajax("GET", url, {
      target: getDialog(),
      swap: "innerHTML",
      headers: HEADERS,
    })
  } finally {
    opening = false
    document.documentElement.classList.remove("wb-opening")
  }
}

// Returns whether the dialog is being opened. Impatient clicks are ignored
// while one is loading: the second answer would replace the dialog and what
// has been entered in the meantime.
export function openModal(url) {
  if (opening) return false
  load(url)
  return true
}

// Content fetched elsewhere, e.g. the timer's answers with errors
export function showModal(html) {
  getDialog().innerHTML = html
  htmx.process(dialog)
  loaded()
}

window.openModal = openModal
window.showModal = showModal

on("click", "[data-modal]", (e, el) => {
  // Modifier keys open the link normally, the server shows the dialog as a
  // page (modal_page_middleware)
  if (e.ctrlKey || e.metaKey || e.shiftKey || e.altKey) return
  e.preventDefault()
  openModal(el.href)
})

// Forms in the dialog, also those without hx- attributes. Registered on the
// document, so that it runs before the double submit guard on the window
// (forms.js), which leaves prevented submissions alone.
document.addEventListener("submit", (e) => {
  const form = e.target
  if (!dialog?.contains(form) || e.defaultPrevented) return
  e.preventDefault()
  // Don't submit twice, but keep the form and its data until the server
  // answered: after errors it's still there to try again
  if (form.inert) return
  const method = e.submitter?.getAttribute("formmethod") || form.method
  const action = e.submitter?.hasAttribute("formaction")
    ? e.submitter.formAction
    : form.action
  submitted = method.toLowerCase() === "post" ? action : null
  focused = document.activeElement
  form.inert = true
  form.classList.add("wb-submitting")
  htmx.ajax(method, action, {
    source: form,
    event: e,
    target: dialog,
    swap: "innerHTML",
    headers: HEADERS,
  })
})

const isModal = (e) => dialog && e.detail.ctx?.target === dialog

document.addEventListener("htmx:after:swap", (e) => {
  if (!isModal(e)) return
  // The same form again, not the next step (e.g. after choosing a project)
  loaded({ unsaved: !!submitted && postForm()?.action === submitted })
  submitted = null
})

document.addEventListener("htmx:before:response", (e) => {
  if (!isModal(e)) return
  const { ctx } = e.detail
  // Saved (HX-Refresh); HX-Redirect (going elsewhere, or to the login page
  // after an expired session) isn't an event
  if (ctx.hx.refresh === "true") {
    document.dispatchEvent(
      new CustomEvent("modal:saved", {
        detail: {
          status: ctx.response.status,
          action: ctx.request.action,
          objectId: ctx.response.headers.get("X-Object-Id"),
        },
      }),
    )
  }
  // Going to the current page with another hash only changes the hash
  if (ctx.hx.redirect) {
    const to = new URL(ctx.hx.redirect, window.location.href)
    if (to.pathname === window.location.pathname) {
      e.preventDefault()
      window.location.href = to.href
      window.location.reload()
    }
  }
})

function failed(e) {
  submitted = null
  const form = dialog.querySelector("form.wb-submitting")
  if (form) {
    form.inert = false
    form.classList.remove("wb-submitting")
    // Inert forms lose the focus, and the dialog wouldn't notice escape
    if (form.contains(focused)) focused.focus()
  }
  alert(
    form
      ? gettext("Unable to submit the form")
      : gettext("Unable to open the form"),
  )
  console.error(e.detail.error || e.detail.ctx?.response?.status)
}

// Parts which load their content on their own (hx-get), in the dialog or, in
// its own tab, in the page
const modalPart = (e) => {
  const target = e.detail.ctx?.target
  return target?.matches?.("[hx-get]") ? target : null
}
function partFailed(e, part) {
  part.textContent = gettext("Unable to load the content")
  console.error(e.detail.error || e.detail.ctx.response?.status)
}

// Errors (no permission, a server error) keep what's in the dialog: many
// forms only exist in a dialog
document.addEventListener("htmx:after:request", (e) => {
  if (!(e.detail.ctx?.response?.status >= 400)) return
  const part = modalPart(e)
  if (!part && !isModal(e)) return
  e.preventDefault()
  if (part) partFailed(e, part)
  else failed(e)
})
document.addEventListener("htmx:error", (e) => {
  const part = modalPart(e)
  if (part) partFailed(e, part)
  else if (isModal(e)) failed(e)
})

// All dialogs (also those in the page, opened with data-modal-show): close
// buttons, and clicks on the backdrop (outside .modal-dialog), except for
// forms in the dialog, which keep their data
on("click", "[data-modal-close]", (_e, el) => {
  el.closest("dialog")?.close()
})
on("click", "[data-modal-show]", (e, el) => {
  e.preventDefault()
  document.getElementById(el.dataset.modalShow)?.showModal()
})
// Links which are buttons react to the space key too
on("keydown", 'a[role="button"][data-modal-show]', (e, el) => {
  if (e.key !== " ") return
  e.preventDefault()
  el.click()
})
let pressed = null
document.addEventListener("mousedown", (e) => {
  pressed = e.target
})
document.addEventListener("click", (e) => {
  const target = e.target
  if (
    target instanceof HTMLDialogElement &&
    target.classList.contains("wb-modal") &&
    pressed === target &&
    !(target === dialog && postForm())
  ) {
    target.close()
  }
})
