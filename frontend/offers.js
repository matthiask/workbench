import { sortableForms } from "./formsets.js"
import { showPercentages } from "./percentages.js"
import { daysLater, follow, onLoad } from "./utils.js"

onLoad((root) => {
  follow(root, "#id_offered_on", "#id_valid_until", (offeredOn, validUntil) => {
    validUntil.value = daysLater(offeredOn.value, 59)
  })

  // The services and totals of offers: optional services don't count towards
  // the total, the total incl. tax is rounded to 5 cents like
  // Offer._calculate_total(). The project's services without offer are
  // hidden rows which can be added (and removed again).
  for (const form of root.querySelectorAll(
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
})
