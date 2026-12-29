import { gettext } from "./i18n.js"
import {
  breakFields,
  breakTooShort,
  containsJSON,
  createIdentifier,
  formatDate,
  formatTime,
  newActivityPosition,
  oncePerActivity,
  parseTimeInput,
  timestamp,
} from "./utils.js"

// Approximate sizes of new activities, for finding a free spot
const ACTIVITY_SIZE = { width: 286, height: 250 }
const BREAK_SIZE = { width: 286, height: 170 }

const BASE_URL = document.getElementById("projects-base-url").dataset.url
const ACTIVE_PROJECTS = () => `${BASE_URL}projects/`
const PROJECT_SEARCH = (q) =>
  `${BASE_URL}autocomplete/?only_open=1&q=${encodeURIComponent(q)}`
const SERVICES = (id) => `${BASE_URL}${id}/services/`
const CREATE_HOURS = (id) => `${BASE_URL}${id}/createhours/`
const CREATE_SERVICE = (id) => `${BASE_URL}${id}/createservice/`
const endpoint = (fn, ...args) => fn(...args)

export function createBreak(dispatch) {
  dispatch({
    type: "ADD_ACTIVITY",
    activity: {
      type: "break",
      description: "",
      startedAt: null,
      id: createIdentifier(),
      ...newActivityPosition(BREAK_SIZE),
      color: "#ffffff",
    },
  })
}

const BREAK_URL = "/logbook/breaks/create/"

// POST a form and return the response, or alert and return null if the
// request failed or got redirected (e.g. to the login page because the
// session expired: the server answers dialog requests with HX-Redirect,
// fetch follows other redirects and they would otherwise look like a
// regular 200 response).
async function postForm(url, body) {
  const headers = new Headers()
  headers.append("HX-Modal", "true")
  headers.append("X-CSRFToken", document.cookie.match(/\bcsrftoken=(.+?)\b/)[1])

  let response
  try {
    response = await fetch(url, {
      method: "POST",
      body,
      headers,
    })
  } catch (e) {
    console.error(e)
    alert(gettext("Unable to submit the logbook entry"))
    return null
  }
  if (response.redirected || response.headers.has("HX-Redirect")) {
    alert(
      gettext(
        "Unable to submit the logbook entry. Your session may have expired, please reload the page.",
      ),
    )
    return null
  }
  return response
}

// Show the form with errors or warnings returned by the server. Returns false
// (after alerting) if the response does not contain a modal at all, since
// nothing would be shown otherwise.
async function showFormResponse(response) {
  const html = await response.text()
  const template = document.createElement("template")
  template.innerHTML = html
  if (
    response.status !== 200 ||
    !template.content.querySelector(".modal-dialog")
  ) {
    alert(gettext("Unable to submit the logbook entry"))
    return false
  }
  window.showModal(html)
  return true
}

// Breaks can't span midnight. A break which started on another day isn't
// sent but stays in the timer, so that it can be logged with the break form
// (which gets its start) or reset.
const BREAK_SPANS_DAYS = () =>
  gettext(
    "The break started on another day and breaks can't span midnight. Open the break form to log it with the right end, or reset it.",
  )

export const saveBreak = oncePerActivity(
  async (dispatch, activity, { reload = true } = {}) => {
    const fields = breakFields(activity.startedAt, new Date())
    if (!fields) {
      alert(BREAK_SPANS_DAYS())
      return
    }
    if (breakTooShort(fields)) {
      dispatch({
        type: "UPDATE_ACTIVITY",
        id: activity.id,
        fields: { startedAt: null, description: "" },
      })
      return
    }

    const body = new FormData()
    body.append("modal-day", fields.day)
    body.append("modal-starts_at", fields.starts_at)
    body.append("modal-ends_at", fields.ends_at)
    if (activity.description)
      body.append("modal-description", activity.description)

    const response = await postForm(BREAK_URL, body)
    if (!response) return
    if (response.headers.get("HX-Refresh") === "true") {
      dispatch({
        type: "UPDATE_ACTIVITY",
        id: activity.id,
        fields: { startedAt: null, description: "" },
      })
      if (reload) window.location.reload()
    } else if (await showFormResponse(response)) {
      // The form came back with errors or warnings. Remember the activity so
      // that submitting the modal successfully still resets it.
      dispatch({ type: "MODAL_ACTIVITY", id: activity.id })
    }
  },
)

// The activity whose form is open is reset when the form has been saved: only
// remember it if its form is opened, openModal() ignores clicks while another
// dialog is loading.
export function openBreakForm(dispatch, activity) {
  const params = new URLSearchParams()
  if (activity.startedAt) {
    const fields = breakFields(activity.startedAt, new Date())
    if (fields) {
      for (const [key, value] of Object.entries(fields)) {
        params.append(key, value)
      }
    } else {
      // Started on another day: its day and start, the person corrects the
      // end (the form proposes the current time)
      const startedAt = new Date(activity.startedAt * 1000)
      params.append("day", formatDate(startedAt))
      params.append("starts_at", formatTime(startedAt))
    }
  }
  params.append("description", activity.description)

  if (!window.openModal(`${BREAK_URL}?${params.toString()}`)) return
  dispatch({ type: "MODAL_ACTIVITY", id: activity.id })
}

