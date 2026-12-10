import "./index.scss"

import { createRoot } from "react-dom/client"
import { Provider } from "react-redux"

import {
  forgetServiceActivity,
  loadProjects,
  selectCreatedService,
} from "./actions.js"
import { initOneWindow } from "./oneWindow.js"
import { configureStore } from "./store.js"
import { Timer } from "./timer.js"

export function mount(el) {
  const storeInstance = configureStore()
  addModalActivityListener(storeInstance)
  initOneWindow()
  loadProjects(storeInstance.dispatch)

  const root = createRoot(el)
  root.render(
    <Provider store={storeInstance}>
      <Timer />
    </Provider>,
  )
}

function addModalActivityListener(store) {
  // Forget the activity when its modal is closed without saving, otherwise
  // the next successful modal form submission (for something else entirely)
  // would reset the activity without its time ever having been logged.
  document.addEventListener("modal:closed", () => {
    forgetServiceActivity()
    if (store.getState().modalActivity) {
      store.dispatch({ type: "MODAL_ACTIVITY", id: null })
    }
  })

  document.addEventListener("modal:saved", (e) => {
    selectCreatedService(store.dispatch, e.detail.objectId)
    const { activities, modalActivity } = store.getState()
    if (modalActivity) {
      store.dispatch({
        type: "UPDATE_ACTIVITY",
        id: modalActivity,
        fields:
          activities[modalActivity]?.type === "break"
            ? { description: "", startedAt: null }
            : { description: "", seconds: 0 },
      })
    }
  })
}
