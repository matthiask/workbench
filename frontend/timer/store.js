import { createStore } from "redux"
import persistState from "redux-localstorage"
import reducer from "./reducers.js"

const VERSION = 4

const serialize = (data) => {
  return JSON.stringify({ ...data, _v: VERSION })
}

export const deserialize = (blob) => {
  const deserializeRaw = () => {
    const parsed = JSON.parse(blob)
    if (!parsed?._v) return {}
    const { _v, ...data } = parsed
    // Versions 2 to 4 share their format
    if (_v >= 2 && _v <= VERSION) {
      return data
    }
    if (_v === 1) {
      return {
        ...data,
        activities: Object.fromEntries(
          data.activities.map((activity) => [activity.id, activity]),
        ),
      }
    }
    return {}
  }

  // No modal is open after a page load; a persisted modalActivity is stale.
  const { modalActivity: _modalActivity, ...data } = deserializeRaw()
  return {
    ...data,
    activities: Object.fromEntries(
      Object.entries(data.activities || {})
        .filter(([id]) => id && id !== "null" && id !== "undefined")
        .map(([id, activity]) => [
          id,
          {
            ...activity,
            color: activity.color || "#ffffff",
          },
        ]),
    ),
  }
}

export function configureStore() {
  const store = createStore(
    reducer,
    undefined,
    persistState(null, {
      serialize,
      deserialize,
    }),
  )

  if (module.hot) {
    module.hot.accept(() => {
      const reducer = require("./reducers").default
      store.replaceReducer(reducer)
    })
  }

  return store
}
