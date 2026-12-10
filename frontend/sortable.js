// SortableJS is a chunk of its own, loaded where something is sortable
export async function createSortable(el, options) {
  const { default: Sortable } = await import("sortablejs")
  return Sortable.create(el, options)
}

function initSortableLists() {
  // The services of an offer on the project page, in the order of the items
  // of the containers; moved into the offer of the first one when moving
  const saveOrder = async (containers, { move = false } = {}) => {
    const body = new FormData()
    for (const container of containers) {
      for (const item of container.querySelectorAll("[data-sortable-item]")) {
        body.append("ids", item.dataset.sortableItem)
      }
    }
    if (move) body.append("offer", containers[0].dataset.sortableOffer)
    const response = await fetch(containers[0].dataset.sortableUrl, {
      method: "POST",
      body,
      headers: {
        "X-CSRFToken": document.cookie.match(/\bcsrftoken=([^;]+)/)[1],
      },
    })
    if (response.ok) {
      window.location.reload()
    } else {
      alert((await response.text()) || `${response.status}`)
      window.location.reload()
    }
  }

  const containers = document.querySelectorAll("[data-sortable-container]")
  for (const container of containers) {
    const group = container.dataset.sortableGroup
    createSortable(container, {
      draggable: "[data-sortable-item]",
      handle: "[data-sortable-grabber]",
      // Services (not headings) move between offers
      group: group && {
        name: group,
        put: (to, _from, dragged) =>
          !to.el.hasAttribute("data-sortable-no-put") &&
          !dragged.dataset.sortableItem.startsWith("heading-"),
      },
      async onEnd(e) {
        if (e.from === e.to && e.oldIndex === e.newIndex) return
        await saveOrder([e.to], { move: e.from !== e.to })
      },
    })
  }

  // All services not offered yet into an offer, after its own
  for (const button of document.querySelectorAll("[data-move-services-to]")) {
    button.addEventListener("click", () => {
      const find = (offer) =>
        [...containers].find((c) => c.dataset.sortableOffer === offer)
      const target = find(button.dataset.moveServicesTo)
      const source = find("")
      if (target && source) saveOrder([target, source], { move: true })
    })
  }

  // Number fields which are renumbered in the order they are dragged into
  for (const form of document.querySelectorAll("[data-renumber]")) {
    const container = form.querySelector(".widget--numberinput")?.parentElement
    if (!container) continue
    createSortable(container, {
      draggable: ".widget--numberinput",
      onEnd() {
        container
          .querySelectorAll(".widget--numberinput input")
          .forEach((input, index) => {
            input.value = index + 1
          })
      },
    })
  }
}

function initSortableTables() {
  for (const table of document.querySelectorAll("table[data-sortable]")) {
    const tbody = table.querySelector("tbody")
    const headers = [...table.querySelectorAll("thead th")]

    const parseVal = (cell) => {
      const raw = cell.dataset.sortValue ?? cell.textContent.trim()
      if (!raw) return null
      const num = Number.parseFloat(raw.replace(/[^0-9.-]/g, ""))
      return Number.isNaN(num) ? raw.toLowerCase() : num
    }

    const setIndicator = (th, direction) => {
      th.querySelector(".sort-indicator")?.remove()
      const indicator = document.createElement("span")
      indicator.className = "sort-indicator ms-1 opacity-50"
      indicator.textContent =
        direction === "asc" ? "▲" : direction === "desc" ? "▼" : "⇅"
      if (direction) indicator.classList.remove("opacity-50")
      th.appendChild(indicator)
    }

    let initialTh = null

    for (const th of headers) {
      if (th.hasAttribute("data-no-sort")) continue

      th.style.cursor = "pointer"
      if (th.dataset.sortInitial) {
        th.dataset.sort = th.dataset.sortInitial === "desc" ? "asc" : "desc"
        setIndicator(th, null)
        initialTh = th
      } else {
        setIndicator(th, null)
      }

      const colIndex = headers.indexOf(th)
      th.addEventListener("click", () => {
        const defaultDesc = th.dataset.sortDefault === "desc"
        const currentSort = th.dataset.sort
        const asc = currentSort ? currentSort === "desc" : !defaultDesc

        for (const h of headers) {
          if (h.hasAttribute("data-no-sort")) continue
          delete h.dataset.sort
          setIndicator(h, null)
        }

        th.dataset.sort = asc ? "asc" : "desc"
        setIndicator(th, asc ? "asc" : "desc")

        const absSort = th.hasAttribute("data-sort-abs")
        const sorted = Array.from(tbody.querySelectorAll("tr")).sort((a, b) => {
          let aVal = parseVal(a.cells[colIndex])
          let bVal = parseVal(b.cells[colIndex])
          if (aVal === null) return 1
          if (bVal === null) return -1
          if (typeof aVal === "number" && typeof bVal === "number") {
            if (absSort) {
              aVal = Math.abs(aVal)
              bVal = Math.abs(bVal)
            }
            return asc ? aVal - bVal : bVal - aVal
          }
          return asc
            ? String(aVal).localeCompare(String(bVal))
            : String(bVal).localeCompare(String(aVal))
        })
        for (const row of sorted) tbody.appendChild(row)
      })
    }

    if (initialTh) initialTh.click()
  }
}

document.addEventListener("DOMContentLoaded", () => {
  initSortableLists()
  initSortableTables()
})
