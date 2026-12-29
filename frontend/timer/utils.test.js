import assert from "node:assert/strict"
import { test } from "node:test"

import {
  arrange,
  breakFields,
  breakTooShort,
  colorClass,
  comboboxEntries,
  findService,
  formatDate,
  formatTime,
  freeSpot,
  oncePerActivity,
  parseTimeInput,
  position,
  prettyDuration,
  runningTitle,
} from "./utils.js"

test("dates and times are local, also after midnight", () => {
  const tz = process.env.TZ
  process.env.TZ = "Europe/Zurich"
  try {
    const d = new Date("2021-10-19T00:30:00+02:00")
    assert.equal(formatDate(d), "2021-10-19")
    assert.equal(formatTime(d), "00:30")
  } finally {
    if (tz === undefined) delete process.env.TZ
    else process.env.TZ = tz
  }
})

test("breaks are local and can't span midnight", () => {
  const tz = process.env.TZ
  process.env.TZ = "Europe/Zurich"
  try {
    const startedAt = new Date("2021-10-18T12:00:00+02:00").getTime() / 1000
    assert.deepEqual(
      breakFields(startedAt, new Date("2021-10-18T12:45:00+02:00")),
      { day: "2021-10-18", starts_at: "12:00", ends_at: "12:45" },
    )
    // Started yesterday, saved today: not today 12:00-14:00
    assert.equal(
      breakFields(startedAt, new Date("2021-10-19T14:00:00+02:00")),
      null,
    )
  } finally {
    if (tz === undefined) delete process.env.TZ
    else process.env.TZ = tz
  }
})

test("breaks within a minute are too short to save", () => {
  const startedAt = new Date("2021-10-18T12:00:10+02:00").getTime() / 1000
  const fields = (end) => breakFields(startedAt, new Date(end))
  assert.equal(breakTooShort(fields("2021-10-18T12:00:50+02:00")), true)
  assert.equal(breakTooShort(fields("2021-10-18T12:01:05+02:00")), false)
})

test("time input: h:m:s, m:s, seconds or hours with decimals", () => {
  assert.equal(parseTimeInput("1:02:03"), 3723)
  assert.equal(parseTimeInput("2:30"), 150)
  assert.equal(parseTimeInput(" 600 "), 600)
  assert.equal(parseTimeInput("1.5"), 5400)
  assert.equal(parseTimeInput("1,5"), 5400)
  assert.equal(parseTimeInput(".25"), 900)
  for (const input of ["-600", "-1.5", "0:-5", "1h", "abc", "", "1.5.2"]) {
    assert.ok(Number.isNaN(parseTimeInput(input)), input)
  }
})

test("positions snap to the grid and aren't limited to the window", () => {
  assert.deepEqual(position({ left: 1704, top: 2399 }), { x: 1700, y: 2390 })
  assert.deepEqual(position({ left: -30, top: undefined }), { x: 0, y: 0 })
})

test("dark colors get white text, light colors dark text", () => {
  assert.equal(colorClass(null), "")
  assert.equal(colorClass("#ffffff"), "")
  assert.equal(colorClass("#FFFFFF"), "")
  assert.equal(colorClass("#1a237e"), "has-color has-dark-color")
  assert.equal(colorClass("#8b0000"), "has-color has-dark-color")
  assert.equal(colorClass("#ffd54f"), "has-color")
  assert.equal(colorClass("#90caf9"), "has-color")
  // Unknown formats keep the dark text
  assert.equal(colorClass("red"), "has-color")
})

test("durations", () => {
  assert.equal(prettyDuration(0), "0:00")
  assert.equal(prettyDuration(59.2), "1:00")
  assert.equal(prettyDuration(3725), "1:02:05")
})

test("new activities go to the first free spot", () => {
  const visible = { left: 0, top: 0, right: 1000, bottom: 600 }
  const size = { width: 286, height: 250 }
  assert.deepEqual(freeSpot(visible, [], size), { left: 0, top: 0 })
  // Next to an activity in the top left corner, with a gap
  const first = { left: 20, top: 20, right: 306, bottom: 270 }
  assert.deepEqual(freeSpot(visible, [first], size), { left: 310, top: 0 })
  // Below the first row if it's full
  const row = [0, 310, 620].map((left) => ({
    left,
    top: 0,
    right: left + 286,
    bottom: 250,
  }))
  assert.deepEqual(freeSpot(visible, row, size), { left: 0, top: 260 })
})

