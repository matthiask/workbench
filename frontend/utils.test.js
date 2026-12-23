import assert from "node:assert/strict"
import { test } from "node:test"

import { findAll, restateDate } from "./utils.js"

const template = "Zeitraum 01.12.2026 - 31.12.2026, zahlbar bis {due_on}."

test("restateDate leaves other dates in the text alone", () => {
  let text = template.replace("{due_on}", "16.12.2026")
  // Typing 18 passes the 1st, which is another date in the text
  for (const [from, to] of [
    ["2026-12-16", "2026-12-01"],
    ["2026-12-01", "2026-12-18"],
  ]) {
    text = restateDate(text, template, "{due_on}", from, to)
  }
  assert.equal(
    text,
    "Zeitraum 01.12.2026 - 31.12.2026, zahlbar bis 18.12.2026.",
  )
})

test("restateDate follows in edited texts", () => {
  assert.equal(
    restateDate(
      "Hallo! Zahlung: zahlbar bis 16.12.2026, danke.",
      template,
      "{due_on}",
      "2026-12-16",
      "2026-12-18",
    ),
    "Hallo! Zahlung: zahlbar bis 18.12.2026, danke.",
  )
  // Somebody else's date
  assert.equal(
    restateDate(
      "Lieferung am 16.12.2026",
      template,
      "{due_on}",
      "2026-12-16",
      "2026-12-18",
    ),
    "Lieferung am 16.12.2026",
  )
})

test("findAll includes the root, e.g. an added row", () => {
  const row = {
    matches: (selector) => selector === "[data-autofill]",
    querySelectorAll: () => ["child"],
  }
  assert.deepEqual(findAll(row, "[data-autofill]"), [row, "child"])
  assert.deepEqual(findAll(row, "select"), ["child"])
  // The document has no matches()
  const root = { querySelectorAll: () => ["child"] }
  assert.deepEqual(findAll(root, "select"), ["child"])
})
