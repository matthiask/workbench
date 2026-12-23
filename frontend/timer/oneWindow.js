import { createIdentifier } from "./utils.js"

const STORAGE_KEY = "one-window"

export function initOneWindow() {
  const ident = createIdentifier()
  localStorage.setItem(STORAGE_KEY, ident)

  // Going back to a timer kept by the browser: it's outdated, and learns only
  // now that there has been another one
  window.addEventListener("pageshow", (e) => {
    if (e.persisted) window.location.reload()
  })
  window.addEventListener("storage", (e) => {
    if (e.key === STORAGE_KEY) {
      // biome-ignore lint/correctness/noSelfAssign: Remove all behaviors
      document.body.innerHTML = document.body.innerHTML
      document.querySelector('div[role="main"]').classList.add("deactivated")
    }
  })
}
