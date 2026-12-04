import QtQuick
import Quickshell
import Quickshell.Io

// El servicio del plugin: mantiene al día las esferas en vivo (esferas.py).
// Solo redibuja la que está en la pantalla, y solo cuando cambia algo visible.
Scope {
  id: root

  property var shell: null
  property var manifest: null

  Process {
    id: esferas
    running: true
    command: ["/usr/bin/python3", "-B", String(Qt.resolvedUrl("esferas.py")).replace(/^file:\/\//, "")]
    stderr: SplitParser { onRead: function(line) { console.warn("corico.minipantalla esferas:", line.slice(0, 200)) } }
    // Si falla, vuelve a intentarlo tras una pausa.
    onExited: restart.start()
  }

  Timer {
    id: restart
    interval: 10000
    onTriggered: esferas.running = true
  }
}
