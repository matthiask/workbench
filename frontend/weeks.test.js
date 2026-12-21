import assert from "node:assert/strict"
import { test } from "node:test"

import {
  applyRange,
  describeHours,
  describeSelection,
  isoWeekNumber,
  mondayOf,
  monthOf,
} from "./weeks.js"

/** The dialog and the planning grid recalculate the same value on resize. */
test("describeHours keeps the entered hours fixed", () => {
  assert.equal(describeHours(3, 15), "5.0h per week")
  assert.equal(describeHours(4, 15), "3.8h per week")
  assert.equal(describeHours(4, undefined, 2.3), "9.2h in total")
  assert.equal(describeHours(4, "6.9", "2.3"), "9.2h in total")
  assert.equal(describeHours(0, 15, 5), "")
  assert.equal(describeHours(3), "")
})

test("ISO week numbers and months follow the thursday", () => {
  assert.equal(isoWeekNumber("2026-12-28"), 53)
  assert.equal(isoWeekNumber("2027-01-04"), 1)
  assert.equal(isoWeekNumber("2024-12-30"), 1)
  assert.equal(monthOf("2024-12-30"), "2025-01")
  assert.equal(monthOf("2026-11-30"), "2026-12")
  assert.equal(monthOf("2026-11-23"), "2026-11")
})

test("mondayOf", () => {
  assert.equal(mondayOf(new Date(2026, 11, 4)), "2026-11-30")
  assert.equal(mondayOf(new Date(2026, 11, 6)), "2026-11-30")
  assert.equal(mondayOf(new Date(2026, 11, 7)), "2026-12-07")
})

test("applyRange sets the weeks in between, in any direction", () => {
  const none = [false, false, false, false, false]
  assert.deepEqual(applyRange(none, 3, 1, true), [
    false,
    true,
    true,
    true,
    false,
  ])
  assert.deepEqual(applyRange([true, true, true], 1, 1, false), [
    true,
    false,
    true,
  ])
  // The original is left alone
  assert.deepEqual(none, [false, false, false, false, false])
})

test("describeSelection lists runs of weeks", () => {
  const weeks = [
    "2026-11-30",
    "2026-12-07",
    "2026-12-14",
    "2026-12-21",
    "2026-12-28",
    "2027-01-04",
  ]
  assert.equal(
    describeSelection(
      weeks,
      weeks.map(() => false),
    ),
    "",
  )
  assert.equal(
    describeSelection(weeks, [true, false, false, false, false, false]),
    "CW 49, 1 week",
  )
  assert.equal(
    describeSelection(weeks, [true, true, false, true, true, true]),
    "CW 49–50, 52–1, 5 weeks",
  )
})
