import assert from "node:assert/strict"
import { test } from "node:test"

import {
  applyRange,
  describeSelection,
  isoWeekNumber,
  mondayOf,
  monthOf,
} from "./weeks.js"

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
    "KW 49, 1 week",
  )
  assert.equal(
    describeSelection(weeks, [true, true, false, true, true, true]),
    "KW 49–50, 52–1, 5 weeks",
  )
})
