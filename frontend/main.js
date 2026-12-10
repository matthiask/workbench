import * as bootstrap from "bootstrap"
import Sortable from "sortablejs"
import "@fontsource-variable/inter"
import "./styles/main.scss"
import { initWeeksWidgets } from "./weeks.js"

window.bootstrap = bootstrap

function _sel(sel) {
  return document.querySelector(sel)
}

// Dark mode functionality
function initDarkMode() {
  const getStoredTheme = () => window.localStorage.getItem("theme")
  const setStoredTheme = (theme) => {
    if (theme === "auto") {
      window.localStorage.removeItem("theme")
    } else {
      window.localStorage.setItem("theme", theme)
    }
  }

  const getSystemTheme = () => {
    return window.matchMedia("(prefers-color-scheme: dark)").matches
      ? "dark"
      : "light"
  }

  const getThemeMode = () => {
    const storedTheme = getStoredTheme()
    return storedTheme || "auto"
  }

  const setTheme = (mode) => {
    const activeTheme = mode === "auto" ? getSystemTheme() : mode
    document.documentElement.setAttribute("data-bs-theme", activeTheme)
    updateThemeButton(mode)
  }

  const updateThemeButton = (mode) => {
    for (const button of document.querySelectorAll("[data-theme-toggle]")) {
      updateThemeIcon(button, mode)
    }
  }

  const updateThemeIcon = (button, mode) => {
    const icon = button.querySelector("svg")
    if (!icon) return

    // Update icon and title based on mode
    if (mode === "light") {
      icon.innerHTML = `<path d="M8 11a3 3 0 1 1 0-6 3 3 0 0 1 0 6zm0 1a4 4 0 1 0 0-8 4 4 0 0 0 0 8zM8 0a.5.5 0 0 1 .5.5v2a.5.5 0 0 1-1 0v-2A.5.5 0 0 1 8 0zm0 13a.5.5 0 0 1 .5.5v2a.5.5 0 0 1-1 0v-2A.5.5 0 0 1 8 13zm8-5a.5.5 0 0 1-.5.5h-2a.5.5 0 0 1 0-1h2a.5.5 0 0 1 .5.5zM3 8a.5.5 0 0 1-.5.5h-2a.5.5 0 0 1 0-1h2A.5.5 0 0 1 3 8zm10.657-5.657a.5.5 0 0 1 0 .707l-1.414 1.415a.5.5 0 1 1-.707-.708l1.414-1.414a.5.5 0 0 1 .707 0zm-9.193 9.193a.5.5 0 0 1 0 .707L3.05 13.657a.5.5 0 0 1-.707-.707l1.414-1.414a.5.5 0 0 1 .707 0zm9.193 2.121a.5.5 0 0 1-.707 0l-1.414-1.414a.5.5 0 0 1 .707-.707l1.414 1.414a.5.5 0 0 1 0 .707zM4.464 4.465a.5.5 0 0 1-.707 0L2.343 3.05a.5.5 0 1 1 .707-.707l1.414 1.414a.5.5 0 0 1 0 .708z"/>`
      button.setAttribute("title", "Theme: Light")
    } else if (mode === "dark") {
      icon.innerHTML = `<path d="M6 .278a.768.768 0 0 1 .08.858 7.208 7.208 0 0 0-.878 3.46c0 4.021 3.278 7.277 7.318 7.277.527 0 1.04-.055 1.533-.16a.787.787 0 0 1 .81.316.733.733 0 0 1-.031.893A8.349 8.349 0 0 1 8.344 16C3.734 16 0 12.286 0 7.71 0 4.266 2.114 1.312 5.124.06A.752.752 0 0 1 6 .278zM4.858 1.311A7.269 7.269 0 0 0 1.025 7.71c0 4.02 3.279 7.276 7.319 7.276a7.316 7.316 0 0 0 5.205-2.162c-.337.042-.68.063-1.029.063-4.61 0-8.343-3.714-8.343-8.29 0-1.167.242-2.278.681-3.286z"/>`
      button.setAttribute("title", "Theme: Dark")
    } else {
      // auto mode
      icon.innerHTML = `<path d="M8 15A7 7 0 1 0 8 1v14zm0 1A8 8 0 1 1 8 0a8 8 0 0 1 0 16z"/>`
      button.setAttribute("title", "Theme: Auto")
    }
  }

  const cycleTheme = () => {
    const currentMode = getThemeMode()
    let newMode

    // Cycle: auto -> light -> dark -> auto
    if (currentMode === "auto") {
      newMode = "light"
    } else if (currentMode === "light") {
      newMode = "dark"
    } else {
      newMode = "auto"
    }

    setStoredTheme(newMode)
    setTheme(newMode)
  }

  // Set theme on page load
  setTheme(getThemeMode())

  // Listen for theme toggle button clicks
  document.body.addEventListener("click", (e) => {
    const button = e.target.closest("[data-theme-toggle]")
    if (button) {
      e.preventDefault()
      cycleTheme()
    }
  })

  // Watch for system theme changes (only matters in auto mode)
  window
    .matchMedia("(prefers-color-scheme: dark)")
    .addEventListener("change", () => {
      const mode = getThemeMode()
      if (mode === "auto") {
        setTheme("auto")
      }
    })
}

// Initialize dark mode as early as possible
initDarkMode()

function doSubmit(el) {
  el.closest("form").requestSubmit()
}

// Delegated event listener, the handler receives the matching element
function on(type, selector, handler) {
  document.addEventListener(type, (e) => {
    const el = e.target.closest?.(selector)
    if (el) handler(e, el)
  })
}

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

function setValue(el, value, { change = false } = {}) {
  if (!el) return
  el.value = value
  if (change) el.dispatchEvent(new Event("change", { bubbles: true }))
}

function isoDate(date) {
  const pad = (num) => `${num}`.padStart(2, "0")
  return `${date.getFullYear()}-${pad(1 + date.getMonth())}-${pad(date.getDate())}`
}

function debounce(func, wait) {
  let timeout
  return (...args) => {
    clearTimeout(timeout)
    timeout = setTimeout(() => func(...args), wait)
  }
}

