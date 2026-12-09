import assert from "node:assert/strict"
import { test } from "node:test"

import { scaleValues } from "./utils.js"

const days = (from, until) => {
  const list = []
  for (let d = new Date(from); d <= until; d.setDate(d.getDate() + 1)) {
    list.push(new Date(d))
  }
  return list
}

test("The scale has a tick per week, also when months and weeks repeat a year later", () => {
  const scale = scaleValues(
    days(new Date(2026, 10, 30), new Date(2027, 11, 12)),
  )
  const at = (y, m, d) =>
    scale.find((e) => e.date.getTime() === new Date(y, m, d).getTime())

  assert.equal(scale.length, 54)
  assert.deepEqual(
    [at(2026, 10, 30).week, at(2026, 10, 30).month, at(2026, 10, 30).year],
    [49, 10, 2026],
  )
  assert.deepEqual(
    [at(2027, 10, 1).week, at(2027, 10, 1).month, at(2027, 10, 1).year],
    [44, 10, ""],
  )
  assert.equal(at(2027, 11, 6).week, 49)
  assert.equal(at(2026, 11, 7).month, 11)
  assert.equal(at(2026, 11, 14).month, "")
})
