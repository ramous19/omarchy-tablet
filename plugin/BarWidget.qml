import QtQuick
import Quickshell
import Quickshell.Wayland
import qs.Commons
import qs.Commons as Commons
import qs.Ui

BarWidget {
  id: root
  moduleName: "io.github.ramous19.tablet"
  implicitWidth: button.implicitWidth
  implicitHeight: button.implicitHeight

  // The monitor is on exactly when its virtual screen exists, so nothing has to be polled for it.
  readonly property bool monitorOn: {
    for (var i = 0; i < Quickshell.screens.length; i++)
      if (Quickshell.screens[i].name === "TABLET") return true
    return false
  }
  property bool switching: false
  property bool popupOpen: false

  // Filled in from the dashboard service while the card is open.
  property bool loaded: false
  property bool serviceUp: true
  property bool connected: false
  property int battery: -1
  property bool charging: false
  property bool webcamOn: false

  // open(), close() and opened let `omarchy-shell shell toggle <id>` show the card.
  readonly property bool opened: popupOpen
  function open() { popupOpen = true }
  function close() { popupOpen = false }

  function localPath(relative) {
    return decodeURIComponent(String(Qt.resolvedUrl(relative)).replace(/^file:\/\//, ""))
  }

  function setMonitor(on) {
    if (switching || on === monitorOn) return
    switching = true
    root.bar.run(Util.shellQuote(localPath("../bin/tablet-monitor")) + (on ? " on" : " off"))
  }

  function runSetup() {
    close()
    root.bar.run("omarchy-launch-floating-terminal-with-presentation "
      + Util.shellQuote(Util.shellQuote(localPath("../install.sh"))))
  }

  function refresh() {
    var request = new XMLHttpRequest()
    request.onreadystatechange = function() {
      if (request.readyState !== XMLHttpRequest.DONE) return
      var data = null
      if (request.status === 200 && request.responseText.length < 1000) {
        try { data = JSON.parse(request.responseText) } catch (error) {}
      }
      root.serviceUp = data !== null
      root.connected = !!data && data.connected === true
      root.battery = root.connected && data.battery >= 0 && data.battery <= 100 ? Math.round(data.battery) : -1
      root.charging = !!data && data.charging === true
      root.webcamOn = !!data && data.webcam === true
      root.loaded = true
    }
    request.open("GET", "http://127.0.0.1:8777/tablet")
    request.send()
  }

  // The dashboard's away detection needs to know whether the PC is in use. Only whether the
  // keyboard and mouse have rested for 30 seconds goes to this PC's own dashboard.
  function reportIdle() {
    var request = new XMLHttpRequest()
    request.open("POST", "http://127.0.0.1:8777/do")
    request.setRequestHeader("X-Desk", "1")
    request.setRequestHeader("Content-Type", "application/json")
    request.send(JSON.stringify({ name: "input-idle", arg: inputIdle.isIdle }))
  }

  IdleMonitor {
    id: inputIdle
    timeout: 30
    respectInhibitors: false
    onIsIdleChanged: root.reportIdle()
  }

  Timer {
    running: true
    interval: 60000
    repeat: true
    triggeredOnStart: true
    onTriggered: root.reportIdle()
  }

  onMonitorOnChanged: switching = false

  Translations { id: strings; directory: Qt.resolvedUrl("i18n") }

  Timer {
    running: root.popupOpen
    interval: 3000
    repeat: true
    triggeredOnStart: true
    onTriggered: root.refresh()
  }

  // Lets the buttons work again if a switch fails.
  Timer {
    running: root.switching
    interval: 15000
    onTriggered: root.switching = false
  }

  WidgetButton {
    id: button
    anchors.fill: parent
    bar: root.bar
    text: root.monitorOn ? "󰓶" : "󰻎"
    tooltipText: root.monitorOn ? strings.t("tooltip.monitor") : strings.t("tooltip.dashboard")
    onPressed: function(mouseButton) {
      if (mouseButton === Qt.RightButton) root.setMonitor(!root.monitorOn)
      else root.popupOpen = !root.popupOpen
    }
  }

  component Label: Text {
    textFormat: Text.PlainText
    color: Commons.Color.popups.text
    font.family: Style.font.family
    font.pixelSize: Style.font.body
  }

  component Info: Row {
    property alias icon: glyph.text
    property alias text: label.text
    spacing: Style.space(8)

    Label {
      id: glyph
      anchors.verticalCenter: parent.verticalCenter
      width: Style.space(18)
      horizontalAlignment: Text.AlignHCenter
      font.pixelSize: Style.font.icon
    }
    Label {
      id: label
      anchors.verticalCenter: parent.verticalCenter
    }
  }

  PopupCard {
    id: popup
    anchorItem: root
    bar: root.bar
    owner: root
    open: root.popupOpen
    contentWidth: popup.fittedContentWidth(Style.space(280))
    contentHeight: popup.fittedContentHeight(column.implicitHeight)

    Column {
      id: column
      width: parent.width
      spacing: Style.space(12)

      Column {
        width: parent.width
        spacing: Style.space(2)

        Label {
          text: strings.t("title")
          font.pixelSize: Style.font.subtitle
          font.bold: true
        }
        Label {
          visible: root.serviceUp
          opacity: 0.7
          font.pixelSize: Style.font.bodySmall
          text: root.switching ? strings.t("status.switching")
            : !root.loaded ? " "
            : root.connected ? strings.t("status.connected")
            : strings.t("status.disconnected")
        }
      }

      ButtonGroup {
        visible: root.serviceUp
        focusable: false
        foreground: Commons.Color.popups.text
        enabled: !root.switching
        opacity: enabled ? 1 : 0.5
        value: root.monitorOn ? "monitor" : "dashboard"
        options: [
          { value: "dashboard", label: strings.t("mode.dashboard"), icon: "󰕮" },
          { value: "monitor", label: strings.t("mode.monitor"), icon: "󰍹" }
        ]
        onChanged: function(value) { root.setMonitor(value === "monitor") }
      }

      Column {
        visible: root.serviceUp && root.connected
        spacing: Style.space(6)

        Info {
          visible: root.battery >= 0
          icon: root.charging ? "󰂄" : "󰁹"
          text: strings.t(root.charging ? "battery.charging" : "battery").arg(Commons.I18n.formatNumber(root.battery))
        }
        Info {
          icon: root.webcamOn ? "󰖠" : "󱜷"
          text: root.webcamOn ? strings.t("webcam.on") : strings.t("webcam.off")
        }
      }

      Label {
        visible: !root.serviceUp
        width: parent.width
        wrapMode: Text.WordWrap
        text: strings.t("setup.needed")
      }
      Button {
        visible: !root.serviceUp
        bordered: true
        foreground: Commons.Color.popups.text
        text: strings.t("setup.run")
        onClicked: root.runSetup()
      }
    }
  }
}
