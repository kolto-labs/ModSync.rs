import ApplicationServices
import AppKit
import CoreGraphics
import Foundation

let output = URL(fileURLWithPath: CommandLine.arguments[1], isDirectory: true)
let session = CGSessionCopyCurrentDictionary() as? [String: Any]
let onConsole = session?[kCGSessionOnConsoleKey as String] as? Bool ?? false
let accessibility = AXIsProcessTrusted()
let nativeInput = CGPreflightPostEventAccess()
let screenCapture = CGPreflightScreenCaptureAccess()

func finish(_ clicked: Bool) -> Never {
    let admitted = onConsole && accessibility && nativeInput && screenCapture && clicked
    let receipt: [String: Any] = [
        "sourceCommit": ProcessInfo.processInfo.environment["GITHUB_SHA"] ?? "unknown",
        "os": ProcessInfo.processInfo.operatingSystemVersionString,
        "onConsole": onConsole,
        "accessibilityAllowed": accessibility,
        "nativeInputAllowed": nativeInput,
        "screenCaptureAllowed": screenCapture,
        "ownWindowReceivedClick": clicked,
        "status": admitted ? "interactive-preflight-passed" : "interactive-preflight-blocked",
    ]
    do {
        let data = try JSONSerialization.data(withJSONObject: receipt, options: [.prettyPrinted, .sortedKeys])
        try data.write(to: output.appendingPathComponent("preflight.json"), options: .atomic)
        if let text = String(data: data, encoding: .utf8) { print(text) }
    } catch {
        fputs("Could not save the desktop preflight receipt: \(error)\n", stderr)
        exit(2)
    }
    exit(admitted ? 0 : 1)
}

guard onConsole && accessibility && nativeInput && screenCapture else { finish(false) }

final class ClickListener: NSObject {
    @objc func clicked(_ sender: NSButton) { finish(true) }
}

let application = NSApplication.shared
application.setActivationPolicy(.regular)
let window = NSWindow(
    contentRect: NSRect(x: 0, y: 0, width: 500, height: 240),
    styleMask: [.titled], backing: .buffered, defer: false
)
window.title = "ModSync desktop preflight"
window.center()
let listener = ClickListener()
let button = NSButton(title: "Confirm local native input", target: listener, action: #selector(ClickListener.clicked(_:)))
button.frame = NSRect(x: 100, y: 95, width: 300, height: 50)
window.contentView?.addSubview(button)

DispatchQueue.main.asyncAfter(deadline: .now() + 0.5) {
    window.makeKeyAndOrderFront(nil)
    application.activate()
}
DispatchQueue.main.asyncAfter(deadline: .now() + 1.5) {
    guard application.isActive, window.isKeyWindow, let mainScreen = NSScreen.screens.first else { finish(false) }
    let anchor = button.convert(NSPoint(x: button.bounds.midX, y: button.bounds.midY), to: nil)
    let screenPoint = window.convertPoint(toScreen: anchor)
    let eventPoint = CGPoint(x: screenPoint.x, y: mainScreen.frame.maxY - screenPoint.y)
    guard let down = CGEvent(mouseEventSource: nil, mouseType: .leftMouseDown, mouseCursorPosition: eventPoint, mouseButton: .left),
          let up = CGEvent(mouseEventSource: nil, mouseType: .leftMouseUp, mouseCursorPosition: eventPoint, mouseButton: .left)
    else { finish(false) }
    down.post(tap: .cghidEventTap)
    up.post(tap: .cghidEventTap)
}
DispatchQueue.main.asyncAfter(deadline: .now() + 5) { finish(false) }
withExtendedLifetime(listener) { application.run() }
