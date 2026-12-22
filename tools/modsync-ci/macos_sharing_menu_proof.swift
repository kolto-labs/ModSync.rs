import ApplicationServices
import AppKit
import Darwin
import Foundation

func record(_ message: String) {
    fputs(message + "\n", stderr)
}

func attribute(_ element: AXUIElement, _ name: String) -> CFTypeRef? {
    _ = AXUIElementSetMessagingTimeout(element, 1.5)
    var value: CFTypeRef?
    return AXUIElementCopyAttributeValue(element, name as CFString, &value) == .success ? value : nil
}

func node(_ value: CFTypeRef?) -> AXUIElement? {
    guard let value, CFGetTypeID(value) == AXUIElementGetTypeID() else { return nil }
    return (value as! AXUIElement)
}

func children(_ element: AXUIElement) -> [AXUIElement] {
    attribute(element, kAXChildrenAttribute) as? [AXUIElement] ?? []
}

func label(_ element: AXUIElement) -> String {
    [kAXTitleAttribute, kAXDescriptionAttribute, kAXValueAttribute].compactMap {
        attribute(element, $0) as? String
    }.joined(separator: " ")
}

func descendants(_ element: AXUIElement, depth: Int) -> [AXUIElement] {
    guard depth > 0 else { return [element] }
    return [element] + children(element).flatMap { descendants($0, depth: depth - 1) }
}

func firstMatch(
    _ element: AXUIElement, depth: Int, matches: (AXUIElement) -> Bool
) -> AXUIElement? {
    if matches(element) { return element }
    guard depth > 0 else { return nil }
    for child in children(element).reversed() {
        if let found = firstMatch(child, depth: depth - 1, matches: matches) { return found }
    }
    return nil
}

func waitFor<T>(_ reason: String, _ read: () throws -> T?) throws -> T {
    let end = ProcessInfo.processInfo.systemUptime + 45
    while ProcessInfo.processInfo.systemUptime < end {
        if let value = try read() { return value }
        let next = Date(timeIntervalSinceNow: 0.25)
        RunLoop.current.run(until: next)
        Thread.sleep(forTimeInterval: max(0, next.timeIntervalSinceNow))
    }
    throw Failure.timeout(reason)
}

enum Failure: Error { case denied, timeout(String), coordinates(String), event }

func hitPoint(_ element: AXUIElement) -> CGPoint? {
    var point = CGPoint.zero
    var size = CGSize.zero
    guard let position = attribute(element, kAXPositionAttribute),
          CFGetTypeID(position) == AXValueGetTypeID(),
          let bounds = attribute(element, kAXSizeAttribute),
          CFGetTypeID(bounds) == AXValueGetTypeID(),
          AXValueGetValue(position as! AXValue, .cgPoint, &point),
          AXValueGetValue(bounds as! AXValue, .cgSize, &size),
          size.width > 0, size.height > 0
    else { return nil }
    point = CGPoint(x: point.x + size.width / 2, y: point.y + size.height / 2)
    return CGDisplayBounds(CGMainDisplayID()).contains(point) ? point : nil
}

func click(_ element: AXUIElement) throws {
    guard let point = hitPoint(element) else { throw Failure.coordinates(label(element)) }
    let source = CGEventSource(stateID: .combinedSessionState)
    guard let down = CGEvent(mouseEventSource: source, mouseType: .leftMouseDown, mouseCursorPosition: point, mouseButton: .left),
          let up = CGEvent(mouseEventSource: source, mouseType: .leftMouseUp, mouseCursorPosition: point, mouseButton: .left)
    else { throw Failure.event }
    down.setIntegerValueField(.mouseEventClickState, value: 1)
    up.setIntegerValueField(.mouseEventClickState, value: 1)
    down.post(tap: .cghidEventTap)
    Thread.sleep(forTimeInterval: 0.15)
    up.post(tap: .cghidEventTap)
}