const gettext = (t) => (window.gettext || ((t) => t))(t)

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

  initWidgets()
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

// Search form restoration
function localStorageKeyFor(href) {
  return `search-${href}`
}

function restoreSearch(href) {
  return href + (window.localStorage.getItem(localStorageKeyFor(href)) || "")
}

// Restore the search params when going through the main menu... Links to
// pages which redirect (e.g. /contacts/) name the list in data-search-path,
// their href stays for marking the current section
on("click", ".navbar a", (e, el) => {
  if (e.altKey || e.ctrlKey || e.metaKey || e.shiftKey) return
  const href = el.dataset.searchPath || el.getAttribute("href")
  if (!href) return

  e.preventDefault()
  window.location.href = restoreSearch(href)
})

on("click", "h1, [data-reset-filter]", () => {
  window.localStorage.removeItem(localStorageKeyFor(window.location.pathname))
})

// Hotkeys
document.addEventListener("keydown", (e) => {
  if (/Mac/.test(navigator.platform) ? !e.ctrlKey : !e.altKey) {
    return
  }

  const focus = (sel) => {
    const el = _sel(sel)
    el?.focus()
    el?.select()
  }

  if (e.keyCode === 70) {
    // f
    focus(".form-search input[name=q]")
  } else if (e.keyCode === 72) {
    // h
    window.location.href = "/"
  } else if (e.keyCode === 67 && e.shiftKey) {
    // Shift-c
    window.openModalFromUrl("/contacts/people/select/")
  } else if (e.keyCode === 67) {
    // c
    window.location.href = restoreSearch("/contacts/people/")
  } else if (e.keyCode === 80 && e.shiftKey) {
    // Shift-p
    window.openModalFromUrl("/projects/select/")
  } else if (e.keyCode === 80) {
    // p
    window.location.href = restoreSearch("/projects/")
  } else if (e.keyCode === 79) {
    // o
    window.location.href = restoreSearch("/projects/offers/")
  } else if (e.keyCode === 82) {
    // r
    window.location.href = restoreSearch("/invoices/")
  } else if (e.keyCode === 84) {
    // t
    window.location.href = restoreSearch("/timestamps/")
  } else if (e.keyCode === 68) {
    // d
    window.location.href = restoreSearch("/deals/")
  } else if (e.keyCode === 76) {
    // l
    const el = _sel("[data-createhours]")
    if (e.shiftKey || !el) {
      window.openModalFromUrl("/logbook/hours/create/")
    } else {
      window.openModalFromUrl(el.href)
    }
  } else if (e.keyCode === 75) {
    // k
    const el = _sel("[data-createcost]")
    if (e.shiftKey || !el) {
      window.openModalFromUrl("/logbook/costs/create/")
    } else {
      window.openModalFromUrl(el.href)
    }
  } else if (e.keyCode === 66 && e.shiftKey) {
    // Shift-b
    window.location.href = "/logbook/breaks/"
  } else if (e.keyCode === 66) {
    // b
    window.openModalFromUrl("/logbook/breaks/create/")
  } else if (e.keyCode === 81) {
    // q
    focus(".navbar input[type=search]")
  } else if (e.keyCode === 13) {
    doSubmit(e.target)
  } else if (e.keyCode >= 48 && e.keyCode <= 57) {
    const el = _sel(`[data-number-shortcut="${(e.keyCode - 38) % 10}"]`)
    if (!el) return
    e.preventDefault()
    if ("ajaxmodal" in el.dataset) {
      window.openModalFromUrl(el.href)
    } else {
      window.location.href = el.href
    }
  } else {
    window.console?.log(e, e.keyCode)
    return
  }

  e.preventDefault()
  e.stopPropagation()
})

// Some special cases...
on("click", "[data-hours-button]", (_e, el) => {
  el.blur()
  // Also with a decimal comma (7,5)
  const value = prompt(el.dataset.hoursButton)?.replace(",", ".")
  if (Number.parseFloat(value)) {
    const days = _sel("#id_modal-days")
    // The working time per day of the user's year, see initSuggestedDays()
    const hoursPerDay =
      Number.parseFloat(
        el.closest("form")?.querySelector("[data-suggested-days]")?.dataset
          .hoursPerDay,
      ) || 8
    setValue(days, (Number.parseFloat(value) / hoursPerDay).toFixed(2))
    days?.focus()
  }
})

// Suggests the days of absences, see suggested_absence_days()
function initSuggestedDays(el) {
  const form = el.closest("form")
  const field = (name) => form.querySelector(`[name="modal-${name}"]`)
  let request = 0

  const update = async () => {
    const current = ++request
    const params = new URLSearchParams({
      user: field("user")?.value || "",
      starts_on: field("starts_on")?.value || "",
      ends_on: field("ends_on")?.value || "",
    })
    let days = null
    let hoursPerDay = null
    if (params.get("starts_on")) {
      try {
        const data = await (
          await fetch(`${el.dataset.suggestedDays}?${params}`)
        ).json()
        hoursPerDay = data.hours_per_day
        if (field("reason")?.value !== "correction") days = data.days
      } catch {
        days = null
      }
    }
    // Only the latest request wins
    if (current !== request) return
    el.dataset.hoursPerDay = hoursPerDay ?? ""
    el.hidden = days === null
    el.dataset.days = days ?? ""
    el.textContent = el.dataset.label.replace("%s", days ?? "")
  }

  for (const name of ["user", "starts_on", "ends_on", "reason"]) {
    field(name)?.addEventListener("change", update)
  }
  update()
}

on("click", "[data-suggested-days]", (e, el) => {
  e.preventDefault()
  el.blur()
  const days = _sel("#id_modal-days")
  setValue(days, el.dataset.days)
  days?.focus()
})

