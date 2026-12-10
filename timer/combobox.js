import { useEffect, useLayoutEffect, useRef, useState } from "react"

import { gettext } from "./i18n.js"
import { comboboxEntries } from "./utils.js"

// The menu may be wider than the input, but stays in the window
function keepInViewport(menu) {
  menu.style.left = ""
  const overflow =
    menu.getBoundingClientRect().right -
    (document.documentElement.clientWidth - 16)
  if (overflow > 0) menu.style.left = `${-overflow}px`
}

// Search field with a menu like the comboboxes and autocompletes of the web
// forms (initCombobox and initAutocomplete in main.js, same markup and
// styles). Shows the options when browsing and finds the words anywhere in
// the option and its group. With `loadOptions`, terms of two or more
// characters are searched on the server. `empty` is an option clearing the
// value.
export function Combobox({
  value,
  options,
  loadOptions,
  onChange,
  placeholder,
  disabled = false,
  empty = null,
}) {
  const [text, setText] = useState(value?.label || "")
  const [open, setOpen] = useState(false)
  const [entries, setEntries] = useState([])
  const [active, setActive] = useState(null)
  const menuRef = useRef(null)
  const timeout = useRef(null)
  const request = useRef(0)

  const label = value?.label || ""
  // Show the chosen value, unless the input is being typed in
  useEffect(() => {
    if (!open) setText(label)
  }, [label, open])

  // biome-ignore lint/correctness/useExhaustiveDependencies: entries change the menu's width
  useLayoutEffect(() => {
    if (open && menuRef.current) keepInViewport(menuRef.current)
  }, [open, entries])

  useEffect(() => {
    if (active === null || !menuRef.current) return
    menuRef.current
      .querySelectorAll(".dropdown-item")
      [active]?.scrollIntoView({ block: "nearest" })
  }, [active])

  useEffect(() => () => clearTimeout(timeout.current), [])

  const options_ = entries.filter((entry) => entry.option)

  const show = (newEntries, { search = false } = {}) => {
    setEntries(newEntries)
    setOpen(true)
    // Browsing starts at the selected option, searching at the first match
    const items = newEntries.filter((entry) => entry.option)
    const selected = items.findIndex(
      (entry) => value && entry.option.value === value.value,
    )
    setActive(
      search ? (items.length ? 0 : null) : selected >= 0 ? selected : null,
    )
  }

  const render = (term) => {
    const search = term.trim().length > 0
    show(comboboxEntries(options, term, { empty }), { search })
    clearTimeout(timeout.current)
    if (!loadOptions || term.trim().length < 2) {
      ++request.current
      return
    }
    timeout.current = setTimeout(async () => {
      const current = ++request.current
      const results = await loadOptions(term.trim())
      if (current !== request.current) return
      show(
        results.map((option) => ({ option })),
        { search: true },
      )
    }, 200)
  }

  const close = () => {
    clearTimeout(timeout.current)
    ++request.current
    setOpen(false)
    setActive(null)
  }

  const choose = (option) => {
    onChange(option.value === null ? null : option)
    close()
    setText(option.value === null ? "" : option.label)
  }

  const onKeyDown = (e) => {
    const count = options_.length
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault()
      if (!open) {
        render("")
        return
      }
      if (!count) return
      const step = e.key === "ArrowDown" ? 1 : -1
      setActive(
        active === null
          ? step > 0
            ? 0
            : count - 1
          : (active + step + count) % count,
      )
    } else if (e.key === "Home" || e.key === "End") {
      // Opens the menu like the arrow keys, instead of moving the cursor
      e.preventDefault()
      if (!open) render("")
      else if (count) setActive(e.key === "Home" ? 0 : count - 1)
    } else if (e.key === "Enter") {
      // Don't submit the form
      e.preventDefault()
      if (open && active !== null) choose(options_[active].option)
    } else if (e.key === "Escape" && open) {
      e.stopPropagation()
      close()
      setText(label)
      e.target.select()
    }
  }

  let index = -1
  return (
    <div className="position-relative flex-grow-1 wb-combobox">
      <input
        type="text"
        className="form-select"
        autoComplete="off"
        role="combobox"
        aria-expanded={open}
        disabled={disabled}
        placeholder={placeholder}
        title={label}
        value={text}
        onFocus={(e) => e.target.select()}
        onClick={() => {
          if (!open) render("")
        }}
        onChange={(e) => {
          setText(e.target.value)
          render(e.target.value)
        }}
        onBlur={() => {
          close()
          setText(label)
        }}
        onKeyDown={onKeyDown}
      />
      <div
        ref={menuRef}
        className={`dropdown-menu wb-autocomplete ${open ? "show" : ""}`}
        role="listbox"
      >
        {open && !options_.length ? (
          <span className="dropdown-item-text text-body-secondary">
            {gettext("No results")}
          </span>
        ) : null}
        {open
          ? entries.map((entry) => {
              if (!entry.option) {
                return (
                  <h6 className="dropdown-header" key={`h-${entry.header}`}>
                    {entry.header}
                  </h6>
                )
              }
              index += 1
              const option = entry.option
              const isActive = index === active
              const isSelected = value && option.value === value.value
              return (
                <button
                  type="button"
                  key={option.value ?? "empty"}
                  className={`dropdown-item ${isActive ? "active" : ""} ${
                    isSelected ? "wb-selected" : ""
                  }`}
                  role="option"
                  aria-selected={isActive}
                  // Keep the focus in the input until the click has been handled
                  onMouseDown={(e) => e.preventDefault()}
                  onClick={() => choose(option)}
                >
                  {option.title ?? option.label}
                  {option.details ? (
                    <small className="wb-autocomplete-details">
                      {option.details}
                    </small>
                  ) : null}
                </button>
              )
            })
          : null}
      </div>
    </div>
  )
}
