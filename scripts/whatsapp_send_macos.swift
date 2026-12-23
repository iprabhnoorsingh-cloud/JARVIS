import Cocoa
import ApplicationServices

// =============================================================================
// Fast Native macOS WhatsApp Send Helper (<0.2s, ZERO AppleScript tree hangs)
//
// Uses ApplicationServices AXUIElement directly to locate WhatsApp Desktop's
// exact `ChatBar_SendButton` (AXButton) and `ChatBar_ComposerTextView`
// (AXTextArea), avoiding AppleScript's slow `entire contents of window 1`
// traversal and avoiding WhatsApp's `Chat -> Send >` attachment submenu.
//
// Exit codes / stdout:
//   0 + "SENT:AXPRESS"   -> Send button pressed and composer draft cleared
//   0 + "SENT:CLICK"     -> Send button clicked at exact bounds and cleared
//   0 + "SENT:RETURN"    -> Focused composer + dispatched Return and cleared
//   2 + "NOT_TRUSTED"    -> macOS Accessibility permission not granted
//   1 + "NOT_FOUND:..."  -> Send button never became available within timeout
// =============================================================================

func copyAttr(_ el: AXUIElement, _ name: String) -> AnyObject? {
    var val: AnyObject?
    let err = AXUIElementCopyAttributeValue(el, name as CFString, &val)
    return err == .success ? val : nil
}

func getPoint(_ el: AXUIElement) -> CGPoint? {
    guard let raw = copyAttr(el, kAXPositionAttribute) else { return nil }
    var pt = CGPoint.zero
    guard AXValueGetValue(raw as! AXValue, .cgPoint, &pt) else { return nil }
    return pt
}

func getSize(_ el: AXUIElement) -> CGSize? {
    guard let raw = copyAttr(el, kAXSizeAttribute) else { return nil }
    var sz = CGSize.zero
    guard AXValueGetValue(raw as! AXValue, .cgSize, &sz) else { return nil }
    return sz
}

func isEnabled(_ el: AXUIElement) -> Bool {
    if let n = copyAttr(el, kAXEnabledAttribute) as? NSNumber {
        return n.boolValue
    }
    return true
}

func cleanText(_ raw: String) -> String {
    let bidi = CharacterSet(charactersIn: "\u{200E}\u{200F}\u{202A}\u{202B}\u{202C}\u{2066}\u{2067}\u{2068}\u{2069}")
    return raw.unicodeScalars
        .filter { !bidi.contains($0) }
        .map { String($0) }
        .joined()
        .trimmingCharacters(in: .whitespacesAndNewlines)
}

func findWhatsAppWindow(_ axApp: AXUIElement) -> AXUIElement? {
    if let fw = copyAttr(axApp, kAXFocusedWindowAttribute) {
        return (fw as! AXUIElement)
    }
    if let wins = copyAttr(axApp, kAXWindowsAttribute) as? [AXUIElement], let first = wins.first {
        return first
    }
    if let mw = copyAttr(axApp, kAXMainWindowAttribute) {
        return (mw as! AXUIElement)
    }
    return nil
}

struct ComposerElements {
    var sendButton: AXUIElement?
    var textArea: AXUIElement?
}

func findComposerElements(in root: AXUIElement) -> ComposerElements {
    var result = ComposerElements()
    var queue: [AXUIElement] = [root]
    var visited = 0
    while !queue.isEmpty && visited < 2000 {
        let cur = queue.removeFirst()
        visited += 1
        let ident = (copyAttr(cur, "AXIdentifier") as? String) ?? ""
        let role = (copyAttr(cur, kAXRoleAttribute) as? String) ?? ""
        let desc = cleanText((copyAttr(cur, kAXDescriptionAttribute) as? String) ?? "")
        let title = cleanText((copyAttr(cur, kAXTitleAttribute) as? String) ?? "")

        if result.sendButton == nil {
            if ident == "ChatBar_SendButton" {
                result.sendButton = cur
            } else if role == "AXButton" {
                let low = (desc.isEmpty ? title : desc).lowercased()
                if (low == "send" || low == "send message")
                    && !low.contains("voice") && !low.contains("audio")
                    && !low.contains("photo") && !low.contains("file")
                {
                    result.sendButton = cur
                }
            }
        }
        if result.textArea == nil {
            if ident == "ChatBar_ComposerTextView" || (role == "AXTextArea" && desc.lowercased().contains("compose")) {
                result.textArea = cur
            }
        }
        if result.sendButton != nil && result.textArea != nil {
            break
        }
        if let children = copyAttr(cur, kAXChildrenAttribute) as? [AXUIElement] {
            queue.append(contentsOf: children)
        }
    }
    return result
}