func run() throws {
    guard AXIsProcessTrusted(), CGPreflightPostEventAccess(), CGPreflightScreenCaptureAccess()
    else { throw Failure.denied }
    let bundleIdentifier = "org.koltolabs.modsync.menu-proof"
    let expectedPID = CommandLine.arguments.last.flatMap { Int32($0) }
    let target = try waitFor("ModSync PID") {
        if let expectedPID { return NSRunningApplication(processIdentifier: expectedPID) }
        return NSRunningApplication.runningApplications(withBundleIdentifier: bundleIdentifier).first
    }
    let app = AXUIElementCreateApplication(target.processIdentifier)
    let window = try waitFor("ModSync window") {
        (attribute(app, kAXWindowsAttribute) as? [AXUIElement])?.first {
            attribute($0, kAXMinimizeButtonAttribute) != nil
        }
    }
    let statusBar = try waitFor("ModSync menu bar") { node(attribute(app, kAXExtrasMenuBarAttribute)) }
    func statusItem() -> AXUIElement? {
        descendants(statusBar, depth: 2).first {
            (attribute($0, kAXRoleAttribute) as? String) == kAXMenuBarItemRole
                && label($0).contains("ModSync")
                && hitPoint($0) != nil
        }
    }
    let active = CommandLine.arguments.contains("--active")
    func button(_ title: String) -> AXUIElement? {
        firstMatch(window, depth: 14) { element in
            let role = attribute(element, kAXRoleAttribute) as? String
            guard role == kAXButtonRole || role == kAXDisclosureTriangleRole else { return false }
            let labels = [kAXTitleAttribute, kAXDescriptionAttribute].compactMap {
                attribute(element, $0) as? String
            }
            return labels.contains { value in
                    value == title || (title == "Fetch Downloads" && value.hasSuffix(" \(title)"))
                }
                && (attribute(element, kAXEnabledAttribute) as? Bool) != false
        }
    }
    func activate(_ title: String) throws {
        try click(waitFor(title) { button(title) })
    }
    func archiveIsSharing() -> Bool {
        descendants(window, depth: 14).contains { label($0).hasPrefix("Active: ") }
    }
    if active {
        if button("Fetch Downloads") == nil {
            try activate("Guide and settings")
            try activate("Downloads")
        }
        try activate("Fetch Downloads")
        var openedOptions = false
        var resumed = false
        let _: Bool = try waitFor("active original archive sharing") {
            if archiveIsSharing() { return true }
            if !openedOptions, let options = button("Network options") {
                try click(options)
                openedOptions = true
            }
            if !resumed, let resume = button("Resume") {
                try click(resume)
                resumed = true
            }
            return nil
        }
        record("Original archive reached active sharing")
    }
    _ = try waitFor("visible ModSync sharing status item", statusItem)
    let control = active ? kAXCloseButtonAttribute : kAXMinimizeButtonAttribute
    try click(waitFor("ModSync window control") { node(attribute(window, control)) })
    let _: Bool = try waitFor("ModSync window minimization") {
        (attribute(window, kAXMinimizedAttribute) as? Bool) == true ? true : nil
    }
    record("Minimized the ModSync window")
    try click(waitFor("visible sharing status item after minimization", statusItem))
    func menuItem(_ title: String) -> AXUIElement? {
        descendants(statusBar, depth: 5).first {
            (attribute($0, kAXRoleAttribute) as? String) == kAXMenuItemRole
                && label($0).contains(title) && hitPoint($0) != nil
        }
    }
    let open = try waitFor("Open ModSync item") { menuItem("Open ModSync") }
    _ = try waitFor("Pause item") { menuItem("Pause sharing") }
    _ = try waitFor("Resume item") { menuItem("Resume sharing") }
    _ = try waitFor("Quit item") { menuItem("Quit ModSync") }
    record("Verified Open, Pause, Resume and Quit in the native sharing menu")
    try click(open)
    let _: Bool = try waitFor("same window restored") {
        (attribute(window, kAXMinimizedAttribute) as? Bool) == false ? true : nil
    }
    record("Restored the same ModSync window")
    func choose(_ title: String) throws {
        record("Selecting native menu item: \(title)")
        let _: Bool = try waitFor("previous sharing menu dismissed") {
            menuItem("Open ModSync") == nil ? true : nil
        }
        try click(waitFor("sharing status item after reopen", statusItem))
        try click(waitFor(title) {
            guard let row = menuItem(title), (attribute(row, kAXEnabledAttribute) as? Bool) == true else { return nil }
            return row
        })
    }
    if active {
        try choose("Pause sharing")
        let _: Bool = try waitFor("archive paused") {
            descendants(window, depth: 14).contains { label($0).hasPrefix("Paused: ") } ? true : nil
        }
        record("Paused the active archive from the AppKit menu")
        try choose("Resume sharing")
        let _: Bool = try waitFor("archive sharing after resume") { archiveIsSharing() ? true : nil }
        record("Resumed the active archive from the AppKit menu")
        try activate("Raw document")
        _ = try waitFor("raw guide editor") { button("Render current guide") }
        try choose("Quit ModSync")
        try activate("Keep open")
        _ = try waitFor("quit guard dismissed") { button("Keep open") == nil ? true : nil }
        record("Cancelled guarded Quit while sharing")
        try choose("Quit ModSync")
        try activate("Stop and close")
    } else {
        try choose("Quit ModSync")
    }
    let _: Bool = try waitFor("ModSync exit") {
        if target.isTerminated { return true }
        return Darwin.kill(target.processIdentifier, 0) == -1 && errno == ESRCH ? true : nil
    }
    record(active ? "Confirmed guarded Quit and stopped the active desktop app" : "Quit the idle desktop app from the sharing menu")
}
do {
    try run()
} catch {
    fputs("Native ModSync menu proof failed: \(error)\n", stderr)
    exit(1)
}
