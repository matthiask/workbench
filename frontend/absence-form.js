import { follow, on, onLoad, setValue } from "./utils.js"

// Some special cases...
on("click", "[data-hours-button]", (_e, el) => {
  el.blur()
  // Also with a decimal comma (7,5)
  const value = prompt(el.dataset.hoursButton)?.replace(",", ".")
  if (Number.parseFloat(value)) {
    const days = el.closest("form").querySelector("#id_modal-days")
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
  const days = el.closest("form").querySelector("#id_modal-days")
  setValue(days, el.dataset.days)
  days?.focus()
})

onLoad((root) => {
  follow(
    root,
    "#id_modal-starts_on",
    "#id_modal-ends_on",
    (startsOn, endsOn) => {
      if (!endsOn.value) endsOn.value = startsOn.value
    },
  )
  for (const el of root.querySelectorAll(
    "[data-suggested-days]:not(.initialized)",
  )) {
    el.classList.add("initialized")
    initSuggestedDays(el)
  }
})
