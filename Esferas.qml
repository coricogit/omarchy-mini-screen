import QtQuick
import Quickshell
import Quickshell.Io

// The plugin's service: keeps the live faces up to date (esferas.py). It
// redraws only the one on the screen, and only when something visible changes.
Scope {
  id: root

  property var shell: null
  property var manifest: null

  Process {
    id: esferas
    running: true
    command: ["/usr/bin/python3", "-B", String(Qt.resolvedUrl("esferas.py")).replace(/^file:\/\//, "")]
    stderr: SplitParser { onRead: function(line) { console.warn("corico.minipantalla esferas:", line.slice(0, 200)) } }
    // If it fails, it tries again after a pause.
    onExited: restart.start()
  }

  Timer {
    id: restart
    interval: 10000
    onTriggered: esferas.running = true
  }
}
