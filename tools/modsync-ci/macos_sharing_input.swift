import ApplicationServices
import AppKit
import Foundation

let receiptURL = URL(fileURLWithPath: CommandLine.arguments[1])
let data = try Data(contentsOf: receiptURL)
let anchor = try JSONSerialization.jsonObject(with: data) as? [String: Any]
guard let pid = anchor?["pid"] as? Int32,
      let x = anchor?["x"] as? Double,
      let y = anchor?["y"] as? Double,
      let app = NSRunningApplication(processIdentifier: pid),
      app.bundleIdentifier == "org.koltolabs.modsync.desktop-preflight",
      CGPreflightPostEventAccess(), CGPreflightScreenCaptureAccess()
else {
    fputs("Input or capture unavailable from the runner, or the owned target is missing\n", stderr)
    exit(2)
}
_ = app.activate(options: [.activateIgnoringOtherApps])
for _ in 0..<20 {
    if NSWorkspace.shared.frontmostApplication?.processIdentifier == pid { break }
    Thread.sleep(forTimeInterval: 0.1)
}
guard NSWorkspace.shared.frontmostApplication?.processIdentifier == pid else {
    fputs("The owned preflight application never became frontmost\n", stderr)
    exit(3)
}
let point = CGPoint(x: x, y: y)
let source = CGEventSource(stateID: .combinedSessionState)
guard let down = CGEvent(mouseEventSource: source, mouseType: .leftMouseDown, mouseCursorPosition: point, mouseButton: .left),
      let up = CGEvent(mouseEventSource: source, mouseType: .leftMouseUp, mouseCursorPosition: point, mouseButton: .left)
else { exit(4) }
down.setIntegerValueField(.mouseEventClickState, value: 1)
up.setIntegerValueField(.mouseEventClickState, value: 1)
down.post(tap: .cghidEventTap)
Thread.sleep(forTimeInterval: 0.15)
up.post(tap: .cghidEventTap)
print("Posted a native mouse click to the owned foreground probe")
