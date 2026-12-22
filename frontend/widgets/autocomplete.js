import { onLoad } from "../utils.js"
import { keepInViewport } from "./menu.js"

// Search field filling a hidden input with the ID of the chosen result, see
// Autocomplete in workbench/tools/forms.py
function initAutocomplete(el) {
  // Within the form: a dialog above a dialog shown as a page has the same IDs
  const scope = el.closest("form") || document
  const input = scope.querySelector(`#${CSS.escape(el.dataset.autocompleteId)}`)
  const menu = document.createElement("div")
  menu.className = "dropdown-menu wb-autocomplete"
  el.after(menu)

  let results = []
  let active = null
  let timeout = null
  let request = 0
  // What's shown for the ID in the hidden input
  let label = el.value
  const clear = scope.querySelector(`[data-clear*="#${CSS.escape(el.id)}"]`)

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
    el.value = label = result.label
    input.value = result.value
    input.dispatchEvent(new Event("change", { bubbles: true }))
    close()
  }

  // Text without choosing a result isn't stored: emptying the field removes
  // the object, everything else shows the one which is stored again
  const settle = () => {
    clearTimeout(timeout)
    request++
    close()
    if (el.value.trim()) {
      el.value = label
    } else if (input.value) {
      el.value = label = ""
      input.value = ""
      input.dispatchEvent(new Event("change", { bubbles: true }))
    }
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
  el.addEventListener("focus", () => {
    // Also changed from outside, e.g. by the clear button
    label = input.value ? el.value : ""
    el.select()
  })
  el.addEventListener("blur", () => {
    // Not when only the window lost the focus
    if (document.activeElement !== el) settle()
  })
  input.addEventListener("change", () => {
    if (clear) clear.disabled = !input.value
  })
  el.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && active === null) {
      if (menu.classList.contains("show") && results.length) {
        // The first result, like in comboboxes
        e.preventDefault()
        choose(0)
      } else {
        // Submits the form
        settle()
      }
      return
    }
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
