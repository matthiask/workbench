import * as bootstrap from "bootstrap"
import { gettext, on, runOnLoad } from "./utils.js"

// AJAX modals
function dismissModals() {
  for (const el of document.querySelectorAll(".modal, .modal-backdrop")) {
    el.remove()
  }
  document.body.classList.remove("modal-open")
  document.body.removeAttribute("style")
}

function initModal(html) {
  dismissModals()

  const div = document.createElement("div")
  div.innerHTML = html
  const el = div.querySelector(".modal")
  if (el) {
    document.body.append(div)
    const form = div.querySelector("form[method=post]")
    const modal = new bootstrap.Modal(el, {
      backdrop: form ? "static" : true,
      // Forms only close on escape as long as nothing has been changed
      keyboard: !form,
    })
    el.addEventListener("hide.bs.modal", () => {
      div.remove()
    })
    modal.show()

    if (form) {
      const serialize = () => new URLSearchParams(new FormData(form)).toString()
      let initial = null
      let lastEscape = Number.NEGATIVE_INFINITY
      el.addEventListener("keydown", (e) => {
        if (e.key !== "Escape" || e.defaultPrevented) return
        // Pressing escape again shortly after closes changed forms anyway
        const repeated = e.timeStamp - lastEscape < 1500
        lastEscape = e.timeStamp
        if (initial === null || serialize() === initial || repeated) {
          modal.hide()
        } else {
          // The same hint as Bootstrap's for static backdrops
          el.classList.add("modal-static")
          setTimeout(() => el.classList.remove("modal-static"), 300)
        }
      })
      // Widgets may set values while initializing
      setTimeout(() => {
        initial = serialize()
      }, 100)
    }

    setTimeout(() => {
      // Force a focus on first autofocus element
      for (const input of el.querySelectorAll("[autofocus]")) {
        input.focus()
        return
      }

      // Else find first input or select field which isn't a child of a
      // hidden element.
      for (const input of el.querySelectorAll(
        ":is(input, select):not([type=hidden])",
      )) {
        if (!input.closest(".d-none")) {
          input.focus()
          return
        }
      }
    }, 100)
  }

  runOnLoad(div)
}

// Bootstrap focuses the modal and listens for the escape key on it, which
// only works if the modal is focusable
document.addEventListener("show.bs.modal", (e) => {
  if (!e.target.hasAttribute("tabindex")) e.target.tabIndex = -1
})

// The views answer differently to requests made by JavaScript (request.is_ajax())
const AJAX_HEADERS = { "x-requested-with": "XMLHttpRequest" }

window.initModal = initModal
window.openModalFromUrl = (url) => {
  fetch(url, { credentials: "include", headers: AJAX_HEADERS })
    .then((response) => response.text())
    .then((html) => {
      initModal(html)
    })
    .catch((e) => {
      console.error(e)
      alert(gettext("Unable to open the form"))
    })
}

on("click", "[data-ajaxmodal]", (e, el) => {
  e.preventDefault()
  window.openModalFromUrl(el.href)
})

on("submit", ".modal-dialog form", async (e, form) => {
  e.preventDefault()
  const action = form.action
  try {
    if (form.method.toLowerCase() !== "post") {
      const params = new URLSearchParams(new FormData(form))
      const response = await fetch(`${action}?${params}`, {
        headers: AJAX_HEADERS,
      })
      initModal(await response.text())
      return
    }

    // Don't submit twice, but keep the form and its data until the server
    // answered: after network errors it's still there to try again
    if (form.inert) return
    const body = new FormData(form)
    form.inert = true
    form.classList.add("wb-submitting")
    const response = await fetch(action, {
      method: "POST",
      body,
      headers: AJAX_HEADERS,
    })
    // 201 CREATED, 202 ACCEPTED or 204 NO CONTENT
    if ([201, 202, 204].includes(response.status)) {
      document.dispatchEvent(
        new CustomEvent("modalform", {
          detail: {
            status: response.status,
            action,
            objectId: response.headers.get("X-Object-Id"),
          },
        }),
      )
      dismissModals()
      window.location.reload()
    } else if (response.status === 299) {
      dismissModals()
      const { redirect } = await response.json()
      window.location.href = redirect
      const to = new URL(redirect, window.location.href)
      if (to.pathname === window.location.pathname) {
        // Alternative: window.hashchange -> window.location.reload()
        window.location.reload()
      }
    } else if (response.ok) {
      initModal(await response.text())
    } else {
      throw new Error(`${response.status} ${response.statusText}`)
    }
  } catch (err) {
    console.error(err)
    form.inert = false
    form.classList.remove("wb-submitting")
    alert(gettext("Unable to submit the form"))
  }
})
