import { $, on, onLoad, setValue } from "./utils.js"

on("click", "[data-multiply-cost]", (e, el) => {
  e.preventDefault()
  const factor = Number.parseFloat(el.dataset.multiplyCost)
  const tpc = Number.parseFloat($("#id_modal-third_party_costs")?.value)
  const cost = $("#id_modal-cost")

  if (tpc && factor) {
    setValue(cost, (factor * tpc).toFixed(2))
    cost.focus()
  }
})

on("click", "[data-convert]", async () => {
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
})
