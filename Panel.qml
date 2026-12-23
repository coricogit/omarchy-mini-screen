import QtQuick
import QtQuick.Controls
import QtQuick.Effects
import Quickshell
import Quickshell.Io
import qs.Ui
import qs.Commons
import qs.Commons as Commons

// AX206 2.1" USB mini screen (2a55:9990). The panel only lists the folder and
// runs `minipantalla poner/rotar` (instant: it only changes the setting, and
// minipantalla.service sends it live); lcdstate.py reads the state without
// opening the USB device.
Panel {
  id: root
  moduleName: "corico.minipantalla"
  ipcTarget: "corico.minipantalla"

  Commons.Translations { id: strings; directory: Qt.resolvedUrl("i18n") }

  readonly property string backend: String(Qt.resolvedUrl("lcdstate.py")).replace(/^file:\/\//, "")
  // The CLI; lcdstate.py says where it is (~/.local/bin, or /usr/bin from the package).
  property string tool: Quickshell.env("HOME") + "/.local/bin/minipantalla"

  property bool connected: false
  property string folder: ""
  property var files: []
  property string current: ""
  property int rotation: 0
  property bool streaming: false
  property bool installed: true
  // Live faces drawn by esferas.py: [{ name, path }], and whether music goes on top.
  property var faces: []
  property bool musicOverlay: false
  // The automatic face: on or off, its situations in order, and the ignored ones.
  property bool autoFace: false
  property var autoOrder: []
  property var autoOff: []

  // One USB operation at a time: saving and rotating share `busy`.
  property bool busy: false
  property string busyKind: ""
  property string busyFile: ""
  property int progress: 0
  property string status: ""
  property bool statusError: false

  readonly property var rotations: [0, 1, 2, 3]
  // cover = crops to fill the circle, contain = fits it whole with borders,
  // stretch = stretches to 480×480.
  property string fit: "cover"
  readonly property var fits: ["cover", "contain", "stretch"]
  readonly property var fitIcons: ({ cover: "󰩨", contain: "󰊓", stretch: "󰁌" })

  // Keyboard cursor across faces -> media -> fit -> rotation (j/k/h/l/Enter)
  property string focusSection: "faces"
  property int selectedIndex: 0
  property bool cursorActive: false
  readonly property var visibleSections: {
    var s = []
    if (faces.length > 0) s.push("faces", "auto")
    if (files.length > 0) s.push("media")
    s.push("fit", "rotation")
    return s
  }
  function sectionCount(sec) {
    if (sec === "faces") return faces.length
    if (sec === "auto") return 1 + (autoFace ? autoOrder.length * 2 : 0)   // the switch, then each row's two buttons
    if (sec === "media") return files.length
    if (sec === "fit") return fits.length
    if (sec === "rotation") return rotations.length
    return 0
  }
  function clampCursor() {
    var secs = visibleSections
    if (secs.indexOf(focusSection) < 0) focusSection = secs[0]
    var c = sectionCount(focusSection)
    selectedIndex = c > 0 ? Math.max(0, Math.min(c - 1, selectedIndex)) : 0
  }
  function moveCursor(dx, dy) {
    var secs = visibleSections
    if (!secs.length) return
    if (!cursorActive) { cursorActive = true; clampCursor(); return }
    if (dy !== 0) {
      var si = Math.max(0, secs.indexOf(focusSection))
      focusSection = secs[Math.max(0, Math.min(secs.length - 1, si + dy))]
      clampCursor()
    } else if (dx !== 0) {
      var c = sectionCount(focusSection)
      if (c > 0) selectedIndex = (selectedIndex + dx + c) % c
    }
  }
  function activateCursor() {
    if (!cursorActive) return
    if (focusSection === "faces" && faces[selectedIndex]) put(faces[selectedIndex].path)
    else if (focusSection === "auto") {
      var row = Math.floor((selectedIndex - 1) / 2)
      if (selectedIndex === 0) setAutoFace(!autoFace)
      else if (selectedIndex % 2 === 1) toggleSituation(autoOrder[row])
      else raiseSituation(row)
    }
    else if (focusSection === "media" && files[selectedIndex]) put(files[selectedIndex].path)
    else if (focusSection === "fit" && fits[selectedIndex]) setFit(fits[selectedIndex])
    else if (focusSection === "rotation" && rotations[selectedIndex] !== undefined) rotate(rotations[selectedIndex])
  }
  readonly property string currentUrl: {
    if (!current) return ""
    var low = String(current).toLowerCase()
    if (low.endsWith(".mp4") || low.endsWith(".mkv") || low.endsWith(".webm") || low.endsWith(".mov")) return ""
    return "file://" + encodeURI(String(current)).replace(/#/g, "%23").replace(/\?/g, "%3F")
  }
  readonly property var currentMtime: {
    for (var i = 0; i < faces.length; i++) if (faces[i].path === current) return faces[i].mtime || 0
    for (var j = 0; j < files.length; j++) if (files[j].path === current) return files[j].mtime || 0
    return 0
  }

  function refresh() {
    if (!stateProc.running) stateProc.running = true
  }

  function readState(text) {
    try {
      var s = JSON.parse(text)
      root.connected = !!s.connected
      root.folder = s.folder || ""
      root.files = s.files || []
      root.current = s.current || ""
      root.rotation = s.rotation || 0
      root.fit = root.fits.indexOf(s.fit) >= 0 ? s.fit : "cover"
      root.streaming = !!s.streaming
      root.installed = s.installed !== false
      if (s.tool) root.tool = s.tool
      root.faces = s.faces && Array.isArray(s.faces.list) ? s.faces.list : []
      root.musicOverlay = !!(s.faces && s.faces.musicOverlay)
      root.autoFace = !!(s.faces && s.faces.auto)
      root.autoOrder = s.faces && Array.isArray(s.faces.autoOrder) ? s.faces.autoOrder : []
      root.autoOff = s.faces && Array.isArray(s.faces.autoOff) ? s.faces.autoOff : []
    } catch (e) {
      root.connected = false
    }
  }

  function baseName(path) {
    return String(path || "").split("/").pop()
  }

  // The last useful line of stderr: the CLI writes "error: ...".
  function errorLine(text) {
    var lines = String(text || "").split("\n").filter(function(l) { return l.trim() !== "" })
    var last = lines.length ? lines[lines.length - 1].trim() : ""
    return last.replace(/^error:\s*/, "").slice(0, 180) || "?"
  }

  function put(path) {
    if (root.busy || !root.connected || !root.installed) return
    root.busy = true
    root.busyKind = "save"
    root.busyFile = path
    root.progress = 0
    root.status = ""
    // Keeps the chosen fit when the file changes.
    usbProc.command = [root.tool, "poner", path, "--fit", root.fit]
    usbProc.running = true
  }

  // Puts the current file up again with another fit (the service changes it live).
  function setFit(f) {
    if (root.busy || !root.connected || !root.installed || f === root.fit) return
    if (root.fits.indexOf(f) < 0) return
    if (root.current === "") {
      root.status = strings.t("fitNoFile")
      root.statusError = true
      return
    }
    root.busy = true
    root.busyKind = "fit"
    root.busyFile = root.current
    root.progress = 0
    root.status = ""
    root.fit = f
    usbProc.command = [root.tool, "poner", root.current, "--fit", f]
    usbProc.running = true
  }

  function setFaces(key, value) {
    Quickshell.execDetached(["/usr/bin/python3", "-B", String(Qt.resolvedUrl("esferas.py")).replace(/^file:\/\//, ""),
                             "set", key, value])
  }
  function setMusicOverlay(on) {
    root.musicOverlay = on
    setFaces("musicOverlay", on ? "on" : "off")
  }
  function setAutoFace(on) {
    root.autoFace = on
    setFaces("auto", on ? "on" : "off")
  }
  function toggleSituation(name) {
    var at = autoOff.indexOf(name)
    root.autoOff = at >= 0 ? autoOff.filter(function(x) { return x !== name }) : autoOff.concat([name])
    setFaces("autoOff", autoOff.join(","))
  }
  function raiseSituation(row) {
    if (row < 1 || row >= autoOrder.length) return
    var next = autoOrder.slice()
    next.splice(row - 1, 0, next.splice(row, 1)[0])
    root.autoOrder = next
    setFaces("autoOrder", next.join(","))
  }

  function rotate(r) {
    if (root.busy || !root.connected || !root.installed || r === root.rotation) return
    root.busy = true
    root.busyKind = "rotate"
    root.progress = 0
    root.status = ""
    usbProc.command = [root.tool, "rotar", String(r * 90)]
    usbProc.running = true
  }

  function finish(code) {
    if (code === 0) {
      root.status = root.busyKind === "save"
        ? strings.t("saved").arg(root.baseName(root.busyFile))
        : root.busyKind === "fit" ? strings.t("fitted") : strings.t("rotated")
      root.statusError = false
    } else {
      root.status = strings.t("failed").arg(root.errorLine(usbErr.text))
      root.statusError = true
    }
    root.busy = false
    root.busyKind = ""
    root.refresh()
  }

  implicitWidth: button.implicitWidth
  implicitHeight: button.implicitHeight

  Component.onCompleted: refresh()
  onOpenedChanged: if (opened) {
    if (!root.busy) root.status = ""
    refresh()
  }

  // While the panel is open, a change in the media folder, the screen's
  // settings or the faces' state asks again within a moment. Plugging the
  // screen in and the service starting leave no file to watch, so a slow
  // check every 15 s stays for them.
  readonly property string home: Quickshell.env("HOME") || ""
  Variants {
    model: root.opened ? [root.folder, root.home + "/.config/AppotechLCD", root.home + "/.local/state/corico.minipantalla"]
      .filter(function(p) { return p !== "" }) : []
    FileView {
      required property string modelData
      path: modelData
      watchChanges: true
      printErrors: false
      onFileChanged: changedSoon.restart()
    }
  }
  Timer {
    id: changedSoon
    interval: 400
    onTriggered: if (!root.busy) root.refresh()
  }
  Timer {
    interval: 15000
    running: root.opened && !root.busy
    repeat: true
    onTriggered: root.refresh()
  }

  Process {
    id: stateProc
    command: ["/usr/bin/python3", "-B", root.backend, "state"]
    stdout: StdioCollector {
      waitForEnd: true
      onStreamFinished: root.readState(text)
    }
  }

  Process {
    id: usbProc
    // The CLI reports progress as "\r  saving...  42%".
    stdout: SplitParser {
      splitMarker: "\r"
      onRead: function(data) {
        var m = /(\d+)%/.exec(data)
        if (m) root.progress = Number(m[1])
      }
    }
    stderr: StdioCollector { id: usbErr; waitForEnd: true }
    onExited: function(exitCode, exitStatus) {
      // Lets stderr finish arriving before reading it.
      var code = exitCode
      Qt.callLater(function() { root.finish(code) })
    }
  }

  BarIconButton {
    id: button
    anchors.fill: parent
    bar: root.bar
    text: "󰋩"
    tooltipText: strings.t("title")
    opacity: root.connected ? 1 : 0.5
    onPressed: function(b) { root.toggle() }
  }

  KeyboardPanel {
    id: panel
    anchorItem: button
    owner: root
    bar: root.bar
    open: root.opened
    focusTarget: panel.loadedContent
    contentWidth: panel.fittedContentWidth(Style.space(420))
    contentHeight: panel.fittedContentHeight(panel.loadedContentHeight, Style.space(760))

    content: PanelKeyCatcher {
      id: keyCatcher
      implicitHeight: panelColumn.implicitHeight
      anchors.fill: parent
      onMoveRequested: function(dx, dy) { root.moveCursor(dx, dy) }
      onActivateRequested: root.activateCursor()
      onCloseRequested: root.close()
      onTabRequested: function(direction) { root.switchPanel(direction) }

      ScrollView {
        id: scrollArea
        anchors.fill: parent
        clip: true
        ScrollBar.horizontal.policy: ScrollBar.AlwaysOff
        ScrollBar.vertical.policy: panelColumn.implicitHeight > height ? ScrollBar.AsNeeded : ScrollBar.AlwaysOff

        Column {
          id: panelColumn
          width: scrollArea.availableWidth
          spacing: Style.space(14)

          // ---------- Round 2.1" Hardware Bezel Simulator Hero ----------
          Item {
            width: parent.width
            implicitHeight: Math.max(bezelPreview.height, heroLabels.implicitHeight)

            // Realistic circular 2.1" AX206 bezel with live animated rotation & fit preview
            Rectangle {
              id: bezelPreview
              width: Style.space(78)
              height: width
              radius: width / 2
              anchors.left: parent.left
              anchors.verticalCenter: parent.verticalCenter
              color: Qt.darker(Commons.Color.popups.background, 1.35)
              border.width: 2
              border.color: root.connected ? Commons.Color.accent : Qt.darker(root.bar.foreground, 1.8)

              Item {
                id: bezelInner
                anchors.fill: parent
                anchors.margins: Style.space(4)
                rotation: root.rotation * 90
                Behavior on rotation { NumberAnimation { duration: Style.duration(220); easing.type: Easing.OutCubic } }

                Image {
                  id: heroScreenImg
                  visible: false
                  anchors.fill: parent
                  readonly property var liveMtime: root.currentMtime
                  source: root.currentUrl
                  cache: false
                  sourceSize.width: 240
                  sourceSize.height: 240
                  fillMode: root.fit === "contain" ? Image.PreserveAspectFit : (root.fit === "stretch" ? Image.Stretch : Image.PreserveAspectCrop)
                  asynchronous: true
                  onLiveMtimeChanged: {
                    if (root.currentUrl !== "") {
                      source = ""
                      source = root.currentUrl
                    }
                  }
                }
                Rectangle {
                  id: heroMask
                  visible: false
                  anchors.fill: parent
                  radius: width / 2
                  layer.enabled: true
                }
                MultiEffect {
                  visible: root.currentUrl !== "" && heroScreenImg.status === Image.Ready
                  anchors.fill: parent
                  source: heroScreenImg
                  maskEnabled: true
                  maskSource: heroMask
                }
                Text {
                  visible: root.currentUrl === "" || heroScreenImg.status !== Image.Ready
                  anchors.centerIn: parent
                  textFormat: Text.PlainText
                  text: "󰋩"
                  color: root.bar.foreground
                  font.family: root.bar.fontFamily
                  font.pixelSize: Style.font.display
                }
              }
            }

            Column {
              id: heroLabels
              anchors.left: bezelPreview.right
              anchors.leftMargin: Style.space(14)
              anchors.right: parent.right
              anchors.verticalCenter: parent.verticalCenter
              spacing: Style.space(3)

              Text {
                text: strings.t("title")
                textFormat: Text.PlainText
                color: root.bar.foreground
                font.family: root.bar.fontFamily
                font.pixelSize: Style.font.title
                font.bold: true
                elide: Text.ElideRight
                width: parent.width
              }

              Text {
                textFormat: Text.PlainText
                text: !root.connected ? strings.t("disconnected")
                  : root.streaming ? strings.t("streaming") : strings.t("stopped")
                color: root.connected && root.streaming ? Qt.darker(root.bar.foreground, 1.4) : Commons.Color.accent
                font.family: root.bar.fontFamily
                font.pixelSize: Style.font.caption
                font.bold: true
                font.letterSpacing: 1.2
                elide: Text.ElideRight
                width: parent.width
              }

              Text {
                visible: root.current !== ""
                textFormat: Text.PlainText
                text: root.baseName(root.current) + " · " + Commons.I18n.formatNumber(root.rotation * 90) + "° · " + strings.t("fit." + root.fit)
                color: Qt.darker(root.bar.foreground, 1.4)
                font.family: root.bar.fontFamily
                font.pixelSize: Style.font.caption
                elide: Text.ElideRight
                width: parent.width
              }
            }
          }

          // ---------- CLI missing ----------
          Text {
            visible: !root.installed
            textFormat: Text.PlainText
            text: strings.t("missingCli")
            color: Commons.Color.accent
            font.family: root.bar.fontFamily
            font.pixelSize: Style.font.body
            wrapMode: Text.Wrap
            width: parent.width
          }

          // ---------- Progress / result ----------
          Rectangle {
            visible: root.busy || root.status !== ""
            width: parent.width
            height: statusCol.implicitHeight + Style.space(20)
            radius: Style.cornerRadius
            color: Style.hoverFillFor(root.bar.foreground, Commons.Color.accent)
            border.width: root.statusError ? 1 : 0
            border.color: Commons.Color.accent

            Column {
              id: statusCol
              anchors.left: parent.left
              anchors.right: parent.right
              anchors.verticalCenter: parent.verticalCenter
              anchors.margins: Style.space(10)
              spacing: Style.space(8)

              Text {
                textFormat: Text.PlainText
                text: root.busy
                  ? (root.busyKind === "save"
                      ? strings.t("saving").arg(root.baseName(root.busyFile))
                      : root.busyKind === "fit" ? strings.t("fitting") : strings.t("rotating"))
                  : root.status
                color: root.bar.foreground
                font.family: root.bar.fontFamily
                font.pixelSize: Style.font.body
                wrapMode: Text.Wrap
                width: parent.width
              }

              Rectangle {
                visible: root.busy
                width: parent.width
                height: Style.space(4)
                radius: Style.cornerRadius > 0 ? height / 2 : 0
                color: Qt.darker(root.bar.foreground, 2.5)

                Rectangle {
                  width: parent.width * Math.max(0, Math.min(100, root.progress)) / 100
                  height: parent.height
                  radius: parent.radius
                  color: Commons.Color.accent
                }
              }
            }
          }

          // ---------- Live faces ----------
          Column {
            visible: root.faces.length > 0
            width: parent.width
            spacing: Style.space(10)

            PanelSectionHeader {
              text: strings.t("faces")
              foreground: root.bar.foreground
              fontFamily: root.bar.fontFamily
            }

            Grid {
              id: faceGrid
              width: parent.width
              columns: 4
              spacing: Style.spacing.xs
              readonly property real cellWidth: (width - spacing * (columns - 1)) / columns

              Repeater {
                model: root.faces

                MediaTile {
                  required property var modelData
                  required property int index
                  file: ({ path: modelData.path, name: strings.t("face.name." + modelData.name), video: false, mtime: modelData.mtime || 0 })
                  width: faceGrid.cellWidth
                  hasCursor: root.cursorActive && root.focusSection === "faces" && root.selectedIndex === index
                }
              }
            }

            Text {
              textFormat: Text.PlainText
              text: strings.t("face.hint")
              color: Qt.darker(root.bar.foreground, 1.4)
              font.family: root.bar.fontFamily
              font.pixelSize: Style.font.caption
              wrapMode: Text.Wrap
              width: parent.width
            }

            Toggle {
              width: parent.width
              label: strings.t("auto")
              description: strings.t("autoDesc")
              checked: root.autoFace
              hasCursor: root.cursorActive && root.focusSection === "auto" && root.selectedIndex === 0
              foreground: root.bar.foreground
              fontFamily: root.bar.fontFamily
              onClicked: root.setAutoFace(!root.autoFace)
            }

            Column {
              visible: root.autoFace
              width: parent.width
              spacing: Style.spacing.xs

              Repeater {
                model: root.autoOrder

                Row {
                  id: situation
                  required property string modelData
                  required property int index
                  width: parent.width
                  spacing: Style.spacing.xs

                  Button {
                    width: situation.width - raise.width - situation.spacing
                    text: strings.t("auto." + situation.modelData)
                    active: root.autoOff.indexOf(situation.modelData) < 0
                    hasCursor: root.cursorActive && root.focusSection === "auto" && root.selectedIndex === situation.index * 2 + 1
                    bordered: true
                    foreground: root.bar.foreground
                    fontFamily: root.bar.fontFamily
                    fontSize: Style.font.caption
                    onClicked: root.toggleSituation(situation.modelData)
                  }

                  Button {
                    id: raise
                    iconText: "󰁝"
                    tooltipText: strings.t("auto.raise")
                    enabled: situation.index > 0
                    hasCursor: root.cursorActive && root.focusSection === "auto" && root.selectedIndex === situation.index * 2 + 2
                    bordered: true
                    foreground: root.bar.foreground
                    fontFamily: root.bar.fontFamily
                    fontSize: Style.font.caption
                    onClicked: root.raiseSituation(situation.index)
                  }
                }
              }
            }

            Toggle {
              visible: !root.autoFace   // the automatic face has its own music
              width: parent.width
              label: strings.t("musicOverlay")
              description: strings.t("musicOverlayDesc")
              checked: root.musicOverlay
              foreground: root.bar.foreground
              fontFamily: root.bar.fontFamily
              onClicked: root.setMusicOverlay(!root.musicOverlay)
            }
          }

          PanelSeparator {
            visible: root.faces.length > 0
            foreground: root.bar.foreground
          }

          // ---------- Files ----------
          Column {
            width: parent.width
            spacing: Style.space(10)

            PanelSectionHeader {
              text: strings.t("media")
              foreground: root.bar.foreground
              fontFamily: root.bar.fontFamily
            }

            Text {
              visible: root.files.length === 0
              textFormat: Text.PlainText
              text: strings.t("empty").arg(root.folder.replace(Quickshell.env("HOME"), "~"))
              color: Qt.darker(root.bar.foreground, 1.4)
              font.family: root.bar.fontFamily
              font.pixelSize: Style.font.caption
              wrapMode: Text.Wrap
              width: parent.width
            }

            Grid {
              id: mediaGrid
              visible: root.files.length > 0
              width: parent.width
              columns: 3
              spacing: Style.spacing.xs
              readonly property real cellWidth: (width - spacing * (columns - 1)) / columns

              Repeater {
                model: root.files

                MediaTile {
                  required property var modelData
                  required property int index
                  file: modelData
                  width: mediaGrid.cellWidth
                  hasCursor: root.cursorActive && root.focusSection === "media" && root.selectedIndex === index
                }
              }
            }

            Row {
              spacing: Style.spacing.xs

              Button {
                text: strings.t("openFolder")
                iconText: "󰉋"
                bordered: true
                foreground: root.bar.foreground
                fontFamily: root.bar.fontFamily
                fontSize: Style.font.caption
                onClicked: if (root.folder) Quickshell.execDetached(["xdg-open", root.folder])
              }

              Button {
                text: strings.t("refresh")
                iconText: "󰑐"
                bordered: true
                foreground: root.bar.foreground
                fontFamily: root.bar.fontFamily
                fontSize: Style.font.caption
                onClicked: root.refresh()
              }
            }
          }

          PanelSeparator { foreground: root.bar.foreground }

          // ---------- Fit ----------
          Column {
            width: parent.width
            spacing: Style.space(10)

            PanelSectionHeader {
              text: strings.t("fit")
              foreground: root.bar.foreground
              fontFamily: root.bar.fontFamily
            }

            Grid {
              id: fitRow
              width: parent.width
              columns: root.fits.length
              spacing: Style.spacing.xs
              readonly property real cellWidth: (width - spacing * (columns - 1)) / columns

              Repeater {
                model: root.fits

                Button {
                  required property string modelData
                  required property int index
                  width: fitRow.cellWidth
                  text: strings.t("fit." + modelData)
                  iconText: root.fitIcons[modelData] || ""
                  active: root.fit === modelData
                  hasCursor: root.cursorActive && root.focusSection === "fit" && root.selectedIndex === index
                  enabled: root.connected && root.installed && !root.busy && root.current !== ""
                  bordered: true
                  foreground: root.bar.foreground
                  fontFamily: root.bar.fontFamily
                  fontSize: Style.font.caption
                  horizontalPadding: Style.spacing.xs
                  onClicked: root.setFit(modelData)
                }
              }
            }
          }

          PanelSeparator { foreground: root.bar.foreground }

          // ---------- Rotation ----------
          Column {
            width: parent.width
            spacing: Style.space(10)

            PanelSectionHeader {
              text: strings.t("rotation")
              foreground: root.bar.foreground
              fontFamily: root.bar.fontFamily
            }

            Grid {
              id: rotationRow
              width: parent.width
              columns: root.rotations.length
              spacing: Style.spacing.xs
              readonly property real cellWidth: (width - spacing * (columns - 1)) / columns

              Repeater {
                model: root.rotations

                Button {
                  required property int modelData
                  required property int index
                  width: rotationRow.cellWidth
                  text: Commons.I18n.formatNumber(modelData * 90) + "°"
                  active: root.rotation === modelData
                  hasCursor: root.cursorActive && root.focusSection === "rotation" && root.selectedIndex === index
                  enabled: root.connected && root.installed && !root.busy
                  bordered: true
                  foreground: root.bar.foreground
                  fontFamily: root.bar.fontFamily
                  fontSize: Style.font.caption
                  horizontalPadding: Style.spacing.xs
                  onClicked: root.rotate(modelData)
                }
              }
            }
          }
        }
      }
    }
  }

  // A file's circular thumbnail matching the round 2.1" hardware display.
  component MediaTile: Rectangle {
    id: tile
    property var file: ({})
    property bool hasCursor: false
    readonly property bool isCurrent: file.path === root.current
    readonly property bool isBusy: root.busy && root.busyFile === file.path

    height: width + tileName.implicitHeight + Style.space(8)
    radius: Style.cornerRadius
    color: tileMouse.containsMouse || hasCursor
      ? Style.hoverFillFor(root.bar.foreground, Commons.Color.accent)
      : "transparent"
    border.width: isCurrent || hasCursor ? 2 : 1
    border.color: isCurrent || hasCursor ? Commons.Color.accent : Qt.rgba(root.bar.foreground.r, root.bar.foreground.g, root.bar.foreground.b, 0.16)
    opacity: root.busy && !isBusy ? 0.5 : 1

    Item {
      id: thumbBox
      x: Style.space(6)
      y: Style.space(5)
      width: tile.width - Style.space(12)
      height: width

      Image {
        id: thumbImg
        readonly property string fileUrl: tile.file.video || !tile.file.path
          ? ""
          : "file://" + encodeURI(String(tile.file.path)).replace(/#/g, "%23").replace(/\?/g, "%3F")
        readonly property var fileMtime: tile.file.mtime || 0
        visible: false
        anchors.fill: parent
        source: fileUrl
        cache: false
        sourceSize.width: 192
        sourceSize.height: 192
        fillMode: Image.PreserveAspectCrop
        asynchronous: true
        onFileMtimeChanged: {
          if (fileUrl !== "") {
            source = ""
            source = fileUrl
          }
        }
      }
      Rectangle {
        id: thumbMask
        visible: false
        anchors.fill: parent
        radius: width / 2
        layer.enabled: true
      }
      MultiEffect {
        visible: !tile.file.video && thumbImg.status === Image.Ready
        anchors.fill: parent
        source: thumbImg
        maskEnabled: true
        maskSource: thumbMask
      }
      Rectangle {
        anchors.fill: parent
        radius: width / 2
        color: tile.file.video ? Qt.rgba(root.bar.foreground.r, root.bar.foreground.g, root.bar.foreground.b, 0.08) : "transparent"
        border.width: tile.isCurrent ? 2 : 1
        border.color: tile.isCurrent ? Commons.Color.accent : Qt.rgba(root.bar.foreground.r, root.bar.foreground.g, root.bar.foreground.b, 0.24)
      }

      Text {
        visible: !!tile.file.video
        anchors.centerIn: parent
        textFormat: Text.PlainText
        text: "󰕧"
        color: root.bar.foreground
        font.family: root.bar.fontFamily
        font.pixelSize: Style.font.display
      }

      Text {
        visible: tile.isCurrent
        anchors.horizontalCenter: parent.horizontalCenter
        anchors.bottom: parent.bottom
        anchors.bottomMargin: Style.space(4)
        textFormat: Text.PlainText
        text: "●"
        color: Commons.Color.accent
        style: Text.Outline
        styleColor: "black"
        font.family: root.bar.fontFamily
        font.pixelSize: Style.font.caption
        font.bold: true
      }
    }

    Text {
      id: tileName
      anchors.top: thumbBox.bottom
      anchors.topMargin: Style.space(2)
      anchors.horizontalCenter: parent.horizontalCenter
      width: parent.width - Style.space(8)
      textFormat: Text.PlainText
      text: tile.file.name || ""
      color: root.bar.foreground
      font.family: root.bar.fontFamily
      font.pixelSize: Style.font.caption
      elide: Text.ElideMiddle
      horizontalAlignment: Text.AlignHCenter
    }

    MouseArea {
      id: tileMouse
      anchors.fill: parent
      hoverEnabled: true
      cursorShape: root.busy || !root.connected ? Qt.ArrowCursor : Qt.PointingHandCursor
      onClicked: root.put(tile.file.path)
    }
  }
}
