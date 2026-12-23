/*
 * The weeks of planned and external work: a calendar of weeks instead of a
 * long <select multiple>. The select stays in the form (hidden) and keeps
 * the value; the calendar shows one row per month.
 *
 * - Pressing on a week and dragging selects (or, starting on a selected
 *   week, deselects) the weeks in between.
 * - Clicking toggles a single week, gaps are fine.
 * - Shift-click extends the last selection or deselection to the week.
 * - The arrow keys move between weeks, space and enter toggle them.
 */

const gettext = (t) => (globalThis.gettext || ((t) => t))(t)
const interpolate = (fmt, args) =>
  globalThis.interpolate
    ? globalThis.interpolate(fmt, args)
    : args.reduce((s, a) => s.replace("%s", a), fmt)

const DAY = 864e5

// Weeks are ISO dates of mondays, compute in UTC to avoid DST surprises
const utc = (iso) => new Date(`${iso}T00:00:00Z`)

// The thursday decides the ISO week's number, year and month
const thursday = (iso) => new Date(utc(iso).getTime() + 3 * DAY)

export function isoWeekNumber(iso) {
  const day = thursday(iso)
  const newYear = Date.UTC(day.getUTCFullYear(), 0, 1)
  return 1 + Math.floor((day - newYear) / (7 * DAY))
}

// "2027-01" for the week of 2026-12-28 (its thursday is January 1st)
export function monthOf(iso) {
  return thursday(iso).toISOString().slice(0, 7)
}

export function mondayOf(date) {
  const day = new Date(
    Date.UTC(date.getFullYear(), date.getMonth(), date.getDate()),
  )
  day.setUTCDate(day.getUTCDate() - ((day.getUTCDay() + 6) % 7))
  return day.toISOString().slice(0, 10)
}

// The selection after setting the weeks between two indexes (both
// included, in any order) to `select`
export function applyRange(selected, from, to, select) {
  const result = [...selected]
  for (let i = Math.min(from, to); i <= Math.max(from, to); ++i) {
    result[i] = select
  }
  return result
}

// Runs of consecutive selected weeks, e.g. "CW 45–47, 50"; the weeks are
// consecutive mondays
export function describeSelection(weeks, selected) {
  const runs = []
  selected.forEach((isSelected, i) => {
    if (!isSelected) return
    const last = runs[runs.length - 1]
    if (last && last.until === i - 1) {
      last.until = i
    } else {
      runs.push({ from: i, until: i })
    }
  })
  if (!runs.length) return ""
  const count = selected.filter(Boolean).length
  const ranges = runs
    .map(({ from, until }) =>
      from === until
        ? isoWeekNumber(weeks[from])
        : `${isoWeekNumber(weeks[from])}–${isoWeekNumber(weeks[until])}`,
    )
    .join(", ")
  return [
    interpolate(gettext("CW %s"), [ranges]),
    count === 1 ? gettext("1 week") : interpolate(gettext("%s weeks"), [count]),
  ].join(", ")
}

/** Show the hours that change when the selection is resized. */
export function describeHours(count, total, weekly) {
  if (!count) return ""
  if (weekly > 0) {
    return interpolate(gettext("%sh in total"), [(weekly * count).toFixed(1)])
  }
  if (total > 0) {
    return interpolate(gettext("%sh per week"), [(total / count).toFixed(1)])
  }
  return ""
}

function monthLabel(month) {
  return new Intl.DateTimeFormat(document.documentElement.lang || undefined, {
    month: "short",
    year: "numeric",
    timeZone: "UTC",
  }).format(utc(`${month}-01`))
}

