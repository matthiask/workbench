// Shared helpers

export const $ = (sel) => document.querySelector(sel)

export const gettext = (t) => (window.gettext || ((t) => t))(t)

export function doSubmit(el) {
  el.closest("form")?.requestSubmit()
}

// Delegated event listener, the handler receives the matching element
export function on(type, selector, handler) {
  document.addEventListener(type, (e) => {
    const el = e.target.closest?.(selector)
    if (el) handler(e, el)
  })
}

export function setValue(el, value, { change = false } = {}) {
  if (!el) return
  el.value = value
  if (change) el.dispatchEvent(new Event("change", { bubbles: true }))
}

export function isoDate(date) {
  const pad = (num) => `${num}`.padStart(2, "0")
  return `${date.getFullYear()}-${pad(1 + date.getMonth())}-${pad(date.getDate())}`
}

// 2026-12-31 as 31.12.2026, like local_date_format()
export const localDate = (value) => value.split("-").reverse().join(".")

// Replaces a date in a text which may have been edited: only where it follows
// the same words as the placeholder in the template, other dates may be the
// same (e.g. in the service period)
export function restateDate(text, template, placeholder, from, to) {
  for (const before of template.split(placeholder).slice(0, -1)) {
    const words = before.slice(-12)
    text = text.replaceAll(words + localDate(from), words + localDate(to))
  }
  return text
}

export function debounce(func, wait) {
  let timeout
  return (...args) => {
    clearTimeout(timeout)
    timeout = setTimeout(() => func(...args), wait)
  }
}

export const daysLater = (value, days) =>
  isoDate(new Date(new Date(value).getTime() + days * 86400 * 1000))

// Sets a field when another one changes, if both are in the root. Chrome
// changes dates with every digit of the year (0002, 0020, 0202, 2027), those
// aren't followed.
export const follow = (root, from, to, update) => {
  const fromEl = root.querySelector(from)
  const toEl = root.querySelector(to)
  if (fromEl && toEl) {
    fromEl.addEventListener("change", () => {
      if (fromEl.type === "date" && fromEl.value && fromEl.value < "1000")
        return
      update(fromEl, toEl)
    })
  }
}

// The matching elements in the root and the root itself, which may be an added
// row of a formset
export const findAll = (root, selector) => [
  ...(root.matches?.(selector) ? [root] : []),
  ...root.querySelectorAll(selector),
]

// Widgets initialize themselves for a root: the document when it has loaded,
// the content of a dialog or of an added form later on. Functions guard
// against initializing an element twice (the class "initialized") where the
// root may contain elements which have been initialized already.
const loaders = []

export function onLoad(fn) {
  loaders.push(fn)
}

export function runOnLoad(root = document) {
  for (const fn of loaders) fn(root)
}
