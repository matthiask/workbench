// The menus of autocompletes and comboboxes may be wider than their input
export function keepInViewport(menu) {
  menu.style.left = ""
  const overflow =
    menu.getBoundingClientRect().right -
    (document.documentElement.clientWidth - 16)
  if (overflow > 0) menu.style.left = `${-overflow}px`
}