test("without room, new activities overlap others least", () => {
  const visible = { left: 0, top: 0, right: 400, bottom: 300 }
  const size = { width: 286, height: 250 }
  const full = { left: 0, top: 0, right: 300, bottom: 300 }
  assert.deepEqual(freeSpot(visible, [full], size), { left: 110, top: 0 })
})

test("a visible area smaller than an activity still has a spot", () => {
  const visible = { left: 15, top: 5, right: 100, bottom: 100 }
  assert.deepEqual(freeSpot(visible, [], { width: 286, height: 250 }), {
    left: 20,
    top: 10,
  })
})

test("arranging lays out activities in rows in reading order", () => {
  const items = [
    { id: "c", left: 900, top: 500, width: 286, height: 170 },
    { id: "a", left: 50, top: 30, width: 286, height: 250 },
    { id: "b", left: 1700, top: 40, width: 286, height: 250 },
  ]
  assert.deepEqual(arrange(items, { left: 20, top: 20, right: 700 }), {
    a: { left: 20, top: 20 },
    b: { left: 310, top: 20 },
    c: { left: 20, top: 280 },
  })
  // The next row starts on the first line of the grid after the tallest
  const tall = items.map((i) => ({ ...i, height: 251 }))
  assert.equal(arrange(tall, { left: 20, top: 20, right: 700 }).c.top, 280)
  // At least one per row, even if the row is too narrow
  assert.deepEqual(arrange(items, { left: 0, top: 0, right: 100 }), {
    a: { left: 0, top: 0 },
    b: { left: 0, top: 260 },
    c: { left: 0, top: 520 },
  })
})

test("findService finds a service in the groups of offers", () => {
  const groups = [
    { label: "Not offered yet", options: [{ label: "Support", value: 3 }] },
    { label: "Offer", options: [{ label: "Design", value: 5 }] },
  ]
  assert.deepEqual(findService(groups, 5), { label: "Design", value: 5 })
  assert.equal(findService(groups, 7), null)
  assert.equal(findService([], 5), null)
})

test("comboboxEntries finds all words in the group and the option", () => {
  const groups = [
    { label: "Not offered yet", options: [{ label: "Support", value: 3 }] },
    {
      label: "Website",
      options: [
        { label: "Design", value: 5 },
        { label: "Programming", value: 6 },
      ],
    },
  ]
  const empty = { label: "---------", value: null }
  assert.deepEqual(comboboxEntries(groups, "website des", { empty }), [
    { header: "Website" },
    { option: { label: "Design", value: 5 } },
  ])
  // Browsing offers clearing the value
  assert.deepEqual(comboboxEntries(groups, " ", { empty }).slice(0, 3), [
    { option: empty },
    { header: "Not offered yet" },
    { option: { label: "Support", value: 3 } },
  ])
  assert.deepEqual(comboboxEntries(groups, "nothing"), [])
  // Options without groups
  assert.deepEqual(
    comboboxEntries([{ label: "2026-0001 Beispiel AG", value: 1 }], "beisp"),
    [{ option: { label: "2026-0001 Beispiel AG", value: 1 } }],
  )
})

test("the page title shows the running activity and its time", () => {
  const project = { label: "2026-0001-03 Beispiel AG: Website", value: 3 }
  assert.equal(
    runningTitle({ title: "Support", project, seconds: 3725 }, "Timer"),
    "1:02:05 Support – Timer",
  )
  // The project without its code, like the activity's title
  assert.equal(
    runningTitle({ title: "", project, seconds: 59 }, "Timer"),
    "0:59 Beispiel AG: Website – Timer",
  )
  assert.equal(runningTitle({ seconds: 60 }, "Timer"), "1:00 – Timer")
})

test("activities are sent once while the request is running", async () => {
  const sent = []
  let finish
  const send = oncePerActivity((_dispatch, activity) => {
    sent.push(activity.id)
    return new Promise((resolve, reject) => {
      finish = activity.fails ? reject : resolve
    })
  })
  const first = send(null, { id: 1 })
  await send(null, { id: 1 })
  assert.deepEqual(sent, [1])
  finish()
  await first

  // Again afterwards, also after an error
  const failing = send(null, { id: 1, fails: true })
  finish(new Error("offline"))
  await assert.rejects(failing)
  send(null, { id: 1 })
  assert.deepEqual(sent, [1, 1, 1])
})
