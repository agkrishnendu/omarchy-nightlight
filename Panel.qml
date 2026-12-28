import QtQuick
import Quickshell
import Quickshell.Io
import qs.Commons
import qs.Ui

// Bar pill + popup for the bundled src/nightlight-schedule.py. All schedule
// and override logic lives in that script; this only renders its `--json`
// status, runs its `sync` on a poll, and calls its set/resume/restart
// commands.
Panel {
  id: root
  moduleName: "io.github.agkrishnendu.nightlight"
  ipcTarget: "io.github.agkrishnendu.nightlight"
  manageIpc: false

  // Run through python3 so the plugin works even if git drops the exec bit.
  readonly property string script: decodeURIComponent(String(Qt.resolvedUrl("src/nightlight-schedule.py")).replace(/^file:\/\//, ""))
  // A hand-edited non-number would make the CLI reject every command
  function intSetting(key, fallback) {
    var n = Math.round(Number(setting(key, fallback)))
    return String(isFinite(n) ? n : fallback)
  }
  readonly property var scheduleArgs: [
    "--evening-temp", intSetting("eveningTemperature", 3400),
    "--late-temp", intSetting("lateTemperature", 2700),
    "--late-after", intSetting("lateAfterMinutes", 180),
    "--off-time", /^([01]?\d|2[0-3]):[0-5]\d$/.test(String(setting("offTime", ""))) ? String(setting("offTime", "")) : "07:00",
    // Malformed steps are dropped here rather than failing every sync
    "--extra-steps", /^\s*(([01]?\d|2[0-3]):[0-5]\d\s*=\s*\d{4,5}\s*(,\s*|$))*$/.test(String(setting("extraSteps", ""))) ? String(setting("extraSteps", "")) : ""
  ]
  readonly property string moonIcon: String.fromCodePoint(0xF0594)
  readonly property string sunIcon: String.fromCodePoint(0xF0599)
  readonly property string alertIcon: String.fromCodePoint(0xF0026)

  property var status: null
  // Set when the last command produced no status at all (crash, bad arguments,
  // python3 missing); the status on screen is then out of date.
  property string commandError: ""
  // The last command returned a status but failed: hyprsunset may answer reads
  // and still not have taken the temperature the status asks for.
  property bool commandFailed: false
  // The last sync couldn't update the schedule, so an old one is still running.
  // Set and cleared only by commands that try an update, not by overrides.
  property bool scheduleFailed: false
  readonly property string problem: commandError || (status && status.problem) || ""
  // A refresh asked for while a command runs (e.g. settings arriving during
  // the first sync) runs as soon as it finishes instead of being dropped.
  property bool syncPending: false
  // Hold applied by the preset/slider buttons; follows an active override.
  property string hold: "next"
  readonly property var holds: [
    { value: "next", label: "Next change" },
    { value: "1h", label: "1 hour" },
    { value: "morning", label: "Morning" }
  ]

  readonly property var override: status ? status.override : null
  // Nothing is written until the user enables the plugin from the popup;
  // before that the status reports enabled: false and the popup offers setup.
  readonly property bool enabled: status ? status.enabled !== false : true
  readonly property bool healthy: commandError === "" && !commandFailed && !(enabled && scheduleFailed)
    && (status ? status.ok === true : true)
  // The disable button asks for a second click before restoring the config.
  property bool confirmingDisable: false
  readonly property var effective: status ? status.effective : null
  // With alwaysShow (the default) the control stays available all day.
  // Otherwise: shown until set up, then in the evening, while overridden, or
  // when opened by IPC during the day.
  readonly property bool shown: setting("alwaysShow", true) !== false
    || opened || commandError !== "" || commandFailed
    || (status !== null && (!enabled || scheduleFailed || status.night === true || override !== null))

  function kelvin(k) { return k === null || k === undefined ? "Off" : k + "K" }

  function heroStatusText() {
    if (commandError) return "Update failed"
    if (!status) return "Loading"
    if (!enabled) return "Not set up"
    if (status.problem && status.profiles.length === 0) return "No schedule"
    if (!status.running) return "Not running"
    if (status.ok !== true) return "Not responding"
    if (commandFailed) return "Not applied"
    if (scheduleFailed) return "Schedule not updated"
    if (override) return "Override · until " + override.untilLabel
    if (status.next) return "Schedule · " + kelvin(status.next.temperature) + " at " + status.next.time
    return "Schedule"
  }

  function tooltip() {
    if (commandError) return "Night light: update failed"
    if (!status) return ""
    if (!enabled) return "Night light: click to set up the sunset schedule"
    if (status.ok !== true) return "Night light: hyprsunset not responding"
    if (commandFailed) return "Night light: change not applied"
    if (scheduleFailed) return "Night light: schedule not updated, open for details"
    var text = "Night light " + kelvin(effective)
    if (override) return text + " (override until " + override.untilLabel + ")"
    if (status.next) text += " · " + kelvin(status.next.temperature) + " at " + status.next.time
    return text
  }

  function run(args) {
    if (actionProc.running) return
    actionProc.command = ["python3", root.script].concat(args).concat(["--json"])
    actionProc.running = true
  }

  function refresh() {
    if (syncProc.running || actionProc.running) {
      syncPending = true
      return
    }
    syncProc.running = true
  }

  function runPending() {
    if (!syncPending) return
    syncPending = false
    refresh()
  }

  function setTemperature(value) { run(["set", String(value), "--until", root.hold]) }
  function resume() { run(["resume"]) }
  function restartHyprsunset() { run(["restart"]) }

  function setHold(value) {
    root.hold = value
    if (override) setTemperature(override.temperature === null ? "off" : override.temperature)
  }

  function enable() { run(["enable"].concat(root.scheduleArgs)) }

  function disable() {
    if (!confirmingDisable) {
      confirmingDisable = true
      disableConfirmTimer.restart()
      return
    }
    confirmingDisable = false
    run(["disable"])
  }

  function quickToggle() {
    if (!enabled) root.open()
    else if (override) resume()
    else run(["set", "off", "--until", "next"])
  }

  function finishCommand(out, err, code) {
    try {
      var parsed = JSON.parse(out)
    } catch (e) {
      // The last line of a traceback or usage message says what went wrong
      var lines = err.trim().split("\n")
      root.commandError = lines[lines.length - 1] || "nightlight-schedule exited with code " + code
      return
    }
    root.commandError = ""
    root.commandFailed = code !== 0
    if (typeof parsed.scheduleFailed === "boolean") root.scheduleFailed = parsed.scheduleFailed
    root.status = parsed
    if (root.override) root.hold = root.override.hold
    scheduleBoundary()
  }

  // Sync right after the next profile switch or override expiry, so an
  // override is restored without waiting for the poll.
  function scheduleBoundary() {
    var targets = []
    if (status && status.next) targets.push(status.next.epoch)
    if (override) targets.push(override.until)
    if (targets.length === 0) return
    var ms = Math.min.apply(null, targets) * 1000 - Date.now() + 1500
    if (ms > 0 && ms < 3600 * 1000) {
      boundaryTimer.interval = ms
      boundaryTimer.restart()
    }
  }

  IpcHandler {
    target: "io.github.agkrishnendu.nightlight"

    function open(): void { root.open() }
    function close(): void { root.close() }
    function toggle(): void { root.toggle() }
    function refresh(): void { root.refresh() }
    function resume(): void { root.resume() }
  }

  onOpenedChanged: if (opened) refresh()
  onScheduleArgsChanged: refresh()

  visible: shown
  implicitWidth: shown ? button.implicitWidth : 0
  implicitHeight: shown ? button.implicitHeight : 0

  // A command that can't be started never emits `exited`, only drops `running`
  component ScheduleProcess: Process {
    id: proc
    property bool launched: false
    stdout: StdioCollector { id: out; waitForEnd: true }
    stderr: StdioCollector { id: err; waitForEnd: true }
    onStarted: launched = true
    onExited: function(exitCode) {
      root.finishCommand(out.text, err.text, exitCode)
      root.runPending()
    }
    onRunningChanged: {
      if (running) return
      if (!launched) root.commandError = "couldn't run python3"
      launched = false
    }
  }

  ScheduleProcess {
    id: syncProc
    command: ["python3", root.script, "sync", "--json"].concat(root.scheduleArgs)
  }

  ScheduleProcess { id: actionProc }

  // The bar injects `settings` after the widget completes, so the first sync
  // waits a moment rather than regenerating the schedule with defaults.
  Timer { interval: 1000; running: true; onTriggered: root.refresh() }
  Timer { interval: 30000; running: true; repeat: true; onTriggered: root.refresh() }
  Timer { id: boundaryTimer; repeat: false; onTriggered: root.refresh() }
  Timer { id: disableConfirmTimer; interval: 4000; onTriggered: root.confirmingDisable = false }

  BarIconButton {
    id: button
    anchors.fill: parent
    bar: root.bar
    text: !root.healthy ? root.alertIcon
      : (root.override && root.override.temperature === null ? root.sunIcon : root.moonIcon)
    active: !root.enabled || root.override !== null || !root.healthy
    tooltipText: root.opened ? "" : root.tooltip()
    onPressed: function(b) {
      if (b === Qt.RightButton) root.quickToggle()
      else if (b === Qt.MiddleButton) root.refresh()
      else root.toggle()
    }
  }

  KeyboardPanel {
    id: panel
    anchorItem: button
    owner: root
    bar: root.bar
    open: root.opened
    focusTarget: keyCatcher
    contentWidth: panel.fittedContentWidth(Style.space(360))
    contentHeight: panel.fittedContentHeight(column.implicitHeight)

    PanelKeyCatcher {
      id: keyCatcher
      anchors.fill: parent
      onCloseRequested: root.close()
      onTabRequested: function(direction) { root.switchPanel(direction) }

      Column {
        id: column
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.top: parent.top
        spacing: Style.space(14)

        // ---------- Hero: icon · title/status · current temperature ----------
        Item {
          width: parent.width
          implicitHeight: Math.max(heroIcon.implicitHeight, heroLabels.implicitHeight, heroValue.implicitHeight)

          Text {
            id: heroIcon
            textFormat: Text.PlainText
            text: button.text
            color: root.bar.foreground
            font.family: root.bar.fontFamily
            font.pixelSize: Style.font.display
            anchors.left: parent.left
            anchors.verticalCenter: parent.verticalCenter
          }

          Column {
            id: heroLabels
            anchors.left: heroIcon.right
            anchors.leftMargin: Style.space(14)
            anchors.right: heroValue.left
            anchors.rightMargin: Style.space(10)
            anchors.verticalCenter: parent.verticalCenter
            spacing: Style.space(2)

            Text {
              text: "Night Light"
              color: root.bar.foreground
              font.family: root.bar.fontFamily
              font.pixelSize: Style.font.title
              font.bold: true
              elide: Text.ElideRight
              width: parent.width
            }

            Text {
              textFormat: Text.PlainText
              text: root.heroStatusText().toUpperCase()
              color: Qt.darker(root.bar.foreground, 1.4)
              font.family: root.bar.fontFamily
              font.pixelSize: Style.font.caption
              font.bold: true
              font.letterSpacing: 1.2
              elide: Text.ElideRight
              width: parent.width
            }
          }

          Text {
            id: heroValue
            textFormat: Text.PlainText
            text: root.status && root.enabled ? root.kelvin(root.effective) : "—"
            color: root.bar.foreground
            font.family: root.bar.fontFamily
            font.pixelSize: Style.font.displayLarge
            font.bold: true
            anchors.right: parent.right
            anchors.verticalCenter: parent.verticalCenter
          }
        }

        InfoLabel {
          visible: root.problem !== ""
          width: parent.width
          wrapMode: Text.WordWrap
          text: "Problem: " + root.problem
        }

        // ---------- hyprsunset unreachable ----------
        Row {
          visible: root.status !== null && root.enabled && root.status.ok !== true
          width: parent.width
          spacing: Style.space(10)

          InfoLabel {
            width: parent.width - restartButton.width - parent.spacing
            anchors.verticalCenter: parent.verticalCenter
            wrapMode: Text.WordWrap
            text: root.status && root.status.running
              ? "hyprsunset is running but not answering, so the schedule can't be changed."
              : "hyprsunset is not running."
          }

          Button {
            id: restartButton
            text: root.status && root.status.running ? "Restart" : "Start"
            fontSize: Style.font.bodySmall
            foreground: root.bar.foreground
            fontFamily: root.bar.fontFamily
            bordered: true
            onClicked: root.restartHyprsunset()
          }
        }

        // ---------- Setup: nothing is written before this ----------
        Column {
          visible: root.status !== null && !root.enabled
          width: parent.width
          spacing: Style.space(10)

          PanelSeparator { foreground: root.bar.foreground }

          InfoValue {
            width: parent.width
            wrapMode: Text.WordWrap
            text: "Warm the screen from your local sunset, and override it from here."
          }

          InfoLabel {
            width: parent.width
            wrapMode: Text.WordWrap
            text: "Enabling backs up ~/.config/hypr/hyprsunset.conf to hyprsunset.conf.pre-nightlight and replaces it with a generated schedule. Disabling restores it."
          }

          Button {
            width: parent.width
            text: actionProc.running ? "Enabling…" : "Enable sunset schedule"
            fontSize: Style.font.bodySmall
            foreground: root.bar.foreground
            fontFamily: root.bar.fontFamily
            bordered: true
            onClicked: root.enable()
          }
        }

        Column {
          visible: root.enabled
          width: parent.width
          spacing: Style.space(14)

          // ---------- Today's schedule ----------
          PanelSeparator { foreground: root.bar.foreground }

          Column {
            width: parent.width
            spacing: Style.spacing.labelGap

            PanelSectionHeader {
              text: "SCHEDULE"
              foreground: root.bar.foreground
              fontFamily: root.bar.fontFamily
            }

            Repeater {
              model: root.status ? root.status.profiles : []

              Row {
                required property var modelData
                readonly property bool current: root.status.scheduled !== null && root.status.scheduled.time === modelData.time && !root.override

                width: parent.width
                spacing: Style.space(8)
                opacity: current ? 1 : 0.6

                InfoValue {
                  text: (parent.current ? "● " : "  ") + parent.modelData.time
                  font.bold: parent.current
                }
                Item { width: Math.max(0, parent.width - parent.children[0].implicitWidth - parent.children[2].implicitWidth - parent.spacing * 2); height: 1 }
                InfoValue {
                  text: root.kelvin(parent.modelData.temperature)
                  font.bold: parent.current
                }
              }
            }
          }

          // ---------- Override ----------
          PanelSeparator { foreground: root.bar.foreground }

          Column {
            width: parent.width
            spacing: Style.space(10)

            PanelSectionHeader {
              text: "OVERRIDE"
              foreground: root.bar.foreground
              fontFamily: root.bar.fontFamily
            }

            Row {
              id: presetRow
              width: parent.width
              spacing: Style.space(6)

              readonly property var presets: ["off"].concat(root.status ? root.status.presets : [])
              readonly property real cellWidth: (width - spacing * (presets.length - 1)) / presets.length

              Repeater {
                model: presetRow.presets

                Button {
                  required property var modelData
                  width: presetRow.cellWidth
                  text: modelData === "off" ? "Off" : modelData + "K"
                  fontSize: Style.font.bodySmall
                  foreground: root.bar.foreground
                  fontFamily: root.bar.fontFamily
                  bordered: true
                  active: root.override !== null
                    && (modelData === "off" ? root.override.temperature === null : root.override.temperature === modelData)
                  onClicked: root.setTemperature(modelData)
                }
              }
            }

            Row {
              width: parent.width
              spacing: Style.space(10)

              PanelSlider {
                id: slider
                bar: root.bar
                width: parent.width - sliderValue.width - parent.spacing
                anchors.verticalCenter: parent.verticalCenter
                minimum: 1900
                maximum: 6500
                step: 100
                integer: true
                value: typeof root.effective === "number" ? root.effective : 6500
                onReleased: function(v) { root.setTemperature(Math.round(v)) }
              }

              InfoValue {
                id: sliderValue
                width: Style.space(52)
                horizontalAlignment: Text.AlignRight
                anchors.verticalCenter: parent.verticalCenter
                text: Math.round(slider.liveValue) + "K"
              }
            }

            Row {
              id: holdRow
              width: parent.width
              spacing: Style.space(6)

              readonly property real cellWidth: (width - spacing * (root.holds.length - 1)) / root.holds.length

              Repeater {
                model: root.holds

                Button {
                  required property var modelData
                  width: holdRow.cellWidth
                  text: modelData.label
                  fontSize: Style.font.bodySmall
                  foreground: root.bar.foreground
                  fontFamily: root.bar.fontFamily
                  bordered: true
                  active: root.hold === modelData.value
                  onClicked: root.setHold(modelData.value)
                }
              }
            }

            Button {
              visible: root.override !== null
              width: parent.width
              text: "Resume schedule"
              fontSize: Style.font.bodySmall
              foreground: root.bar.foreground
              fontFamily: root.bar.fontFamily
              bordered: true
              onClicked: root.resume()
            }
          }

          // ---------- Give hyprsunset.conf back ----------
          PanelSeparator { foreground: root.bar.foreground }

          Button {
            width: parent.width
            text: root.confirmingDisable ? "Click again to restore your hyprsunset.conf" : "Disable and restore hyprsunset.conf"
            fontSize: Style.font.bodySmall
            foreground: root.bar.foreground
            fontFamily: root.bar.fontFamily
            bordered: true
            active: root.confirmingDisable
            onClicked: root.disable()
          }
        }
      }
    }
  }

  component InfoLabel: Text {
    textFormat: Text.PlainText
    color: root.bar.foreground
    opacity: 0.6
    font.family: root.bar.fontFamily
    font.pixelSize: Style.font.bodySmall
  }

  component InfoValue: Text {
    textFormat: Text.PlainText
    color: root.bar.foreground
    font.family: root.bar.fontFamily
    font.pixelSize: Style.font.bodySmall
  }
}
