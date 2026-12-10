import { percentageAmount, percentageOf } from "./amounts.js"
import { on, setValue } from "./utils.js"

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
  const amount = percentageAmount(base, percentage)
  setValue(target, amount.toFixed(2), { change: true })
  target.dispatchEvent(new Event("input", { bubbles: true }))
}

export function showPercentages() {
  for (const input of document.querySelectorAll("[data-percentage]")) {
    // Don't overwrite what's being typed
    if (input === document.activeElement) continue
    const target = document.querySelector(input.dataset.percentage)
    const amount = Number.parseFloat(target?.value)
    const base = percentageBase(input)
    input.value = percentageOf(amount, base)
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
