import { onLoad } from "../utils.js"
import { keepInViewport } from "./menu.js"

// Submitting while a search is running (Ctrl-Enter, or clicking save, which
// takes the focus first) would drop the text and save the previous object
const unsettled = new WeakMap()
window.addEventListener(
  "submit",
  (e) => {
    for (const el of e.target.querySelectorAll("[data-autocomplete-id]")) {
      if (unsettled.get(el)?.()) {
        e.preventDefault()
        e.stopImmediatePropagation()
        return
      }
    }
  },
  true,
)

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
  let searching = false
  // The text dropped when the field lost the focus while searching
  let dropped = null
  // The text the results have been found for
  let found = ""
  // Whether only the window lost the focus
  let away = false
  // What's shown for the ID in the hidden input
  let label = el.value
  const initial = input.value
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

  // Neither shows the results of a search which is still running
  const cancel = () => {
    clearTimeout(timeout)
    request++
    searching = false
  }

  const choose = (index) => {
    cancel()
    const result = results[index]
    el.value = label = result.label
    input.value = result.value
    input.dispatchEvent(new Event("change", { bubbles: true }))
    close()
  }

  // Text without choosing a result isn't stored: emptying the field removes
  // the object, everything else shows the one which is stored again
  const settle = () => {
    cancel()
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
      searching = false
      close()
      return
    }
    const url = new URL(el.dataset.autocompleteUrl, window.location.href)
    url.searchParams.set("q", term)
    let answer = null
    try {
      const response = await fetch(url)
      if (response.ok) answer = await response.json()
    } finally {
      if (current === request) searching = false
    }
    if (!answer || current !== request) return
    results = answer.results
    found = term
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
    cancel()
    searching = true
    timeout = setTimeout(search, 200)
  })
  el.addEventListener("focus", () => {
    if (away) {
      // The text may be half typed, not what's stored
      away = false
      return
    }
    // Also changed from outside, e.g. by the clear button
    label = input.value ? el.value : ""
    el.select()
  })
  el.addEventListener("blur", () => {
    away = document.activeElement === el
    if (away) return
    dropped =
      searching && el.value.trim() ? { text: el.value, at: Date.now() } : null
    settle()
  })
  unsettled.set(el, () => {
    if (searching && el.value.trim()) return true
    if (!dropped || Date.now() - dropped.at > 1000) return false
    const { text } = dropped
    dropped = null
    el.focus()
    el.value = text
    el.dispatchEvent(new Event("input", { bubbles: true }))
    return true
  })
  input.addEventListener("change", () => {
    if (clear) clear.disabled = !input.value
  })
  // Resetting forms leaves hidden inputs alone, the text is reset after the
  // event
  input.form?.addEventListener("reset", () => {
    setTimeout(() => {
      input.value = initial
      label = el.value
      if (clear) clear.disabled = !initial
    })
  })
  el.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && active === null) {
      if (
        menu.classList.contains("show") &&
        results.length &&
        found === el.value.trim()
      ) {
        // The first result, like in comboboxes
        e.preventDefault()
        choose(0)
      } else if (searching && el.value.trim()) {
        // Submitting now would drop the text and keep the previous object
        e.preventDefault()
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
