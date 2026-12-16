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
var observations: [String] = []

func finish(_ clicked: Bool) -> Never {
    let admitted = onConsole && clicked
    let receipt: [String: Any] = [
        "sourceCommit": CommandLine.arguments.dropFirst(2).first ?? "unknown",
        "os": ProcessInfo.processInfo.operatingSystemVersionString,
        "onConsole": onConsole,
        "accessibilityAllowed": accessibility,
        "nativeInputAllowed": nativeInput,
        "screenCaptureAllowed": screenCapture,
        "ownWindowReceivedClick": clicked,
        "observations": observations,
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

guard onConsole else { finish(false) }

final class ClickListener: NSObject {
    @objc func clicked(_ sender: NSButton) { finish(true) }
}

final class DesktopProbe: NSObject, NSApplicationDelegate {
    private let listener = ClickListener()
    private let window = NSWindow(
        contentRect: NSRect(x: 0, y: 0, width: 500, height: 240),
        styleMask: [.titled], backing: .buffered, defer: false
    )
    private let button = NSButton()
    private var eventMonitor: Any?

    func applicationDidFinishLaunching(_ notification: Notification) {
        observations.append("appkit-finished-launching")
        button.title = "Confirm local native input"
        button.target = listener
        button.action = #selector(ClickListener.clicked(_:))
        button.frame = NSRect(x: 100, y: 95, width: 300, height: 50)
        window.title = "ModSync desktop preflight"
        window.contentView?.addSubview(button)
        window.center()
        window.makeKeyAndOrderFront(nil)
        NSApplication.shared.activate()
        eventMonitor = NSEvent.addLocalMonitorForEvents(matching: [.leftMouseDown, .leftMouseUp]) { event in
            if event.window === self.window {
                observations.append("owned-window-mouse-\(event.type.rawValue)")
            }
            return event
        }
        recordAnchor()
    }

    private func recordAnchor() {
        guard window.isVisible, let primary = NSScreen.screens.first else { finish(false) }
        let anchor = button.convert(NSPoint(x: button.bounds.midX, y: button.bounds.midY), to: nil)
        let screenPoint = window.convertPoint(toScreen: anchor)
        let point: [String: Any] = ["pid": ProcessInfo.processInfo.processIdentifier,
                                   "x": screenPoint.x, "y": primary.frame.maxY - screenPoint.y]
        do {
            let data = try JSONSerialization.data(withJSONObject: point)
            try data.write(to: output.appendingPathComponent("target.json"), options: .atomic)
        } catch {
            observations.append("could-not-serialize-anchor")
            finish(false)
        }
    }
}

let application = NSApplication.shared
observations.append("regular-activation-policy-\(application.setActivationPolicy(.regular))")
let probe = DesktopProbe()
application.delegate = probe
DispatchQueue.main.asyncAfter(deadline: .now() + 25) { finish(false) }
withExtendedLifetime(probe) { application.run() }
