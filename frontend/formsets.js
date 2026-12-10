import { createSortable } from "./sortable.js"
import { on, runOnLoad } from "./utils.js"

// The forms of a formset, sorted by dragging their grabber or with the arrow
// keys while it's focused; their position fields are numbered in the order
// shown (without the hidden forms) when submitting. ``onChange`` runs when
// forms are sorted, added or removed.
export function sortableForms(container, { draggable, step = 1, onChange }) {
  const visible = () =>
    [...container.children].filter((el) => el.matches(draggable) && !el.hidden)
  const changed = () => onChange?.(visible())

  createSortable(container, {
    draggable,
    handle: "[data-sortable-grabber]",
    onEnd: changed,
  })
  container.addEventListener("keydown", (e) => {
    const grabber = e.target.closest("[data-sortable-grabber]")
    if (!grabber || (e.key !== "ArrowUp" && e.key !== "ArrowDown")) return
    e.preventDefault()
    const items = visible()
    const item = grabber.closest(draggable)
    const index = items.indexOf(item)
    if (e.key === "ArrowUp" && index > 0) {
      items[index - 1].before(item)
    } else if (e.key === "ArrowDown" && index < items.length - 1) {
      items[index + 1].after(item)
    } else {
      return
    }
    grabber.focus()
    changed()
  })
  container.closest("form").addEventListener("submit", () => {
    visible().forEach((item, index) => {
      const input = item.querySelector("input[name$='-position']")
      if (input) input.value = step * (index + 1)
    })
  })
  // Forms added with addInlineForm()
  new MutationObserver(changed).observe(container, { childList: true })
  container.addEventListener("change", (e) => {
    if (e.target.matches("input[name$='-DELETE']")) changed()
  })
  changed()
}

// Formsets of details whose first one is the primary one, e.g. the phone
// numbers of people; the badge is shown when there are several
function initSortableFormsets() {
  for (const container of document.querySelectorAll(
    "[data-sortable-forms]:not(.initialized)",
  )) {
    container.classList.add("initialized")
    sortableForms(container, {
      draggable: container.dataset.sortableForms,
      onChange(items) {
        const remaining = items.filter(
          (item) => !item.querySelector("input[name$='-DELETE']:checked"),
        )
        for (const item of items) {
          const badge = item.querySelector("[data-primary-badge]")
          if (badge) {
            badge.hidden = remaining.length < 2 || item !== remaining[0]
          }
        }
      },
    })
  }
}

// Adds a form to a formset, see workbench/templatetags/formset.py
window.addInlineForm = function addInlineForm(slug, initial = {}) {
  const totalForms = document.getElementById(`id_${slug}-TOTAL_FORMS`)
  const newId = Number.parseInt(totalForms.value, 10) || 0
  totalForms.value = newId + 1

  const empty = document.getElementById(`${slug}-empty`)
  const template = document.createElement("template")
  template.innerHTML = empty.innerHTML.replaceAll("__prefix__", newId)
  const form = template.content.firstElementChild
  form.id = `${slug}-${newId}`
  for (const [name, value] of Object.entries(initial)) {
    const field = form.querySelector(`[name="${slug}-${newId}-${name}"]`)
    if (field) field.value = value
  }

  // Insert the form after the last form (or the template if there are none)
  const forms = [...empty.parentElement.children].filter(
    (el) => el.id === slug || el.id.startsWith(`${slug}-`),
  )
  forms.at(-1).after(form)
  runOnLoad(form)

  return false
}

// Adds an inline form with initial values, e.g. a colleague's address
on("click", "[data-inline-form]", (_e, el) => {
  window.addInlineForm(el.dataset.inlineForm, JSON.parse(el.dataset.initial))
})

document.addEventListener("DOMContentLoaded", initSortableFormsets)
