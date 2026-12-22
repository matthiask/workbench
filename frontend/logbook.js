import { serviceProgress } from "./amounts.js"
import { on, onLoad, setValue } from "./utils.js"

// The fields of the form of ``el``: a dialog above a dialog shown as a page
// has the same IDs
const within = (el) => {
  const form = el.closest("form")
  return (sel) => form.querySelector(sel)
}

on("click", "[data-multiply-cost]", (e, el) => {
  e.preventDefault()
  const $ = within(el)
  const factor = Number.parseFloat(el.dataset.multiplyCost)
  const tpc = Number.parseFloat($("#id_modal-third_party_costs")?.value)
  const cost = $("#id_modal-cost")

  if (tpc && factor) {
    setValue(cost, (factor * tpc).toFixed(2))
    cost.focus()
  }
})

on("click", "[data-convert]", async (_e, el) => {
  const $ = within(el)
  const params = new URLSearchParams()
  params.append("day", $("#id_modal-rendered_on").value)
  params.append("currency", $("#id_modal-expense_currency").value)
  params.append("cost", $("#id_modal-expense_cost").value)

  const data = await (await fetch(`/expenses/convert/?${params}`)).json()
  if (data.error) {
    alert(data.error)
  } else {
    setValue($("#id_modal-third_party_costs"), data.cost)
  }
})

on("click", "[data-new-service]", (e, el) => {
  e.preventDefault()
  const $ = within(el)
  el.classList.add("invisible")

  // Reset the service dropdown and emit a change event for the progress
  // bar update.
  setValue($("#id_modal-service"), "", { change: true })

  // Show the new-service fields and focus the first input element.
  const container = $("#new-service")
  container.classList.remove("d-none")
  container.querySelector("input").focus()
})

on("click", "[data-foreign-currency]", (e, el) => {
  e.preventDefault()
  const $ = within(el)
  el.classList.add("invisible")
  $("#foreign-currency").classList.remove("d-none")
  $("#id_modal-are_expenses").checked = true
})

onLoad((root) => {
  // The logged hours form has a nice progress bar showing the percentage for
  // each service, see the bar template tag in workbench/templatetags/workbench.py
  for (const el of root.querySelectorAll("[data-service-progress]")) {
    const select = el.querySelector("select")
    const progress = el.querySelector(".progress")
    const numbers = el.querySelector("[data-numbers]")
    const all = JSON.parse(el.querySelector("script").textContent)

    const update = () => {
      const data = all[select.value] || {
        logged_hours: 0,
        service_hours: 0,
        surcharge: 0,
      }
      const { bars, numbers: text } = serviceProgress(data)
      progress.replaceChildren(
        ...bars.map(({ className, width }) => {
          const bar = document.createElement("div")
          bar.className = className
          bar.setAttribute("role", "progressbar")
          bar.style.width = `${width}%`
          return bar
        }),
      )
      numbers.textContent = text
    }

    update()
    select.addEventListener("change", update)
  }
})