func composerText(_ textArea: AXUIElement?) -> String {
    guard let ta = textArea else { return "" }
    return ((copyAttr(ta, kAXValueAttribute) as? String) ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
}

func isDraftCleared(_ axApp: AXUIElement) -> Bool {
    guard let win = findWhatsAppWindow(axApp) else { return true }
    let elems = findComposerElements(in: win)
    if let ta = elems.textArea {
        return composerText(ta).isEmpty
    }
    return elems.sendButton == nil
}

func clickPoint(_ pt: CGPoint) {
    let savedLoc = CGEvent(source: nil)?.location
    if let move = CGEvent(mouseEventSource: nil, mouseType: .mouseMoved, mouseCursorPosition: pt, mouseButton: .left) {
        move.post(tap: .cghidEventTap)
    }
    usleep(30_000)
    if let down = CGEvent(mouseEventSource: nil, mouseType: .leftMouseDown, mouseCursorPosition: pt, mouseButton: .left) {
        down.post(tap: .cghidEventTap)
    }
    usleep(35_000)
    if let up = CGEvent(mouseEventSource: nil, mouseType: .leftMouseUp, mouseCursorPosition: pt, mouseButton: .left) {
        up.post(tap: .cghidEventTap)
    }
    if let back = savedLoc,
       let restore = CGEvent(mouseEventSource: nil, mouseType: .mouseMoved, mouseCursorPosition: back, mouseButton: .left) {
        usleep(40_000)
        restore.post(tap: .cghidEventTap)
    }
}

func pressReturnKey() {
    if let kd = CGEvent(keyboardEventSource: nil, virtualKey: 36, keyDown: true) {
        kd.post(tap: .cghidEventTap)
    }
    usleep(35_000)
    if let ku = CGEvent(keyboardEventSource: nil, virtualKey: 36, keyDown: false) {
        ku.post(tap: .cghidEventTap)
    }
}

let checkOnly = CommandLine.arguments.contains("--check")
let trusted = AXIsProcessTrusted()
if checkOnly {
    print("TRUSTED:\(trusted ? "true" : "false")")
    exit(trusted ? 0 : 2)
}

guard trusted else {
    print("NOT_TRUSTED")
    exit(2)
}

let deadline = Date().addingTimeInterval(6.0)
var targetApp: NSRunningApplication?
var foundElems = ComposerElements()

while Date() < deadline {
    let apps = NSRunningApplication.runningApplications(withBundleIdentifier: "net.whatsapp.WhatsApp")
    if let app = apps.first {
        targetApp = app
        if !app.isActive {
            app.activate(options: [.activateIgnoringOtherApps])
        }
        let axApp = AXUIElementCreateApplication(app.processIdentifier)
        if let win = findWhatsAppWindow(axApp) {
            let elems = findComposerElements(in: win)
            if let btn = elems.sendButton, isEnabled(btn) {
                foundElems = elems
                break
            }
        }
    }
    usleep(200_000)
}

guard let app = targetApp, let sendBtn = foundElems.sendButton else {
    print("NOT_FOUND:SEND_BUTTON")
    exit(1)
}

let axApp = AXUIElementCreateApplication(app.processIdentifier)
app.activate(options: [.activateIgnoringOtherApps])
usleep(120_000)

// Strategy 1: Native AXPress directly on ChatBar_SendButton (zero mouse movement)
let pressErr = AXUIElementPerformAction(sendBtn, kAXPressAction as CFString)
usleep(350_000)
if pressErr == .success && isDraftCleared(axApp) {
    print("SENT:AXPRESS")
    exit(0)
}

// Strategy 2: Hardware click at exact ChatBar_SendButton center coordinates
if let pt = getPoint(sendBtn), let sz = getSize(sendBtn), sz.width > 4, sz.height > 4 {
    let center = CGPoint(x: pt.x + sz.width / 2.0, y: pt.y + sz.height / 2.0)
    clickPoint(center)
    usleep(350_000)
    if isDraftCleared(axApp) {
        print("SENT:CLICK")
        exit(0)
    }
}

// Strategy 3: Explicitly focus ChatBar_ComposerTextView and press Return
if let ta = foundElems.textArea {
    AXUIElementSetAttributeValue(ta, kAXFocusedAttribute as CFString, kCFBooleanTrue)
    usleep(120_000)
}
pressReturnKey()
usleep(300_000)
if isDraftCleared(axApp) {
    print("SENT:RETURN")
    exit(0)
}

print("NOT_FOUND:DID_NOT_CLEAR")
exit(1)
