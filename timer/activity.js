import { useEffect, useState } from "react"
import { connect } from "react-redux"
import Select from "react-select"
import AsyncSelect from "react-select/async"

import {
  fetchProjects,
  fetchServices,
  openForm,
  openServiceForm,
  overwriteSeconds,
  sendLogbook,
} from "./actions.js"
import { ActivitySettings } from "./activitySettings.js"
import { gettext, OUTCOME } from "./i18n.js"
import * as icons from "./icons.js"
import { Movable } from "./movable.js"
import { colorClass, colorStyle, findService, prettyDuration } from "./utils.js"

const createUpdater =
  ({ id, dispatch }) =>
  (fields) =>
    dispatch({
      type: "UPDATE_ACTIVITY",
      id,
      fields,
    })

export const Activity = connect((state, ownProps) => ({
  activity: ownProps.activity,
  current: state.current,
  projects: state.projects,
}))(({ activity, current, projects, dispatch, usedColors }) => {
  const dispatchUpdate = createUpdater({ id: activity.id, dispatch })

  // State vars
  const [showSettings, setShowSettings] = useState(false)
  const [services, setServices] = useState([])

  // Fill services dropdown
  useEffect(() => {
    if (!activity.project) return
    fetchServices(activity.project.value).then((data) => {
      setServices(data)
      // A service created in the timer only knows its ID
      if (activity.service && !activity.service.label) {
        dispatchUpdate({ service: findService(data, activity.service.value) })
      }
    })
  }, [
    activity.project,
    dispatchUpdate,
    activity.service.value,
    activity.service.label,
    activity.service,
  ])

  const activityTitle =
    activity.title ||
    activity.project?.label.replace(/^[-0-9\s]+/, "") ||
    gettext("Activity")

  const isReady =
    activity.description?.length &&
    activity.project &&
    activity.service &&
    activity.seconds > 0

  return (
    <Movable
      activity={activity}
      as="form"
      className={`activity ${activity.isActive ? "is-active" : ""} ${colorClass(
        activity.color,
      )} card`}
      style={colorStyle(activity.color)}
    >
      <div
        className="activity-title text-truncate js-drag-handle"
        title={activityTitle}
      >
        {activityTitle}
      </div>
      <div className="activity-body">
        <div className="form-group">
          <AsyncSelect
            className="select"
            classNamePrefix="select"
            defaultOptions={projects}
            loadOptions={async (inputValue, callback) => {
              callback(await fetchProjects(inputValue))
            }}
            onChange={(value) => {
              dispatchUpdate({
                title: value.label.replace(/^[-0-9\s]+/, ""),
                project: value,
                service: null,
              })
              setServices([])
            }}
            placeholder={gettext("Select or search project...")}
            value={activity.project}
          />
        </div>
        <div className="form-group d-flex gap-1">
          <Select
            className="select flex-grow-1"
            classNamePrefix="select"
            isClearable={true}
            isDisabled={!services.length}
            options={services}
            onChange={(service) => dispatchUpdate({ service })}
            placeholder={
              services.length
                ? gettext("Select service...")
                : activity.project
                  ? gettext("No services available")
                  : gettext("No project selected")
            }
            value={activity.service}
          />
          <button
            className="select-addon"
            disabled={!activity.project}
            type="button"
            onClick={() => openServiceForm(dispatch, activity)}
            title={gettext("Add service")}
          >
            {icons.plus}
          </button>
        </div>
        <div className="form-group">
          <textarea
            className="form-control"
            rows="2"
            value={activity.description}
            onChange={(e) => dispatchUpdate({ description: e.target.value })}
            placeholder={OUTCOME}
          />
        </div>
        <div className="d-flex align-items-center justify-content-between">
          <button
            type="button"
            className="activity-duration ps-2"
            onClick={() => {
              overwriteSeconds(dispatch, { activity, current })
            }}
            style={{ cursor: "cell" }}
          >
            {prettyDuration(activity.seconds)}
          </button>
          <div>
            <button
              className={`btn btn-quiet btn-sm btn-icon ${
                showSettings ? "active" : ""
              }`}
              type="button"
              onClick={() => setShowSettings(!showSettings)}
              title={gettext("Settings")}
            >
              {icons.cog}
            </button>
            <button
              className={`btn btn-sm btn-icon ms-1 ${
                activity.isActive ? "btn-primary" : "btn-quiet"
              }`}
              title={activity.isActive ? gettext("Pause") : gettext("Start")}
              type="button"
              onClick={() =>
                dispatch({
                  type: activity.isActive ? "STOP" : "START",
                  id: activity.id,
                  current,
                })
              }
            >
              {activity.isActive ? icons.pause : icons.play}
            </button>
            <button
              className="btn btn-sm btn-icon ms-1 btn-quiet"
              disabled={!activity.project}
              type="button"
              onClick={() =>
                openForm(dispatch, {
                  activity,
                  current,
                })
              }
              title={gettext("Open logged hours form")}
            >
              {icons.pen}
            </button>
            <button
              className={`btn btn-sm btn-icon ms-1 ${
                isReady ? "btn-success" : "btn-quiet"
              }`}
              disabled={!activity.project || !isReady}
              type="button"
              onClick={() =>
                sendLogbook(dispatch, {
                  activity,
                  current,
                })
              }
              title={gettext("Send to logbook")}
            >
              {icons.save}
            </button>
          </div>
        </div>
      </div>
      {showSettings ? (
        <ActivitySettings
          title={activity.title}
          color={activity.color}
          otherColors={usedColors || []}
          dispatchUpdate={dispatchUpdate}
          closeSettings={() => setShowSettings(false)}
          removeActivity={() => {
            dispatch({ type: "REMOVE_ACTIVITY", id: activity.id })
          }}
          resetActivity={() => {
            if (activity.isActive) dispatch({ type: "STOP", current })
            dispatchUpdate({ seconds: 0 })
            setShowSettings(false)
          }}
        />
      ) : null}
    </Movable>
  )
})
