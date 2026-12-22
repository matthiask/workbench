import { openModal, openModalUnlessChanged } from "./modal.js"
import { $, doSubmit, on } from "./utils.js"

// Search form restoration
function localStorageKeyFor(href) {
  return `search-${href}`
}

function restoreSearch(href) {
  return href + (window.localStorage.getItem(localStorageKeyFor(href)) || "")
}

// Restore the search params when going through the main menu... Links to
// pages which redirect (e.g. /contacts/) name the list in data-search-path,
// their href stays for marking the current section
on("click", ".navbar a", (e, el) => {
  if (e.altKey || e.ctrlKey || e.metaKey || e.shiftKey) return
  const href = el.dataset.searchPath || el.getAttribute("href")
  if (!href) return

  e.preventDefault()
  window.location.href = restoreSearch(href)
})

on("click", "h1, [data-reset-filter]", () => {
  window.localStorage.removeItem(localStorageKeyFor(window.location.pathname))
})

// Hotkeys
document.addEventListener("keydown", (e) => {
  if (/Mac/.test(navigator.platform) ? !e.ctrlKey : !e.altKey) {
    return
  }

  const focus = (sel) => {
    const el = $(sel)
    el?.focus()
    el?.select()
  }

  if (e.keyCode === 70) {
    // f
    focus(".form-search input[name=q]")
  } else if (e.keyCode === 72) {
    // h
    window.location.href = "/"
  } else if (e.keyCode === 67 && e.shiftKey) {
    // Shift-c
    openModalUnlessChanged("/contacts/people/select/")
  } else if (e.keyCode === 67) {
    // c
    window.location.href = restoreSearch("/contacts/people/")
  } else if (e.keyCode === 80 && e.shiftKey) {
    // Shift-p
    openModalUnlessChanged("/projects/select/")
  } else if (e.keyCode === 80) {
    // p
    window.location.href = restoreSearch("/projects/")
  } else if (e.keyCode === 79) {
    // o
    window.location.href = restoreSearch("/projects/offers/")
  } else if (e.keyCode === 82) {
    // r
    window.location.href = restoreSearch("/invoices/")
  } else if (e.keyCode === 84) {
    // t
    window.location.href = restoreSearch("/timestamps/")
  } else if (e.keyCode === 68) {
    // d
    window.location.href = restoreSearch("/deals/")
  } else if (e.keyCode === 76) {
    // l
    const el = $("[data-createhours]")
    if (e.shiftKey || !el) {
      openModalUnlessChanged("/logbook/hours/create/")
    } else {
      openModalUnlessChanged(el.href)
    }
  } else if (e.keyCode === 75) {
    // k
    const el = $("[data-createcost]")
    if (e.shiftKey || !el) {
      openModalUnlessChanged("/logbook/costs/create/")
    } else {
      openModalUnlessChanged(el.href)
    }
  } else if (e.keyCode === 66 && e.shiftKey) {
    // Shift-b
    window.location.href = "/logbook/breaks/"
  } else if (e.keyCode === 66) {
    // b
    openModalUnlessChanged("/logbook/breaks/create/")
  } else if (e.keyCode === 81) {
    // q
    focus(".navbar input[type=search]")
  } else if (e.keyCode === 13) {
    doSubmit(e.target)
  } else if (e.keyCode >= 48 && e.keyCode <= 57) {
    const el = $(`[data-number-shortcut="${(e.keyCode - 38) % 10}"]`)
    if (!el) return
    e.preventDefault()
    if (!("modal" in el.dataset)) {
      window.location.href = el.href
    } else if (el.closest("dialog")) {
      // One of the dialog's own links
      openModal(el.href)
    } else {
      openModalUnlessChanged(el.href)
    }
  } else {
    return
  }

  e.preventDefault()
  e.stopPropagation()
})

document.addEventListener("DOMContentLoaded", () => {
  if ($(".form-search")) {
    let params = new URLSearchParams(window.location.search.slice(1))
    // Also see workbench/generic.py
    ;["disposition", "error", "export", "page"].forEach((key) => {
      params.delete(key)
    })
    params = params.toString()
    const key = `search-${window.location.pathname}`
    window.localStorage.setItem(key, params ? `?${params}` : "")
  }

  // The shortcuts use Ctrl on Macs and Alt elsewhere, see the hotkeys
  if (!/Mac/.test(navigator.platform)) {
    for (const kbd of document.querySelectorAll("[data-shortcuts] kbd")) {
      kbd.textContent = kbd.textContent.replace(/Ctrl-/g, "Alt-")
    }
  }
})