on("click", "[data-multiply-cost]", (e, el) => {
  e.preventDefault()
  const factor = Number.parseFloat(el.dataset.multiplyCost)
  const tpc = Number.parseFloat(_sel("#id_modal-third_party_costs")?.value)
  const cost = _sel("#id_modal-cost")

  if (tpc && factor) {
    setValue(cost, (factor * tpc).toFixed(2))
    cost.focus()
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

// Percentage inputs (percentage_input()) fill in x% of their base, rounded
// to 5 cents, and show the field's amount as a percentage of the base
function percentageBase(input) {
  const base = input
    .closest(".wb-percentage")
    .querySelector("[data-percentage-base]")
  return Number.parseFloat(base.value ?? base.dataset.percentageBase) || 0
}

function fillPercentage(input) {
  const target = document.querySelector(input.dataset.percentage)
  const percentage = Number.parseFloat(input.value)
  const base = percentageBase(input)
  if (!target || Number.isNaN(percentage) || !base) return
  const amount = Math.round((base * percentage) / 100 / 0.05) * 0.05
  setValue(target, amount.toFixed(2), { change: true })
  target.dispatchEvent(new Event("input", { bubbles: true }))
}

function showPercentages() {
  for (const input of document.querySelectorAll("[data-percentage]")) {
    // Don't overwrite what's being typed
    if (input === document.activeElement) continue
    const target = document.querySelector(input.dataset.percentage)
    const amount = Number.parseFloat(target?.value)
    const base = percentageBase(input)
    input.value = !amount || !base ? "" : ((amount / base) * 100).toFixed(1)
  }
}

on("input", "[data-percentage]", (_e, el) => fillPercentage(el))
// Links filling in a percentage, e.g. the discount percentages of the offers
on("click", "[data-percentage-value]", (e, el) => {
  e.preventDefault()
  const input = document.querySelector(
    `[data-percentage="${el.dataset.percentageFor}"]`,
  )
  if (!input) return
  input.value = el.dataset.percentageValue
  fillPercentage(input)
})
on("change", "[data-percentage-base]", (_e, el) => {
  const input = el.closest(".wb-percentage").querySelector("[data-percentage]")
  if (input.value) fillPercentage(input)
  else showPercentages()
})
for (const type of ["input", "change"]) {
  on(type, "input:not([data-percentage])", showPercentages)
}
document.addEventListener("DOMContentLoaded", showPercentages)

on("click", "[data-set-period]", (e, el) => {
  e.preventDefault()
  const value = el.dataset.setPeriod.split(":")
  // An empty start keeps the current one, e.g. for "until today"
  if (value[0]) setValue(_sel("#id_date_from"), value[0])
  setValue(_sel("#id_date_until"), value[1], { change: true })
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

// Services without anything to invoice are hidden until they are wanted, the
// form keeps what has been entered already
on("click", "[data-show-hidden-services]", (e) => {
  e.preventDefault()
  for (const el of document.querySelectorAll(
    "[data-invoice-services] [hidden]",
  )) {
    el.hidden = false
  }
  document.querySelector("[data-hidden-services-note]").hidden = true
})

// Services of invoices being created: the selected source fills in the hours
// and costs, the amounts and the totals follow the inputs
// like in the offer form (rounded to 5 cents like Invoice._calculate_total())
const formatAmount = (value) =>
  value.toLocaleString("de-CH", {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  })

function updateInvoiceService(row) {
  const hours = row.querySelector("[data-hours]:not([type=radio])")
  const cost = row.querySelector("[data-cost]:not([type=radio])")
  const value = (input) => Number.parseFloat(input.value || "0") || 0
  const amount =
    value(hours) * value(row.querySelector("[data-rate]")) + value(cost)
  row.querySelector("[data-amount]").textContent = formatAmount(amount)
  row.querySelector("[data-nothing-invoiced]").hidden = !(
    amount === 0 && "somethingToInvoice" in row.dataset
  )
  // The third party costs of the source, at most the cost
  const source = row.querySelector("input[type=radio]:checked")
  const thirdPartyCosts = Math.min(
    Number.parseFloat(source?.dataset.thirdPartyCosts) || 0,
    value(cost),
  )
  row.querySelector("output[data-third-party-costs]").textContent =
    formatAmount(thirdPartyCosts)
  row.querySelector("[data-third-party-costs-note]").hidden = !thirdPartyCosts
  return { amount, thirdPartyCosts }
}

function updateInvoiceTotals(form) {
  let subtotal = 0
  let thirdPartyCosts = 0
  for (const row of form.querySelectorAll("[data-invoice-service]")) {
    const line = updateInvoiceService(row)
    if (row.querySelector("[name=selected_services]").checked) {
      subtotal += line.amount
      thirdPartyCosts += line.thirdPartyCosts
    }
  }
  const read = (sel) => Number.parseFloat(form.querySelector(sel)?.value) || 0
  let downPayments = 0
  for (const input of form.querySelectorAll("[data-down-payment]:checked")) {
    downPayments += Number.parseFloat(input.dataset.downPayment) || 0
  }
  const liableToVat = form.querySelector("#id_liable_to_vat")?.checked
  const taxRate = liableToVat
    ? Number.parseFloat(
        form.querySelector("[name='tax_rate']:checked")?.value,
      ) || 0
    : 0
  const totalExclTax = subtotal - read("#id_discount") - downPayments
  const total = Math.round((totalExclTax * (1 + taxRate / 100)) / 0.05) * 0.05
  const write = (sel, value) => {
    const el = form.querySelector(sel)
    if (el) el.textContent = formatAmount(value)
  }
  write("[data-subtotal]", subtotal)
  write("[data-excl-third-party-costs]", subtotal - thirdPartyCosts)
  form.querySelector("[data-excl-third-party-costs-row]").hidden =
    !thirdPartyCosts
  // The base of the discount percentage
  const base = form.querySelector(
    ".wb-percentage:has([data-percentage='#id_discount']) [data-percentage-base]",
  )
  if (base) {
    base.dataset.percentageBase = (subtotal - thirdPartyCosts).toFixed(2)
    showPercentages()
  }
  write("[data-down-payments]", -downPayments)
  write("[data-total-excl-tax]", totalExclTax)
  write("[data-tax]", total - totalExclTax)
  write("[data-total]", total)
  form.querySelector("[data-tax-rate]").textContent = taxRate
  for (const el of form.querySelectorAll("[data-tax-row]")) {
    el.hidden = !liableToVat
  }
  for (const el of form.querySelectorAll("[data-no-tax-row]")) {
    el.hidden = !!liableToVat
  }
}

// Choosing a source (also the selected one again, e.g. the only one, which
// doesn't fire change events) fills in its hours and costs
function resetInvoiceService(row) {
  const source = row.querySelector("input[type=radio]:checked")
  if (!source) return
  row.querySelector("[data-hours]:not([type=radio])").value =
    source.dataset.hours
  row.querySelector("[data-cost]:not([type=radio])").value = source.dataset.cost
}

on("click", "[data-invoice-service] input[type=radio]", (_e, el) => {
  resetInvoiceService(el.closest("[data-invoice-service]"))
  updateInvoiceTotals(el.closest("[data-invoice-form]"))
})
for (const type of ["input", "change"]) {
  on(type, "[data-invoice-form] input", (_e, el) => {
    const row = el.closest("[data-invoice-service]")
    // The "all as …" links change the radio buttons without clicks
    if (row && type === "change" && el.type === "radio") {
      resetInvoiceService(row)
    }
    updateInvoiceTotals(el.closest("[data-invoice-form]"))
  })
}
document.addEventListener("DOMContentLoaded", () => {
  for (const form of document.querySelectorAll("[data-invoice-form]")) {
    updateInvoiceTotals(form)
  }
})

on("click", "[data-pin]", (_e, el) => {
  const url = el.dataset.pin
  fetch(`${url}?pinned=${el.dataset.pinned === "true" ? "" : "pinned"}`)
    .then((r) => r.json())
    .then((data) => {
      el.dataset.pinned = data.pinned
    })
})

on("click", "[data-clear]", (_e, el) => {
  for (const field of document.querySelectorAll(el.dataset.clear)) {
    setValue(field, "", { change: true })
  }
})

on("click", "[data-convert]", async () => {
  const params = new URLSearchParams()
  params.append("day", _sel("#id_modal-rendered_on").value)
  params.append("currency", _sel("#id_modal-expense_currency").value)
  params.append("cost", _sel("#id_modal-expense_cost").value)

  const data = await (await fetch(`/expenses/convert/?${params}`)).json()
  if (data.error) {
    alert(data.error)
  } else {
    setValue(_sel("#id_modal-third_party_costs"), data.cost)
  }
})

on("click", "[data-new-service]", (e, el) => {
  e.preventDefault()
  el.classList.add("invisible")

  // Reset the service dropdown and emit a change event for the progress
  // bar update.
  setValue(_sel("#id_modal-service"), "", { change: true })

  // Show the new-service fields and focus the first input element.
  const container = _sel("#new-service")
  container.classList.remove("d-none")
  container.querySelector("input").focus()
})

on("click", "[data-foreign-currency]", (e, el) => {
  e.preventDefault()
  el.classList.add("invisible")
  _sel("#foreign-currency").classList.remove("d-none")
  _sel("#id_modal-are_expenses").checked = true
})

// The services of a project share one menu (#service-actions), filled in for
// the service when opening it
on("show.bs.dropdown", "[data-service-actions]", (_e, button) => {
  const menu = button.nextElementSibling
  if (menu.childElementCount) return
  const template = _sel("#service-actions")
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
  const dial = _sel("[data-speed-dial].is-open")
  if (
    dial &&
    (!dial.contains(e.target) || e.target.closest(".wb-speed-dial-action"))
  ) {
    setSpeedDial(dial, false)
  }
})
document.addEventListener("keydown", (e) => {
  const dial = _sel("[data-speed-dial].is-open")
  if (dial && e.key === "Escape") setSpeedDial(dial, false)
})

document.addEventListener("DOMContentLoaded", () => {
  if (_sel(".form-search")) {
    let params = new URLSearchParams(window.location.search.slice(1))
    // Also see workbench/generic.py
    ;["disposition", "error", "export", "page"].forEach((key) => {
      params.delete(key)
    })
    params = params.toString()
    const key = `search-${window.location.pathname}`
    window.localStorage.setItem(key, params ? `?${params}` : "")
  }

  // The shortcuts use Ctrl on Macs and Alt elsewhere, see the hotkeys
  if (!/Mac/.test(navigator.platform)) {
    for (const kbd of document.querySelectorAll("[data-shortcuts] kbd")) {
      kbd.textContent = kbd.textContent.replace(/Ctrl-/g, "Alt-")
    }
  }

  initWidgets()
  initSortableFormsets()
  initSortableLists()
  initSortableTables()
  initCelebration()
})

function initWidgets() {
  initWeeksWidgets()

  const follow = (from, to, update) => {
    const fromEl = _sel(from)
    const toEl = _sel(to)
    if (fromEl && toEl) {
      fromEl.addEventListener("change", () => update(fromEl, toEl))
    }
  }

  const daysLater = (value, days) =>
    isoDate(new Date(new Date(value).getTime() + days * 86400 * 1000))

  follow("#id_invoiced_on", "#id_due_on", (invoicedOn, dueOn) => {
    dueOn.value = daysLater(invoicedOn.value, 14)
  })
  follow("#id_modal-starts_on", "#id_modal-ends_on", (startsOn, endsOn) => {
    if (!endsOn.value) endsOn.value = startsOn.value
  })
  // The mail of recurring invoices only matters when sending them by email
  for (const form of document.querySelectorAll(
    "form:has([name='new_invoices']):not(.initialized)",
  )) {
    form.classList.add("initialized")
    const groups = ["send_to", "mail_subject", "mail_body"]
      .map((name) =>
        form.querySelector(`[name='${name}']`)?.closest(".form-group"),
      )
      .filter(Boolean)
    const update = () => {
      const send =
        form.querySelector("[name='new_invoices']:checked")?.value === "send"
      for (const group of groups) group.hidden = !send
    }
    for (const radio of form.querySelectorAll("[name='new_invoices']")) {
      radio.addEventListener("change", update)
    }
    update()
  }

  for (const el of document.querySelectorAll(
    "[data-suggested-days]:not(.initialized)",
  )) {
    el.classList.add("initialized")
    initSuggestedDays(el)
  }

  follow("#id_offered_on", "#id_valid_until", (offeredOn, validUntil) => {
    validUntil.value = daysLater(offeredOn.value, 59)
  })

  for (const el of document.querySelectorAll('[data-bs-toggle="tooltip"]')) {
    bootstrap.Tooltip.getOrCreateInstance(el)
  }

  for (const el of document.querySelectorAll(
    "[data-autofill]:not(.initialized)",
  )) {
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

  for (const el of document.querySelectorAll(
    "[data-autocomplete-id]:not(.initialized)",
  )) {
    el.classList.add("initialized")
    initAutocomplete(el)
  }

  for (const el of document.querySelectorAll(
    "select[data-combobox]:not(.initialized)",
  )) {
    el.classList.add("initialized")
    initCombobox(el)
  }

  for (const el of document.querySelectorAll(
    "input[data-suggestions]:not(.initialized)",
  )) {
    el.classList.add("initialized")
    initSuggestions(el)
  }

  // Textareas grow with their content; CSS does it where field-sizing is
  // supported (see main.scss)
  if (!CSS.supports("field-sizing", "content")) {
    for (const el of document.querySelectorAll(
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

  // The services and totals of offers: optional services don't count towards
  // the total, the total incl. tax is rounded to 5 cents like
  // Offer._calculate_total(). The project's services without offer are
  // hidden rows which can be added (and removed again).
  for (const form of document.querySelectorAll(
    "[data-offer-form]:not(.initialized)",
  )) {
    form.classList.add("initialized")
    const read = (sel, root) =>
      Number.parseFloat(root.querySelector(sel)?.value) || 0
    // Like currency() in workbench/tools/formats.py
    const format = (value) =>
      value
        .toLocaleString("en-US", {
          minimumFractionDigits: 2,
          maximumFractionDigits: 2,
        })
        .replace(/,/g, "’")
    const write = (sel, value) => {
      const el = form.querySelector(sel)
      if (el) el.textContent = format(value)
    }
    const inOffer = (service) =>
      service.querySelector("input[name$='-in_offer']").checked

    function recalculate() {
      let subtotal = 0
      let optionalTotal = 0
      // The base of percentage discounts: what we pay others doesn't count
      let exclThirdPartyCosts = 0

      for (const service of form.querySelectorAll("tbody [data-service]")) {
        if (!inOffer(service)) continue
        const serviceCost =
          read("[data-effort-rate] input", service) *
            read("[data-effort-hours] input", service) +
          read("[data-cost] input", service)
        const isOptional = service.querySelector(
          "[data-optional] input",
        )?.checked

        if (isOptional) optionalTotal += serviceCost
        else {
          subtotal += serviceCost
          exclThirdPartyCosts +=
            serviceCost -
            Math.min(
              read("[data-third-party-costs] input", service),
              read("[data-cost] input", service),
            )
        }

        const cell = service.querySelector("[data-service-cost]")
        cell.textContent = format(serviceCost)
        cell.classList.toggle("fst-italic", !!isOptional)
        cell.classList.toggle("text-body-secondary", !!isOptional)
      }

      const liableToVat = form.querySelector("#id_liable_to_vat")?.checked
      const taxRate = liableToVat
        ? Number.parseFloat(
            form.querySelector("[name='tax_rate']:checked")?.value,
          ) || 0
        : 0
      const totalExclTax = subtotal - read("#id_discount", form)
      const total =
        Math.round((totalExclTax * (1 + taxRate / 100)) / 0.05) * 0.05

      write("[data-subtotal]", subtotal)
      write("[data-total-excl-tax]", totalExclTax)
      write("[data-tax]", total - totalExclTax)
      write("[data-total]", total)
      write("[data-optional-total]", optionalTotal)
      form.querySelector("[data-tax-rate]").textContent = taxRate
      for (const el of form.querySelectorAll("[data-tax-row]")) {
        el.hidden = !liableToVat
      }
      for (const el of form.querySelectorAll("[data-no-tax-row]")) {
        el.hidden = !!liableToVat
      }
      form.querySelector("[data-optional-total-row]").hidden = !optionalTotal
      const base = form.querySelector("[data-percentage-base]")
      if (base) {
        base.dataset.percentageBase = exclThirdPartyCosts.toFixed(2)
        showPercentages()
      }
    }

    const rows = form.querySelector("[data-services]")
    const existing = form.querySelector("[data-existing-services]")
    const updateExisting = () => {
      if (existing) {
        existing.hidden = !existing.querySelector(
          "[data-add-service]:not([hidden])",
        )
      }
    }

    if (rows && form.querySelector("[data-sortable-grabber]")) {
      // The hidden services without offer keep their positions
      sortableForms(rows, {
        draggable: "[data-service], [data-heading]",
        step: 10,
      })
    }

    form.addEventListener("click", (e) => {
      const remove = e.target.closest("[data-remove-row]")
      if (remove) {
        const row = remove.closest("[data-service], [data-heading]")
        row.hidden = true
        if (row.matches("[data-heading]")) {
          row.querySelector("input[name$='-DELETE']").checked = true
        } else {
          row.querySelector("input[name$='-in_offer']").checked = false
          const item = form.querySelector(`[data-add-service="${row.id}"]`)
          if (item) item.hidden = false
        }
        updateExisting()
        recalculate()
        return
      }

      const add = e.target.closest("[data-add-service]")
      if (add) {
        const row = document.getElementById(add.dataset.addService)
        row.querySelector("input[name$='-in_offer']").checked = true
        row.hidden = false
        rows.append(row)
        add.hidden = true
        updateExisting()
        recalculate()
        return
      }

      const addRow = e.target.closest("[data-add-row]")
      if (addRow) {
        const slug = addRow.dataset.addRow
        const index = document.getElementById(`id_${slug}-TOTAL_FORMS`).value
        window.addInlineForm(slug)
        const row = document.getElementById(`${slug}-${index}`)
        rows.append(row)
        row.querySelector("input[name$='-title']")?.focus()
      }
    })

    updateExisting()
    recalculate()
    form.addEventListener("input", recalculate)
    form.addEventListener("change", recalculate)
  }

  // Some browsers when set to some languages do not accept decimal values with
  // the point but require a comma (which is annoying). Make all number fields
  // use the en-US locale to work around this misbehavior.
  for (const el of document.querySelectorAll('input[type="number"]')) {
    el.setAttribute("lang", "en-US")
  }

  // The logged hours form has a nice progress bar showing the percentage for
  // each service, see the bar template tag in workbench/templatetags/workbench.py
  for (const el of document.querySelectorAll("[data-service-progress]")) {
    const select = el.querySelector("select")
    const progress = el.querySelector(".progress")
    const numbers = el.querySelector("[data-numbers]")
    const data = JSON.parse(el.querySelector("script").textContent)

    const update = () => {
      const { logged_hours, service_hours, surcharge } = data[select.value] || {
        logged_hours: 0,
        service_hours: 0,
        surcharge: 0,
      }
      const own = service_hours ? (100 * logged_hours) / service_hours : 0
      const percentage = service_hours
        ? (100 * (logged_hours + surcharge)) / service_hours
        : 0
      const f = percentage > 100 ? 100 / percentage : 1

      const points = [
        ...new Set([
          0,
          own,
          percentage,
          ...[75, 100].filter((p) => p < percentage),
        ]),
      ].sort((a, b) => a - b)
      progress.replaceChildren(
        ...points.slice(1).map((b, i) => {
          const a = points[i]
          const bar = document.createElement("div")
          bar.className = `progress-bar ${a < 75 ? "bg-success" : a < 100 ? "bg-caveat" : "bg-danger"}${a >= own ? " wb-surcharge" : ""}`
          bar.setAttribute("role", "progressbar")
          bar.style.width = `${f * (b - a)}%`
          return bar
        }),
      )

      numbers.textContent = `${logged_hours.toFixed(1)}h${surcharge ? ` +${surcharge.toFixed(1)}h` : ""} / ${service_hours.toFixed(1)}h`
    }

    update()
    select.addEventListener("change", update)
  }
}

// The forms of a formset, sorted by dragging their grabber or with the arrow
// keys while it's focused; their position fields are numbered in the order
// shown (without the hidden forms) when submitting. ``onChange`` runs when
// forms are sorted, added or removed.
function sortableForms(container, { draggable, step = 1, onChange }) {
  const visible = () =>
    [...container.children].filter((el) => el.matches(draggable) && !el.hidden)
  const changed = () => onChange?.(visible())

  Sortable.create(container, {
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
  initWidgets()

  return false
}

// Adds an inline form with initial values, e.g. a colleague's address
on("click", "[data-inline-form]", (_e, el) => {
  window.addInlineForm(el.dataset.inlineForm, JSON.parse(el.dataset.initial))
})

// The menus of autocompletes and comboboxes may be wider than their input
function keepInViewport(menu) {
  menu.style.left = ""
  const overflow =
    menu.getBoundingClientRect().right -
    (document.documentElement.clientWidth - 16)
  if (overflow > 0) menu.style.left = `${-overflow}px`
}

// Search field in front of a select (ComboboxSelect in
// workbench/tools/forms.py) which shows all options with their groups and
// finds the words anywhere in the option and its group. The select stays the
// form field, choosing an option dispatches its change event.
function initCombobox(select) {
  const wrapper = document.createElement("div")
  wrapper.className = "position-relative"
  const input = document.createElement("input")
  input.type = "text"
  input.className = "form-select"
  input.autocomplete = "off"
  input.disabled = select.disabled
  input.setAttribute("role", "combobox")
  input.setAttribute("aria-expanded", "false")
  input.placeholder = gettext("Search...")
  if (select.id) {
    input.id = `${select.id}_combobox`
    for (const label of document.querySelectorAll(`label[for="${select.id}"]`))
      label.htmlFor = input.id
  }
  const menu = document.createElement("div")
  menu.className = "dropdown-menu wb-autocomplete"
  menu.setAttribute("role", "listbox")

  select.before(wrapper)
  wrapper.append(input, menu, select)
  // Still validated and submitted, but not shown or focused
  select.classList.add("visually-hidden")
  select.tabIndex = -1
  if (select.autofocus) {
    select.autofocus = false
    input.autofocus = true
  }

  let items = []
  let active = null

  const reset = () => {
    input.value = select.value ? select.selectedOptions[0]?.text || "" : ""
  }
  reset()
  select.addEventListener("change", reset)

  const close = () => {
    menu.classList.remove("show")
    input.setAttribute("aria-expanded", "false")
    active = null
  }

  const highlight = (index) => {
    active = index
    items.forEach((item, i) => {
      item.classList.toggle("active", i === active)
      if (i === active) item.scrollIntoView({ block: "nearest" })
    })
  }

  const choose = (option) => {
    select.value = option.value
    select.dispatchEvent(new Event("change", { bubbles: true }))
    close()
  }

  const render = (term) => {
    const words = term.toLowerCase().split(/\s+/).filter(Boolean)
    const matches = (text) => words.every((word) => text.includes(word))
    const children = []
    items = []
    const addOption = (option, group) => {
      if (option.disabled) return
      // The empty option only when browsing
      if (!option.value && words.length) return
      if (!matches(`${group} ${option.text}`.toLowerCase())) return
      const item = document.createElement("button")
      item.type = "button"
      item.className = "dropdown-item"
      item.setAttribute("role", "option")
      item.textContent = option.text
      if (option.selected) item.classList.add("wb-selected")
      // Keep the focus in the input until the click has been handled
      item.addEventListener("mousedown", (e) => e.preventDefault())
      item.addEventListener("click", () => choose(option))
      children.push(item)
      items.push(item)
      return item
    }
    for (const child of select.children) {
      if (child.tagName === "OPTGROUP") {
        const header = document.createElement("h6")
        header.className = "dropdown-header"
        header.textContent = child.label
        const count = items.length
        children.push(header)
        for (const option of child.children) addOption(option, child.label)
        if (items.length === count) children.pop()
      } else {
        addOption(child, "")
      }
    }
    if (!items.length) {
      const empty = document.createElement("span")
      empty.className = "dropdown-item-text text-body-secondary"
      empty.textContent = gettext("No results")
      children.push(empty)
    }
    menu.replaceChildren(...children)
    menu.classList.add("show")
    input.setAttribute("aria-expanded", "true")
    keepInViewport(menu)
    // Browsing starts at the selected option, searching at the first match
    const selected = items.findIndex((item) =>
      item.classList.contains("wb-selected"),
    )
    if (words.length) highlight(items.length ? 0 : null)
    else if (selected >= 0) highlight(selected)
    else active = null
  }

  // Opening on focus would cover the form when it's autofocused, the list
  // opens when typing, clicking or with the arrow keys
  input.addEventListener("focus", () => input.select())
  input.addEventListener("click", () => {
    if (!menu.classList.contains("show")) render("")
  })
  input.addEventListener("input", () => render(input.value))
  input.addEventListener("blur", () => {
    close()
    reset()
  })
  input.addEventListener("keydown", (e) => {
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault()
      if (!menu.classList.contains("show")) {
        render("")
        return
      }
      if (!items.length) return
      const step = e.key === "ArrowDown" ? 1 : -1
      highlight(
        active === null
          ? step > 0
            ? 0
            : items.length - 1
          : (active + step + items.length) % items.length,
      )
    } else if (
      (e.key === "PageDown" || e.key === "PageUp") &&
      menu.classList.contains("show") &&
      items.length
    ) {
      e.preventDefault()
      // Move by the height of the menu, stop at the first or last option
      const down = e.key === "PageDown"
      const current = items[active ?? (down ? 0 : items.length - 1)]
      const target = current.offsetTop + (down ? 1 : -1) * menu.clientHeight
      const index = down
        ? items.findLastIndex((item) => item.offsetTop <= target)
        : items.findIndex((item) => item.offsetTop >= target)
      highlight(Math.max(index, 0))
    } else if (e.key === "Home" || e.key === "End") {
      // Opens the menu like the arrow keys, instead of moving the cursor
      e.preventDefault()
      if (!menu.classList.contains("show")) render("")
      if (items.length) highlight(e.key === "Home" ? 0 : items.length - 1)
    } else if (e.key === "Enter" && menu.classList.contains("show")) {
      // Don't submit the form
      e.preventDefault()
      if (active !== null) items[active].click()
    } else if (e.key === "Escape" && menu.classList.contains("show")) {
      // Don't close the modal too
      e.stopPropagation()
      close()
      reset()
      input.select()
    }
  })
}

// Text field suggesting predefined values (SuggestionsInput in
// workbench/tools/forms.py), other values can still be typed. Enter only
// chooses a suggestion highlighted with the arrow keys.
function initSuggestions(input) {
  const suggestions = JSON.parse(input.dataset.suggestions)
  const wrapper = document.createElement("div")
  wrapper.className = "position-relative"
  const menu = document.createElement("div")
  menu.className = "dropdown-menu wb-autocomplete"
  menu.setAttribute("role", "listbox")
  input.before(wrapper)
  wrapper.append(input, menu)
  input.autocomplete = "off"
  input.setAttribute("role", "combobox")
  input.setAttribute("aria-expanded", "false")

  let items = []
  let active = null

  const close = () => {
    menu.classList.remove("show")
    input.setAttribute("aria-expanded", "false")
    active = null
  }

  const highlight = (index) => {
    active = index
    items.forEach((item, i) => {
      item.classList.toggle("active", i === active)
    })
  }

  const choose = (value) => {
    input.value = value
    input.dispatchEvent(new Event("change", { bubbles: true }))
    close()
  }

  const render = (term) => {
    const words = term.toLowerCase().split(/\s+/).filter(Boolean)
    const matches = suggestions.filter((value) =>
      words.every((word) => value.toLowerCase().includes(word)),
    )
    items = matches.map((value) => {
      const item = document.createElement("button")
      item.type = "button"
      item.className = "dropdown-item"
      item.setAttribute("role", "option")
      item.textContent = value
      if (value === input.value) item.classList.add("wb-selected")
      // Keep the focus in the input until the click has been handled
      item.addEventListener("mousedown", (e) => e.preventDefault())
      item.addEventListener("click", () => choose(value))
      return item
    })
    if (!items.length) {
      close()
      return
    }
    menu.replaceChildren(...items)
    menu.classList.add("show")
    input.setAttribute("aria-expanded", "true")
    keepInViewport(menu)
    active = null
  }

  input.addEventListener("click", () => {
    if (!menu.classList.contains("show")) render("")
  })
  input.addEventListener("input", () => render(input.value))
  input.addEventListener("blur", close)
  input.addEventListener("keydown", (e) => {
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault()
      if (!menu.classList.contains("show")) {
        render("")
        return
      }
      const step = e.key === "ArrowDown" ? 1 : -1
      highlight(
        active === null
          ? step > 0
            ? 0
            : items.length - 1
          : (active + step + items.length) % items.length,
      )
    } else if (e.key === "Enter" && active !== null) {
      // Don't submit the form
      e.preventDefault()
      items[active].click()
    } else if (e.key === "Escape" && menu.classList.contains("show")) {
      // Don't close the modal too
      e.stopPropagation()
      close()
    }
  })
}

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
      // Don't close the modal too
      e.stopPropagation()
      close()
    }
  })
}

function initSortableLists() {
  // The services of an offer on the project page, in the order of the items
  // of the containers; moved into the offer of the first one when moving
  const saveOrder = async (containers, { move = false } = {}) => {
    const body = new FormData()
    for (const container of containers) {
      for (const item of container.querySelectorAll("[data-sortable-item]")) {
        body.append("ids", item.dataset.sortableItem)
      }
    }
    if (move) body.append("offer", containers[0].dataset.sortableOffer)
    const response = await fetch(containers[0].dataset.sortableUrl, {
      method: "POST",
      body,
      headers: {
        "X-CSRFToken": document.cookie.match(/\bcsrftoken=([^;]+)/)[1],
      },
    })
    if (response.ok) {
      window.location.reload()
    } else {
      alert((await response.text()) || `${response.status}`)
      window.location.reload()
    }
  }

  const containers = document.querySelectorAll("[data-sortable-container]")
  for (const container of containers) {
    const group = container.dataset.sortableGroup
    Sortable.create(container, {
      draggable: "[data-sortable-item]",
      handle: "[data-sortable-grabber]",
      // Services (not headings) move between offers
      group: group && {
        name: group,
        put: (to, _from, dragged) =>
          !to.el.hasAttribute("data-sortable-no-put") &&
          !dragged.dataset.sortableItem.startsWith("heading-"),
      },
      async onEnd(e) {
        if (e.from === e.to && e.oldIndex === e.newIndex) return
        await saveOrder([e.to], { move: e.from !== e.to })
      },
    })
  }

  // All services not offered yet into an offer, after its own
  for (const button of document.querySelectorAll("[data-move-services-to]")) {
    button.addEventListener("click", () => {
      const find = (offer) =>
        [...containers].find((c) => c.dataset.sortableOffer === offer)
      const target = find(button.dataset.moveServicesTo)
      const source = find("")
      if (target && source) saveOrder([target, source], { move: true })
    })
  }

  // Number fields which are renumbered in the order they are dragged into
  for (const form of document.querySelectorAll("[data-renumber]")) {
    const container = form.querySelector(".widget--numberinput")?.parentElement
    if (!container) continue
    Sortable.create(container, {
      draggable: ".widget--numberinput",
      onEnd() {
        container
          .querySelectorAll(".widget--numberinput input")
          .forEach((input, index) => {
            input.value = index + 1
          })
      },
    })
  }
}

function initSortableTables() {
  for (const table of document.querySelectorAll("table[data-sortable]")) {
    const tbody = table.querySelector("tbody")
    const headers = [...table.querySelectorAll("thead th")]

    const parseVal = (cell) => {
      const raw = cell.dataset.sortValue ?? cell.textContent.trim()
      if (!raw) return null
      const num = Number.parseFloat(raw.replace(/[^0-9.-]/g, ""))
      return Number.isNaN(num) ? raw.toLowerCase() : num
    }

    const setIndicator = (th, direction) => {
      th.querySelector(".sort-indicator")?.remove()
      const indicator = document.createElement("span")
      indicator.className = "sort-indicator ms-1 opacity-50"
      indicator.textContent =
        direction === "asc" ? "▲" : direction === "desc" ? "▼" : "⇅"
      if (direction) indicator.classList.remove("opacity-50")
      th.appendChild(indicator)
    }

    let initialTh = null

    for (const th of headers) {
      if (th.hasAttribute("data-no-sort")) continue

      th.style.cursor = "pointer"
      if (th.dataset.sortInitial) {
        th.dataset.sort = th.dataset.sortInitial === "desc" ? "asc" : "desc"
        setIndicator(th, null)
        initialTh = th
      } else {
        setIndicator(th, null)
      }

      const colIndex = headers.indexOf(th)
      th.addEventListener("click", () => {
        const defaultDesc = th.dataset.sortDefault === "desc"
        const currentSort = th.dataset.sort
        const asc = currentSort ? currentSort === "desc" : !defaultDesc

        for (const h of headers) {
          if (h.hasAttribute("data-no-sort")) continue
          delete h.dataset.sort
          setIndicator(h, null)
        }

        th.dataset.sort = asc ? "asc" : "desc"
        setIndicator(th, asc ? "asc" : "desc")

        const absSort = th.hasAttribute("data-sort-abs")
        const sorted = Array.from(tbody.querySelectorAll("tr")).sort((a, b) => {
          let aVal = parseVal(a.cells[colIndex])
          let bVal = parseVal(b.cells[colIndex])
          if (aVal === null) return 1
          if (bVal === null) return -1
          if (typeof aVal === "number" && typeof bVal === "number") {
            if (absSort) {
              aVal = Math.abs(aVal)
              bVal = Math.abs(bVal)
            }
            return asc ? aVal - bVal : bVal - aVal
          }
          return asc
            ? String(aVal).localeCompare(String(bVal))
            : String(bVal).localeCompare(String(aVal))
        })
        for (const row of sorted) tbody.appendChild(row)
      })
    }

    if (initialTh) initialTh.click()
  }
}

function initCelebration() {
  const el = _sel(".celebration")
  if (!el) return

  // Let the hours rings grow from their value before logging
  for (const name of ["today", "week"]) {
    const from = el.dataset[`ringFrom${name[0].toUpperCase()}${name.slice(1)}`]
    if (from === undefined) continue
    for (const fill of document.querySelectorAll(
      `[data-hours-ring="${name}"] .hours-ring-fill`,
    )) {
      const to = fill.style.strokeDasharray
      fill.style.transition = "none"
      fill.style.strokeDasharray = `${from} 100`
      window.getComputedStyle(fill).strokeDasharray // Force a style flush
      fill.style.transition = ""
      requestAnimationFrame(() => {
        fill.style.strokeDasharray = to
      })
    }
  }

  if (
    el.hasAttribute("data-confetti") &&
    !window.matchMedia("(prefers-reduced-motion: reduce)").matches
  ) {
    const colors = ["#f47c3c", "#325d88", "#93c54b", "#f1e53b", "#d9534f"]
    for (let i = 0; i < 40; ++i) {
      const piece = document.createElement("span")
      const angle = Math.random() * 2 * Math.PI
      const distance = 6 + Math.random() * 14
      piece.className = "confetti"
      piece.style.setProperty("--x", `${Math.cos(angle) * distance}rem`)
      piece.style.setProperty("--y", `${Math.sin(angle) * distance}rem`)
      piece.style.setProperty("--r", `${Math.random() * 720 - 360}deg`)
      piece.style.background = colors[i % colors.length]
      el.appendChild(piece)
    }
  }

  setTimeout(() => el.remove(), 3000)
}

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