export function createActivity(dispatch) {
  dispatch({
    type: "ADD_ACTIVITY",
    activity: {
      description: "",
      seconds: 0,
      id: createIdentifier(),
      ...newActivityPosition(ACTIVITY_SIZE),
      color: "#ffffff",
    },
  })
}

export async function fetchProjects(q) {
  const response = await fetch(endpoint(PROJECT_SEARCH, q))
  if (containsJSON(response)) {
    const data = await response.json()
    return data.results
  }
  return []
}

export async function fetchServices(project) {
  const response = await fetch(endpoint(SERVICES, project))
  if (containsJSON(response)) {
    const data = await response.json()
    return data.services
  }
  return []
}

export async function loadProjects(dispatch) {
  const response = await fetch(endpoint(ACTIVE_PROJECTS))
  if (containsJSON(response)) {
    const data = await response.json()
    dispatch({
      type: "PROJECTS",
      projects: data.projects,
    })
  }
}

export async function openForm(dispatch, { activity, current }) {
  const url = endpoint(CREATE_HOURS, activity.project.value)
  const params = new URLSearchParams()
  if (activity.service) {
    params.append("service", activity.service.value)
  }
  if (activity.seconds) {
    params.append("hours", Math.ceil(activity.seconds / 360) / 10)
  }
  params.append("description", activity.description)

  if (!window.openModal(`${url}?${params.toString()}`)) return
  if (current && current.id === activity.id) dispatch({ type: "STOP", current })
  dispatch({ type: "MODAL_ACTIVITY", id: activity.id })
}

// The activity whose project gets a new service in the modal. Not in the
// store: the page reloads after creating the service, and the activity
// already remembers the service by then.
let serviceActivity = null

export function openServiceForm(dispatch, activity) {
  if (!window.openModal(endpoint(CREATE_SERVICE, activity.project.value)))
    return
  serviceActivity = activity.id
  // Don't reset an activity whose logbook form wasn't submitted
  dispatch({ type: "MODAL_ACTIVITY", id: null })
}

export function forgetServiceActivity() {
  serviceActivity = null
}

// Select the service created in the modal, its label is filled in when the
// services of the project are loaded again.
export function selectCreatedService(dispatch, objectId) {
  if (!serviceActivity || !objectId) return
  dispatch({
    type: "UPDATE_ACTIVITY",
    id: serviceActivity,
    fields: { service: { value: Number(objectId), label: "" } },
  })
  serviceActivity = null
}

export const sendLogbook = oncePerActivity(
  async (dispatch, activity, { current }) => {
    const url = endpoint(CREATE_HOURS, activity.project.value)

    const body = new FormData()
    if (activity.service) body.append("modal-service", activity.service.value)
    body.append("modal-description", activity.description)
    body.append("modal-hours", Math.ceil(activity.seconds / 360) / 10)
    body.append(
      "modal-rendered_by",
      document.getElementById("current-user").dataset.currentUser,
    )
    // The local day, toISOString() would be the UTC day after midnight
    body.append("modal-rendered_on", formatDate(new Date()))

    const response = await postForm(url, body)
    if (!response) return
    if (current && current.id === activity.id)
      dispatch({ type: "STOP", current })
    if (response.headers.get("HX-Refresh") === "true") {
      dispatch({
        type: "UPDATE_ACTIVITY",
        id: activity.id,
        fields: { description: "", seconds: 0 },
      })
      window.location.reload()
    } else if (await showFormResponse(response)) {
      // The form came back with errors or warnings. Remember the activity so
      // that submitting the modal successfully still resets it.
      dispatch({ type: "MODAL_ACTIVITY", id: activity.id })
    }
  },
)

const formatForPrompt = (s) => {
  const h = Math.floor(s / 3600)
  const m = Math.floor((s % 3600) / 60)
  const sec = Math.floor(s % 60)
  const pad = (n) => String(n).padStart(2, "0")
  return `${h}:${pad(m)}:${pad(sec)}`
}

export function overwriteBreakElapsed(dispatch, activity) {
  const input = prompt(
    gettext("Overwrite elapsed time (h:m:s, m:s, hours like 1.5 or seconds)"),
    formatForPrompt(Math.ceil(timestamp() - activity.startedAt)),
  )
  if (input === null) return
  const seconds = parseTimeInput(input)
  if (!Number.isNaN(seconds)) {
    dispatch({
      type: "UPDATE_ACTIVITY",
      id: activity.id,
      fields: { startedAt: timestamp() - seconds },
    })
  }
}

export function overwriteSeconds(dispatch, { activity, current }) {
  const input = prompt(
    gettext("Overwrite time (h:m:s, m:s, hours like 1.5 or seconds)"),
    formatForPrompt(Math.ceil(activity.seconds)),
  )
  if (input === null) return
  const seconds = parseTimeInput(input)
  if (!Number.isNaN(seconds)) {
    dispatch({
      type: "UPDATE_ACTIVITY",
      id: activity.id,
      fields: { seconds },
    })
    if (current && current.id === activity.id) {
      dispatch({ type: "START", id: activity.id })
    }
  }
}