/** Bind the week calendar and any hours inputs to the form's week selection. */
function initWeeks(select) {
  const options = [...select.options]
  const weeks = options.map((option) => option.value)
  let selected = options.map((option) => option.selected)
  const thisMonday = mondayOf(new Date())

  const widget = document.createElement("div")
  widget.className = "wb-weeks"
  const scroll = document.createElement("div")
  scroll.className = "wb-weeks-scroll"
  scroll.setAttribute("role", "group")
  const label = select.id && document.querySelector(`label[for="${select.id}"]`)
  if (label) {
    label.id ||= `${select.id}-label`
    scroll.setAttribute("aria-labelledby", label.id)
  }
  const summary = document.createElement("div")
  summary.className = "wb-weeks-summary form-text"
  summary.setAttribute("aria-live", "polite")

  const cells = []
  let row = null
  let rowMonth = null
  weeks.forEach((week, index) => {
    const month = monthOf(week)
    if (month !== rowMonth) {
      rowMonth = month
      row = document.createElement("div")
      row.className = "wb-weeks-month"
      const name = document.createElement("span")
      name.className = "wb-weeks-label"
      name.textContent = monthLabel(month)
      row.append(name)
      scroll.append(row)
    }
    const cell = document.createElement("button")
    cell.type = "button"
    cell.className = "wb-week"
    cell.dataset.index = index
    cell.textContent = isoWeekNumber(week)
    cell.title = options[index].textContent
    cell.tabIndex = -1
    if (week === thisMonday) cell.classList.add("wb-week-current")
    row.append(cell)
    cells.push(cell)
  })

  const hoursInput = select.form?.querySelector("[name$='total_hours']")
  const weeklyInput = select.form?.querySelector("[name$='hours_per_week']")

  /** Show the selected weeks and the hours calculated from the active field. */
  const render = () => {
    cells.forEach((cell, i) => {
      cell.setAttribute("aria-pressed", selected[i] ? "true" : "false")
    })
    const text = describeSelection(weeks, selected)
    const count = selected.filter(Boolean).length
    const hours = describeHours(
      count,
      hoursInput?.valueAsNumber,
      weeklyInput?.valueAsNumber,
    )
    summary.textContent =
      [text, hours].filter(Boolean).join(", ") || gettext("No weeks selected.")
  }

  const commit = () => {
    options.forEach((option, i) => {
      option.selected = selected[i]
    })
    select.dispatchEvent(new Event("change", { bubbles: true }))
  }

  // The last selection or deselection, for shift-click
  let anchor = null
  let anchorSelects = true
  let drag = null
  let touched = false

  const focusCell = (index) => {
    for (const cell of cells) cell.tabIndex = -1
    cells[index].tabIndex = 0
    cells[index].focus()
  }

  const toggle = (index, extend) => {
    if (extend && anchor !== null) {
      selected = applyRange(selected, anchor, index, anchorSelects)
    } else {
      anchorSelects = !selected[index]
      selected = applyRange(selected, index, index, anchorSelects)
    }
    anchor = index
    render()
    commit()
  }

  scroll.addEventListener("pointerdown", (e) => {
    const cell = e.target.closest(".wb-week")
    if (!cell || e.button !== 0) return
    // Touch scrolls the calendar, weeks are only tapped there: they toggle
    // on click, which doesn't follow when scrolling
    touched = e.pointerType === "touch"
    if (touched) return
    e.preventDefault()
    const index = Number(cell.dataset.index)
    focusCell(index)
    toggle(index, e.shiftKey)
    if (!e.shiftKey) {
      drag = { start: index, before: selected.slice() }
      // Undo the single toggle, the drag applies the range
      drag.before[index] = !anchorSelects
    }
  })
  scroll.addEventListener("pointerover", (e) => {
    const cell = drag && e.target.closest(".wb-week")
    if (!cell) return
    const index = Number(cell.dataset.index)
    selected = applyRange(drag.before, drag.start, index, anchorSelects)
    render()
  })
  const endDrag = () => {
    if (!drag) return
    drag = null
    commit()
  }
  document.addEventListener("pointerup", endDrag)
  document.addEventListener("pointercancel", endDrag)

  scroll.addEventListener("click", (e) => {
    // Keyboard and touch only, other pointers toggle on pointerdown
    const cell = e.target.closest(".wb-week")
    if (cell && (e.detail === 0 || touched)) {
      const index = Number(cell.dataset.index)
      focusCell(index)
      toggle(index, e.shiftKey)
    }
  })
  scroll.addEventListener("keydown", (e) => {
    const cell = e.target.closest(".wb-week")
    if (!cell) return
    const index = Number(cell.dataset.index)
    const target = {
      ArrowLeft: index - 1,
      ArrowRight: index + 1,
      ArrowUp: index - 4,
      ArrowDown: index + 4,
      Home: 0,
      End: cells.length - 1,
    }[e.key]
    if (target === undefined) return
    e.preventDefault()
    focusCell(Math.max(0, Math.min(target, cells.length - 1)))
  })

  /** Leave one hours value to submit when either field is edited. */
  const updateHours = (event) => {
    const other = event.target === hoursInput ? weeklyInput : hoursInput
    if (other && (event.target.value || event.target.validity.badInput)) {
      other.value = ""
    }
    render()
  }
  hoursInput?.addEventListener("input", updateHours)
  weeklyInput?.addEventListener("input", updateHours)

  // The first selected week or else the current week can be tabbed to
  const start = Math.max(
    0,
    selected.indexOf(true) >= 0
      ? selected.indexOf(true)
      : weeks.indexOf(thisMonday),
  )
  if (cells[start]) cells[start].tabIndex = 0

  select.hidden = true
  // The browser can't point at a hidden field, the server says it's required
  select.required = false
  select.after(widget)
  widget.append(scroll, summary)
  render()

  // Show the selection (or the current week) at the top
  const row0 = cells[start]?.parentElement
  if (row0) scroll.scrollTop = row0.offsetTop - scroll.offsetTop
}

export function initWeeksWidgets(root = document) {
  for (const select of root.querySelectorAll(
    "select[data-weeks]:not(.initialized)",
  )) {
    select.classList.add("initialized")
    initWeeks(select)
  }
}
