// Calculations of the forms with amounts, without the DOM

// Rounded to 5 cents like Offer._calculate_total() and
// Invoice._calculate_total(): halves away from zero. The amounts are floats,
// 275 + 8.1% is slightly less than 297.275
export const roundToFiveCents = (value) =>
  (Math.sign(value) * Math.round(Number((Math.abs(value) * 20).toFixed(6)))) /
  20

// Like currency() in workbench/tools/formats.py
export const formatCurrency = (value) =>
  value
    .toLocaleString("en-US", {
      minimumFractionDigits: 2,
      maximumFractionDigits: 2,
    })
    .replace(/,/g, "’")

// The amount of a service or a line of an invoice
export const lineAmount = ({ rate, hours, cost }) => rate * hours + cost

// What we pay others for a line, at most its cost
export const lineThirdPartyCosts = (thirdPartyCosts, cost) =>
  Math.min(thirdPartyCosts, cost)

export const totalInclTax = (totalExclTax, taxRate) =>
  roundToFiveCents(totalExclTax * (1 + taxRate / 100))

// The services of an offer ({amount, cost, thirdPartyCosts, optional}):
// optional services don't count towards the total. exclThirdPartyCosts is the
// base of percentage discounts.
export function offerTotals(services, { discount, taxRate }) {
  let subtotal = 0
  let optionalTotal = 0
  let exclThirdPartyCosts = 0
  for (const { amount, cost, thirdPartyCosts, optional } of services) {
    if (optional) {
      optionalTotal += amount
    } else {
      subtotal += amount
      exclThirdPartyCosts += amount - lineThirdPartyCosts(thirdPartyCosts, cost)
    }
  }
  const totalExclTax = subtotal - discount
  const total = totalInclTax(totalExclTax, taxRate)
  return {
    subtotal,
    optionalTotal,
    exclThirdPartyCosts,
    totalExclTax,
    tax: total - totalExclTax,
    total,
  }
}

// The selected lines of an invoice ({amount, thirdPartyCosts})
export function invoiceTotals(lines, { discount, downPayments, taxRate }) {
  let subtotal = 0
  let thirdPartyCosts = 0
  for (const line of lines) {
    subtotal += line.amount
    thirdPartyCosts += line.thirdPartyCosts
  }
  const totalExclTax = subtotal - discount - downPayments
  const total = totalInclTax(totalExclTax, taxRate)
  return {
    subtotal,
    thirdPartyCosts,
    totalExclTax,
    tax: total - totalExclTax,
    total,
  }
}

// x% of a base, rounded to 5 cents
export const percentageAmount = (base, percentage) =>
  roundToFiveCents((base * percentage) / 100)

// An amount as percentage of a base, "" without both
export const percentageOf = (amount, base) =>
  !amount || !base ? "" : ((amount / base) * 100).toFixed(1)

// The bars of a service's progress: its own logged hours and the surcharge
// (logged on other services), segments end at 75% and 100%
export function serviceProgress({ logged_hours, service_hours, surcharge }) {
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
  const bars = points.slice(1).map((b, i) => {
    const a = points[i]
    return {
      className: `progress-bar ${a < 75 ? "bg-success" : a < 100 ? "bg-caveat" : "bg-danger"}${a >= own ? " wb-surcharge" : ""}`,
      width: f * (b - a),
    }
  })
  const numbers = `${logged_hours.toFixed(1)}h${surcharge ? ` +${surcharge.toFixed(1)}h` : ""} / ${service_hours.toFixed(1)}h`
  return { bars, numbers }
}
