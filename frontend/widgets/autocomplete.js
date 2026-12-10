import { onLoad } from "../utils.js"
import { keepInViewport } from "./menu.js"

// Search field filling a hidden input with the ID of the chosen result, see
// Autocomplete in workbench/tools/forms.py
function initAutocomplete(el) {
  const input = document.getElementById(el.dataset.autocompleteId)
  const menu = document.createElement("div")
  menu.className = "dropdown-menu wb-autocomplete"
  el.after(menu)

  let results = []
  let active = null
  let timeout = null
  let request = 0

  const close = () => {
    menu.classList.remove("show")
    active = null
  }

  const highlight = (index) => {
    active = index
    menu.querySelectorAll(".dropdown-item").forEach((item, i) => {
      item.classList.toggle("active", i === active)
      if (i === active) item.scrollIntoView({ block: "nearest" })
    })
  }

  const choose = (index) => {
    const result = results[index]
    el.value = result.label
    input.value = result.value
    input.dispatchEvent(new Event("change", { bubbles: true }))
    close()
  }

  const search = async () => {
    const term = el.value.trim()
    const current = ++request
    if (term.length < 2) {
      close()
      return
    }
    const url = new URL(el.dataset.autocompleteUrl, window.location.href)
    url.searchParams.set("q", term)
    const response = await fetch(url)
    if (!response.ok || current !== request) return
    results = (await response.json()).results
    menu.replaceChildren(
      ...results.map((result, index) => {
        const item = document.createElement("button")
        item.type = "button"
        item.className = "dropdown-item"
        item.textContent = result.title ?? result.label
        if (result.details) {
          const details = document.createElement("small")
          details.className = "wb-autocomplete-details"
          details.textContent = result.details
          item.append(details)
        }
        // Keep the focus in the input until the click has been handled
        item.addEventListener("mousedown", (e) => e.preventDefault())
        item.addEventListener("click", () => choose(index))
        return item
      }),
    )
    active = null
    menu.classList.toggle("show", results.length > 0)
    keepInViewport(menu)
  }

  el.addEventListener("input", () => {
    clearTimeout(timeout)
    timeout = setTimeout(search, 200)
  })
  el.addEventListener("focus", () => el.select())
  el.addEventListener("blur", close)
  el.addEventListener("keydown", (e) => {
    if (!menu.classList.contains("show")) return
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault()
      const step = e.key === "ArrowDown" ? 1 : -1
      highlight(
        active === null
          ? step > 0
            ? 0
            : results.length - 1
          : (active + step + results.length) % results.length,
      )
    } else if (e.key === "Enter" && active !== null) {
      e.preventDefault()
      choose(active)
    } else if (e.key === "Escape") {
      // Don't close the dialog too
      e.preventDefault()
      e.stopPropagation()
      close()
    }
  })
}

onLoad((root) => {
  for (const el of root.querySelectorAll(
    "[data-autocomplete-id]:not(.initialized)",
  )) {
    el.classList.add("initialized")
    initAutocomplete(el)
  }
})
