import * as bootstrap from "bootstrap"
import { $, on, onLoad } from "./utils.js"

on("click", "[data-pin]", (_e, el) => {
  const url = el.dataset.pin
  const body = new FormData()
  if (el.dataset.pinned !== "true") body.append("pinned", "pinned")
  fetch(url, {
    method: "POST",
    headers: { "X-CSRFToken": document.cookie.match(/\bcsrftoken=([^;]+)/)[1] },
    body,
  })
    .then((r) => r.json())
    .then((data) => {
      el.dataset.pinned = data.pinned
      el.setAttribute("aria-pressed", data.pinned)
    })
})

// The services of a project share one menu (#service-actions), filled in for
// the service when opening it
on("show.bs.dropdown", "[data-service-actions]", (_e, button) => {
  const menu = button.nextElementSibling
  if (menu.childElementCount) return
  const template = $("#service-actions")
  const placeholder = template.dataset.placeholder
  const pk = button.dataset.serviceActions
  menu.append(template.content.cloneNode(true))
  for (const el of menu.querySelectorAll("[data-if-logging-allowed]")) {
    if (!("loggingAllowed" in button.dataset)) el.remove()
  }
  for (const el of menu.querySelectorAll("[data-if-without-rate]")) {
    if ("withoutRate" in button.dataset) el.replaceWith(...el.childNodes)
    else el.remove()
  }
  for (const link of menu.querySelectorAll("a[href]")) {
    link.href = link.getAttribute("href").replaceAll(placeholder, pk)
  }
  for (const form of menu.querySelectorAll("form[action]")) {
    form.action = form.getAttribute("action").replaceAll(placeholder, pk)
  }
})

// Long lists show the other entries on request (_show_more.html)
on("click", "[data-show-more]", (_e, el) => {
  const toggle = el.closest(".wb-show-more")
  let row = toggle.nextElementSibling
  while (row?.classList.contains("wb-more")) {
    row.hidden = false
    row = row.nextElementSibling
  }
  toggle.remove()
})

// The quick actions in the bottom left corner open on click too (touch)
function setSpeedDial(dial, open) {
  dial.classList.toggle("is-open", open)
  dial
    .querySelector(".wb-speed-dial-toggle")
    .setAttribute("aria-expanded", open ? "true" : "false")
}
on("click", ".wb-speed-dial-toggle", (_e, el) => {
  const dial = el.closest("[data-speed-dial]")
  setSpeedDial(dial, !dial.classList.contains("is-open"))
})
document.addEventListener("click", (e) => {
  const dial = $("[data-speed-dial].is-open")
  if (
    dial &&
    (!dial.contains(e.target) || e.target.closest(".wb-speed-dial-action"))
  ) {
    setSpeedDial(dial, false)
  }
})
document.addEventListener("keydown", (e) => {
  const dial = $("[data-speed-dial].is-open")
  if (dial && e.key === "Escape") setSpeedDial(dial, false)
})

// Collapsed offers and the rest of long descriptions are hidden with
// hidden="until-found" (data-foldable) so that the browser's search finds
// them. The button expands or collapses everything in an offer.
function updateExpandButton(offer) {
  const button = offer?.querySelector("[data-expand-offer]")
  if (!button) return

  const foldables = offer.querySelectorAll("[data-foldable]")
  const expanded = ![...foldables].some((el) => el.hidden)
  button.hidden = !foldables.length
  button.dataset.titleCollapsed ??= button.title
  button.title = expanded
    ? button.dataset.titleExpanded
    : button.dataset.titleCollapsed
  button.setAttribute("aria-expanded", expanded ? "true" : "false")
}

// Clamped descriptions expand when clicked
document.addEventListener("click", (e) => {
  const rest = e.target.closest("[data-clamp]")?.querySelector(".wb-clamp-rest")
  if (rest && !e.target.closest("a")) {
    rest.hidden = false
    updateExpandButton(rest.closest(".wb-offer"))
  }
})

// A match in a collapsed offer expands its description and services
document.addEventListener(
  "beforematch",
  (e) => {
    const offer = e.target.closest(".wb-offer")
    if (offer && !e.target.matches(".wb-clamp-rest")) {
      for (const el of offer.querySelectorAll(
        ":scope > [data-foldable]:not(.wb-clamp-rest)",
      )) {
        el.hidden = false
      }
    }
    // The browser reveals the target after the event
    setTimeout(() => updateExpandButton(offer))
  },
  true,
)

document.addEventListener("click", (e) => {
  const button = e.target.closest("[data-expand-offer]")
  if (!button) return

  const offer = button.closest(".wb-offer")
  const expand = button.getAttribute("aria-expanded") !== "true"
  for (const el of offer.querySelectorAll("[data-foldable]")) {
    if (expand) {
      el.hidden = false
    } else {
      el.setAttribute("hidden", "until-found")
    }
  }
  updateExpandButton(offer)
})

document.addEventListener("DOMContentLoaded", () => {
  for (const offer of document.querySelectorAll(".wb-offer")) {
    updateExpandButton(offer)
  }
})

onLoad((root) => {
  for (const el of root.querySelectorAll('[data-bs-toggle="tooltip"]')) {
    // Dialogs are above everything in the body
    bootstrap.Tooltip.getOrCreateInstance(el, {
      container: el.closest("dialog") || document.body,
    })
  }
})
