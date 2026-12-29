import assert from "node:assert/strict"
import { test } from "node:test"
import {
  formatCurrency,
  invoiceTotals,
  lineAmount,
  lineThirdPartyCosts,
  offerTotals,
  percentageAmount,
  percentageOf,
  roundToFiveCents,
  serviceProgress,
  totalInclTax,
} from "./amounts.js"

test("rounds to 5 cents", () => {
  assert.equal(roundToFiveCents(10.02).toFixed(2), "10.00")
  assert.equal(roundToFiveCents(10.03).toFixed(2), "10.05")
  assert.equal(roundToFiveCents(0), 0)
  assert.equal(roundToFiveCents(-10.03).toFixed(2), "-10.05")
  // Halves are rounded up (away from zero) like on the server
  assert.equal(totalInclTax(275, 8.1).toFixed(2), "297.30")
  assert.equal(totalInclTax(-275, 8.1).toFixed(2), "-297.30")
})

test("formats amounts", () => {
  assert.equal(formatCurrency(1234567.5), "1’234’567.50")
  assert.equal(formatCurrency(0), "0.00")
})

test("line amounts and third party costs", () => {
  assert.equal(lineAmount({ rate: 150, hours: 7.5, cost: 20 }), 1145)
  assert.equal(lineThirdPartyCosts(50, 30), 30)
  assert.equal(lineThirdPartyCosts(10, 30), 10)
})

test("total incl. tax is rounded to 5 cents", () => {
  assert.equal(totalInclTax(100, 0), 100)
  assert.equal(totalInclTax(100, 8.1).toFixed(2), "108.10")
  assert.equal(totalInclTax(123.45, 8.1).toFixed(2), "133.45")
})

test("offer totals leave out optional services", () => {
  const totals = offerTotals(
    [
      { amount: 1000, cost: 100, thirdPartyCosts: 40, optional: false },
      { amount: 500, cost: 0, thirdPartyCosts: 0, optional: false },
      { amount: 300, cost: 0, thirdPartyCosts: 0, optional: true },
      // third party costs count at most with the cost
      { amount: 200, cost: 50, thirdPartyCosts: 80, optional: false },
    ],
    { discount: 100, taxRate: 8.1 },
  )
  assert.equal(totals.subtotal, 1700)
  assert.equal(totals.optionalTotal, 300)
  assert.equal(totals.exclThirdPartyCosts, 1700 - 40 - 50)
  assert.equal(totals.totalExclTax, 1600)
  assert.equal(totals.total.toFixed(2), "1729.60")
  assert.equal(totals.tax.toFixed(2), "129.60")
})

test("an offer without services", () => {
  const totals = offerTotals([], { discount: 0, taxRate: 0 })
  assert.deepEqual(totals, {
    subtotal: 0,
    optionalTotal: 0,
    exclThirdPartyCosts: 0,
    totalExclTax: 0,
    tax: 0,
    total: 0,
  })
})

test("invoice totals deduct discount and down payments", () => {
  const totals = invoiceTotals(
    [
      { amount: 660, thirdPartyCosts: 0 },
      { amount: 340, thirdPartyCosts: 25 },
    ],
    { discount: 50, downPayments: 200, taxRate: 8.1 },
  )
  assert.equal(totals.subtotal, 1000)
  assert.equal(totals.thirdPartyCosts, 25)
  assert.equal(totals.totalExclTax, 750)
  assert.equal(totals.total.toFixed(2), "810.75")
  assert.equal(totals.tax.toFixed(2), "60.75")
})

test("percentages of a base", () => {
  assert.equal(percentageAmount(1000, 10).toFixed(2), "100.00")
  assert.equal(percentageAmount(333, 10).toFixed(2), "33.30")
  assert.equal(percentageAmount(1234.56, 7.5).toFixed(2), "92.60")
  assert.equal(percentageOf(100, 1000), "10.0")
  assert.equal(percentageOf(33.3, 333), "10.0")
  assert.equal(percentageOf(0, 1000), "")
  assert.equal(percentageOf(100, 0), "")
  assert.equal(percentageOf(Number.NaN, 1000), "")
})

test("service progress without hours", () => {
  const { bars, numbers } = serviceProgress({
    logged_hours: 0,
    service_hours: 0,
    surcharge: 0,
  })
  assert.deepEqual(bars, [])
  assert.equal(numbers, "0.0h / 0.0h")
})

test("service progress below the budget", () => {
  const { bars, numbers } = serviceProgress({
    logged_hours: 5,
    service_hours: 10,
    surcharge: 0,
  })
  assert.deepEqual(bars, [{ className: "progress-bar bg-success", width: 50 }])
  assert.equal(numbers, "5.0h / 10.0h")
})

test("service progress with surcharge crossing 75% and 100%", () => {
  const { bars, numbers } = serviceProgress({
    logged_hours: 5,
    service_hours: 10,
    surcharge: 7.5,
  })
  // 50% own, 125% with the surcharge, scaled to fit
  assert.deepEqual(
    bars.map((bar) => bar.className),
    [
      "progress-bar bg-success",
      "progress-bar bg-success wb-surcharge",
      "progress-bar bg-caveat wb-surcharge",
      "progress-bar bg-danger wb-surcharge",
    ],
  )
  const widths = bars.map((bar) => bar.width)
  assert.equal(Math.round(widths.reduce((a, b) => a + b)), 100)
  assert.equal(numbers, "5.0h +7.5h / 10.0h")
})
