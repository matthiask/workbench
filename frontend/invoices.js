import {
  formatCurrency,
  invoiceTotals,
  lineAmount,
  lineThirdPartyCosts,
} from "./amounts.js"
import { showPercentages } from "./percentages.js"
import {
  daysLater,
  follow,
  on,
  onLoad,
  restateDate,
  setValue,
} from "./utils.js"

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
function updateInvoiceService(row) {
  const hours = row.querySelector("[data-hours]:not([type=radio])")
  const cost = row.querySelector("[data-cost]:not([type=radio])")
  const value = (input) => Number.parseFloat(input.value || "0") || 0
  const amount = lineAmount({
    rate: value(row.querySelector("[data-rate]")),
    hours: value(hours),
    cost: value(cost),
  })
  row.querySelector("[data-amount]").textContent = formatCurrency(amount)
  row.querySelector("[data-nothing-invoiced]").hidden = !(
    amount === 0 && "somethingToInvoice" in row.dataset
  )
  // The third party costs of the source, at most the cost
  const source = row.querySelector("input[type=radio]:checked")
  const thirdPartyCosts = lineThirdPartyCosts(
    Number.parseFloat(source?.dataset.thirdPartyCosts) || 0,
    value(cost),
  )
  row.querySelector("output[data-third-party-costs]").textContent =
    formatCurrency(thirdPartyCosts)
  row.querySelector("[data-third-party-costs-note]").hidden = !thirdPartyCosts
  return { amount, thirdPartyCosts }
}

function updateInvoiceTotals(form) {
  const lines = []
  for (const row of form.querySelectorAll("[data-invoice-service]")) {
    const line = updateInvoiceService(row)
    if (row.querySelector("[name=selected_services]").checked) {
      lines.push(line)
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
  const { subtotal, thirdPartyCosts, totalExclTax, tax, total } = invoiceTotals(
    lines,
    {
      discount: read("#id_discount"),
      downPayments,
      taxRate,
    },
  )
  const write = (sel, value) => {
    const el = form.querySelector(sel)
    if (el) el.textContent = formatCurrency(value)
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
  write("[data-down-payments]", 0 - downPayments)
  write("[data-total-excl-tax]", totalExclTax)
  write("[data-tax]", tax)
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

onLoad((root) => {
  follow(root, "#id_invoiced_on", "#id_due_on", (invoicedOn, dueOn) => {
    dueOn.value = daysLater(invoicedOn.value, 14)
  })
  // Sending invoices: the text states the due date
  let stated = root.querySelector("#id_modal-due_on")?.value
  follow(root, "#id_modal-due_on", "#id_modal-body", (dueOn, body) => {
    if (!dueOn.value) return
    if (stated) {
      body.value = restateDate(
        body.value,
        body.dataset.template,
        "{due_on}",
        stated,
        dueOn.value,
      )
    }
    stated = dueOn.value
  })
  // The mail of recurring invoices only matters when sending them by email
  for (const form of root.querySelectorAll(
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
})

// Proposes the mail of recurring invoices again for the values in the form,
// see recurring_invoice_mail_proposal()
on("click", "[data-mail-proposal]", async (e, el) => {
  e.preventDefault()
  const form = el.closest("form")
  const value = (name) => form.querySelector(`[name='${name}']`)?.value || ""
  const params = new URLSearchParams(
    ["customer", "contact", "owned_by", "title", "send_to"].map((name) => [
      name,
      value(name),
    ]),
  )
  const response = await fetch(`${el.dataset.mailProposal}?${params}`)
  if (!response.ok) return
  const data = await response.json()
  const field = (name) => form.querySelector(`[name='${name}']`)
  // The first suggestion if there was no recipient
  if (!value("send_to")) setValue(field("send_to"), data.send_to)
  setValue(field("mail_subject"), data.subject)
  setValue(field("mail_body"), data.body)
  // Lets the textarea grow, see forms.js
  field("mail_body")?.dispatchEvent(new Event("input", { bubbles: true }))
})
