// ProPrint.app: a native window around the local ProPrint server (packaging/backend.py).
import Cocoa
import UniformTypeIdentifiers
import WebKit

// Fixed, because WebKit stores presets and settings per origin, port included.
// Not 8765, so ./proprint.sh can run next to the app.
let port = 18765
let base = "http://127.0.0.1:\(port)"

final class AppDelegate: NSObject, NSApplicationDelegate, NSWindowDelegate, WKUIDelegate, WKNavigationDelegate {
    var window: NSWindow!
    var web: WKWebView!
    let server = Process()
    let serverInput = Pipe()   // closing it (also by crashing) stops the server
    var pageLoaded = false
    var pendingFile: String?
    var quitting = false

    // MARK: start

    func applicationDidFinishLaunching(_ note: Notification) {
        buildMenu()
        web = WKWebView(frame: .zero, configuration: WKWebViewConfiguration())
        web.uiDelegate = self
        web.navigationDelegate = self
        window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 1360, height: 880),
                          styleMask: [.titled, .closable, .miniaturizable, .resizable], backing: .buffered, defer: false)
        window.title = "ProPrint"
        window.minSize = NSSize(width: 900, height: 600)
        window.isReleasedWhenClosed = false
        window.delegate = self
        window.contentView = web
        window.center()
        window.setFrameAutosaveName("main")
        window.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
        do { try startServer() } catch { fail("ProPrint could not start.", error.localizedDescription) }
    }

    var logURL: URL {
        FileManager.default.urls(for: .libraryDirectory, in: .userDomainMask)[0].appendingPathComponent("Logs/ProPrint.log")
    }

    func startServer() throws {
        let fm = FileManager.default
        let tmp = fm.temporaryDirectory.appendingPathComponent("ProPrintApp")
        try fm.createDirectory(at: tmp, withIntermediateDirectories: true)
        try? fm.createDirectory(at: logURL.deletingLastPathComponent(), withIntermediateDirectories: true)
        fm.createFile(atPath: logURL.path, contents: nil)

        server.executableURL = Bundle.main.resourceURL!.appendingPathComponent("backend/proprint-server")
        var env = ProcessInfo.processInfo.environment
        env["PROPRINT_PORT"] = String(port)
        env["TMPDIR"] = tmp.path
        env["PATH"] = "/usr/bin:/bin:/usr/sbin:/sbin"
        env["LANG"] = "en_US.UTF-8"   // the output of the CUPS tools is parsed
        server.environment = env
        server.standardInput = serverInput
        let out = Pipe()
        server.standardOutput = out
        server.standardError = try FileHandle(forWritingTo: logURL)
        var seen = Data()
        out.fileHandleForReading.readabilityHandler = { h in
            let d = h.availableData
            if d.isEmpty { h.readabilityHandler = nil; return }
            seen.append(d)
            if String(decoding: seen, as: UTF8.self).contains("PROPRINT_READY") {
                seen = Data()
                DispatchQueue.main.async { self.loadPage() }
            }
        }
        server.terminationHandler = { _ in
            DispatchQueue.main.async {
                if !self.quitting {
                    self.fail("The ProPrint server stopped.",
                              "Another program may be using port \(port). Details are in \(self.logURL.path).")
                }
            }
        }
        try server.run()
    }

    func loadPage() {
        var c = URLComponents(string: base + "/")!
        if let p = pendingFile {
            c.queryItems = [URLQueryItem(name: "path", value: p)]
            // URLSearchParams in the page reads a bare "+" as a space
            c.percentEncodedQuery = c.percentEncodedQuery?.replacingOccurrences(of: "+", with: "%2B")
            pendingFile = nil
        }
        web.load(URLRequest(url: c.url!))
    }

    func fail(_ title: String, _ text: String) {
        quitting = true
        let a = NSAlert()
        a.alertStyle = .critical
        a.messageText = title
        a.informativeText = text
        a.runModal()
        NSApp.terminate(nil)
    }

    func webView(_ w: WKWebView, didFinish nav: WKNavigation!) {
        pageLoaded = true
        if let p = pendingFile { pendingFile = nil; openInPage(p) }
    }

    func webViewWebContentProcessDidTerminate(_ w: WKWebView) { w.load(URLRequest(url: URL(string: base + "/")!)) }

    // MARK: opening files (Finder, Dock icon, menu)

    func application(_ app: NSApplication, open urls: [URL]) {
        guard let p = urls.first(where: { $0.isFileURL })?.path else { return }
        if pageLoaded { openInPage(p) } else { pendingFile = p }
    }

    func openInPage(_ path: String) {
        web.callAsyncJavaScript("openPath(path)", arguments: ["path": path], in: nil, in: .page)
    }

    @objc func openPhoto(_ sender: Any?) {
        let p = NSOpenPanel()
        p.allowedContentTypes = [.image]
        p.beginSheetModal(for: window) { r in
            if r == .OK, let u = p.url { self.openInPage(u.path) }
        }
    }

    // MARK: quitting

    func windowShouldClose(_ w: NSWindow) -> Bool { NSApp.terminate(nil); return false }

    func applicationShouldTerminate(_ app: NSApplication) -> NSApplication.TerminateReply {
        if quitting || !server.isRunning { quitting = true; return .terminateNow }
        // Once a job is in the macOS print queue it prints without us. Before that, quitting would lose it.
        var rq = URLRequest(url: URL(string: base + "/api/tasks/active")!)
        rq.timeoutInterval = 2
        URLSession.shared.dataTask(with: rq) { data, _, _ in
            let t = data.flatMap { try? JSONSerialization.jsonObject(with: $0) } as? [String: Any]
            let stage = t?["stage"] as? String
            // Not DispatchQueue.main: that stays blocked if terminate() was itself called from a main-queue block.
            RunLoop.main.perform(inModes: [.common, .modalPanel]) {
                var ok = true
                if let stage, stage != "cups" {
                    let a = NSAlert()
                    a.messageText = "A print is still being prepared."
                    a.informativeText = "If you quit now it will not be printed."
                    a.addButton(withTitle: "Keep Working")
                    a.addButton(withTitle: "Quit Anyway")
                    ok = a.runModal() == .alertSecondButtonReturn
                }
                self.quitting = ok
                NSApp.reply(toApplicationShouldTerminate: ok)
            }
            CFRunLoopWakeUp(CFRunLoopGetMain())
        }.resume()
        return .terminateLater
    }

    func applicationWillTerminate(_ n: Notification) {
        quitting = true
        try? serverInput.fileHandleForWriting.close()
    }

    // MARK: browser dialogs the page uses

    func webView(_ w: WKWebView, runJavaScriptAlertPanelWithMessage m: String, initiatedByFrame f: WKFrameInfo,
                 completionHandler done: @escaping () -> Void) {
        let a = NSAlert(); a.messageText = m
        a.beginSheetModal(for: window) { _ in done() }
    }

    func webView(_ w: WKWebView, runJavaScriptConfirmPanelWithMessage m: String, initiatedByFrame f: WKFrameInfo,
                 completionHandler done: @escaping (Bool) -> Void) {
        let a = NSAlert(); a.messageText = m
        a.addButton(withTitle: "OK"); a.addButton(withTitle: "Cancel")
        a.beginSheetModal(for: window) { done($0 == .alertFirstButtonReturn) }
    }

    func webView(_ w: WKWebView, runJavaScriptTextInputPanelWithPrompt m: String, defaultText d: String?,
                 initiatedByFrame f: WKFrameInfo, completionHandler done: @escaping (String?) -> Void) {
        let a = NSAlert(); a.messageText = m
        a.addButton(withTitle: "OK"); a.addButton(withTitle: "Cancel")
        let field = NSTextField(frame: NSRect(x: 0, y: 0, width: 280, height: 24))
        field.stringValue = d ?? ""
        a.accessoryView = field
        a.window.initialFirstResponder = field
        a.beginSheetModal(for: window) { done($0 == .alertFirstButtonReturn ? field.stringValue : nil) }
    }

    func webView(_ w: WKWebView, runOpenPanelWith q: WKOpenPanelParameters, initiatedByFrame f: WKFrameInfo,
                 completionHandler done: @escaping ([URL]?) -> Void) {
        let p = NSOpenPanel()
        p.allowedContentTypes = [.image]
        p.beginSheetModal(for: window) { done($0 == .OK ? p.urls : nil) }
    }

    // MARK: menu

    @objc func runJS(_ item: NSMenuItem) {
        if let js = item.representedObject as? String { web.evaluateJavaScript(js) }
    }

    func buildMenu() {
        let bar = NSMenu()
        func menu(_ title: String) -> NSMenu {
            let top = NSMenuItem(), m = NSMenu(title: title)
            top.submenu = m; bar.addItem(top); return m
        }
        func js(_ m: NSMenu, _ title: String, _ code: String, _ key: String = "") {
            let i = m.addItem(withTitle: title, action: #selector(runJS(_:)), keyEquivalent: key)
            i.target = self; i.representedObject = code
        }
        let app = menu("ProPrint")
        app.addItem(withTitle: "About ProPrint", action: #selector(NSApplication.orderFrontStandardAboutPanel(_:)), keyEquivalent: "")
        app.addItem(.separator())
        app.addItem(withTitle: "Hide ProPrint", action: #selector(NSApplication.hide(_:)), keyEquivalent: "h")
        app.addItem(withTitle: "Hide Others", action: #selector(NSApplication.hideOtherApplications(_:)), keyEquivalent: "h")
            .keyEquivalentModifierMask = [.command, .option]
        app.addItem(withTitle: "Show All", action: #selector(NSApplication.unhideAllApplications(_:)), keyEquivalent: "")
        app.addItem(.separator())
        app.addItem(withTitle: "Quit ProPrint", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")

        let file = menu("File")
        file.addItem(withTitle: "Open Photo…", action: #selector(openPhoto(_:)), keyEquivalent: "o").target = self
        file.addItem(.separator())
        file.addItem(withTitle: "Close", action: #selector(NSWindow.performClose(_:)), keyEquivalent: "w")
        js(file, "Print", "$('printBtn').disabled || run(false)", "p")

        // In a text field undo belongs to the field, anywhere else to the layout.
        let typing = "/^(INPUT|SELECT|TEXTAREA)$/.test(document.activeElement.tagName)"
        let edit = menu("Edit")
        js(edit, "Undo", "\(typing) ? document.execCommand('undo') : undo(false)", "z")
        js(edit, "Redo", "\(typing) ? document.execCommand('redo') : undo(true)", "Z")
        edit.addItem(.separator())
        edit.addItem(withTitle: "Cut", action: #selector(NSText.cut(_:)), keyEquivalent: "x")
        edit.addItem(withTitle: "Copy", action: #selector(NSText.copy(_:)), keyEquivalent: "c")
        edit.addItem(withTitle: "Paste", action: #selector(NSText.paste(_:)), keyEquivalent: "v")
        edit.addItem(withTitle: "Select All", action: #selector(NSText.selectAll(_:)), keyEquivalent: "a")

        let win = menu("Window")
        win.addItem(withTitle: "Minimize", action: #selector(NSWindow.performMiniaturize(_:)), keyEquivalent: "m")
        win.addItem(withTitle: "Zoom", action: #selector(NSWindow.performZoom(_:)), keyEquivalent: "")
        win.addItem(withTitle: "Enter Full Screen", action: #selector(NSWindow.toggleFullScreen(_:)), keyEquivalent: "f")
            .keyEquivalentModifierMask = [.command, .control]
        NSApp.windowsMenu = win

        js(menu("Help"), "Keyboard Shortcuts", "$('helpBtn').click()")
        NSApp.mainMenu = bar
    }
}

let app = NSApplication.shared
let delegate = AppDelegate()
app.delegate = delegate
app.setActivationPolicy(.regular)
app.run()
