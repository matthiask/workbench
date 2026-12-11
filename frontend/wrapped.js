import { $ } from "./utils.js"

// Workbench Wrapped (logbook/wrapped.html): one card at a time, tap the
// right side or press → to continue, the left side or ← to go back
function initWrapped() {
  const root = $("[data-wrapped]")
  if (!root) return

  const cards = [...root.querySelectorAll(".wb-wrapped-card")]
  const progress = root.querySelector(".wb-wrapped-progress")
  const segments = cards.map(() => {
    const segment = document.createElement("span")
    progress.append(segment)
    return segment
  })
  let current = 0

  const show = (index) => {
    current = Math.max(0, Math.min(cards.length - 1, index))
    cards.forEach((card, i) => {
      card.classList.toggle("is-active", i === current)
    })
    segments.forEach((segment, i) => {
      segment.classList.toggle("is-done", i <= current)
    })
  }

  root.addEventListener("click", (e) => {
    if (e.target.closest("a, button")) return
    const { left, width } = root.getBoundingClientRect()
    show(current + (e.clientX - left < width / 3 ? -1 : 1))
  })
  document.addEventListener("keydown", (e) => {
    if (e.target.closest("input, textarea, select")) return
    // Space still presses focused buttons and links
    const space = e.key === " " && !e.target.closest("button, a")
    if (e.key === "ArrowRight" || space) {
      e.preventDefault()
      show(current + 1)
    } else if (e.key === "ArrowLeft") {
      show(current - 1)
    }
  })

  const sayings = [...root.querySelectorAll(".wb-wrapped-saying")]
  let saying = 0
  root.querySelector("[data-wrapped-saying]")?.addEventListener("click", () => {
    sayings[saying].hidden = true
    saying = (saying + 1) % sayings.length
    sayings[saying].hidden = false
  })
  root
    .querySelector("[data-wrapped-restart]")
    ?.addEventListener("click", () => show(0))

  show(0)
}

initWrapped()
