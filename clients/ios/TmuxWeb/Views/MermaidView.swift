import SwiftUI
import WebKit

/// Mermaid diagram rendering for ```mermaid code blocks.
///
/// Loads mermaid.js from CDN inside a WKWebView, renders the diagram,
/// and reports the content height back over a script message handler
/// so the SwiftUI frame can size itself. Any failure — CDN
/// unreachable (offline), JS error, invalid diagram syntax, or an
/// 8s timeout with no height report — flips `failed` and the caller
/// falls back to plain source display.
struct MermaidView: View {
    let code: String
    @Binding var failed: Bool
    @Environment(\.colorScheme) private var colorScheme
    @State private var height: CGFloat = 120
    @State private var loaded = false

    var body: some View {
        MermaidWebView(code: code, dark: colorScheme == .dark) { event in
            switch event {
            case .height(let h):
                loaded = true
                height = max(60, min(h, 1200))
            case .failed:
                failed = true
            }
        }
        .frame(height: height)
        .task {
            // CDN fetch + render should land well inside 8s; if the
            // height never arrives the network is likely down.
            try? await Task.sleep(for: .seconds(8))
            if !loaded { failed = true }
        }
    }
}

private enum MermaidEvent {
    case height(CGFloat)
    case failed
}

private struct MermaidWebView: UIViewRepresentable {
    let code: String
    let dark: Bool
    let onEvent: (MermaidEvent) -> Void

    func makeCoordinator() -> Coordinator { Coordinator(onEvent: onEvent) }

    func makeUIView(context: Context) -> WKWebView {
        let config = WKWebViewConfiguration()
        config.userContentController.add(context.coordinator, name: "mermaid")
        let webView = WKWebView(frame: .zero, configuration: config)
        webView.navigationDelegate = context.coordinator
        webView.isOpaque = false
        webView.backgroundColor = .clear
        webView.scrollView.isScrollEnabled = false
        webView.scrollView.backgroundColor = .clear
        context.coordinator.load(into: webView, code: code, dark: dark)
        return webView
    }

    func updateUIView(_ webView: WKWebView, context: Context) {
        // Re-render only when the diagram or theme actually changes;
        // height updates flow back through the coordinator.
        if context.coordinator.renderedCode != code
            || context.coordinator.renderedDark != dark {
            context.coordinator.load(into: webView, code: code, dark: dark)
        }
    }

    static func dismantleUIView(_ webView: WKWebView, coordinator: Coordinator) {
        webView.configuration.userContentController
            .removeScriptMessageHandler(forName: "mermaid")
        webView.stopLoading()
    }

    final class Coordinator: NSObject, WKScriptMessageHandler, WKNavigationDelegate {
        let onEvent: (MermaidEvent) -> Void
        var renderedCode: String?
        var renderedDark: Bool?

        init(onEvent: @escaping (MermaidEvent) -> Void) {
            self.onEvent = onEvent
        }

        func load(into webView: WKWebView, code: String, dark: Bool) {
            renderedCode = code
            renderedDark = dark
            webView.loadHTMLString(Self.html(code: code, dark: dark),
                                   baseURL: URL(string: "https://cdn.jsdelivr.net"))
        }

        func userContentController(_ controller: WKUserContentController,
                                   didReceive message: WKScriptMessage) {
            guard let body = message.body as? [String: Any] else { return }
            if let h = body["height"] as? NSNumber {
                onEvent(.height(CGFloat(h.doubleValue)))
            } else if body["error"] != nil {
                onEvent(.failed)
            }
        }

        func webView(_ webView: WKWebView,
                     didFail navigation: WKNavigation!, withError error: Error) {
            onEvent(.failed)
        }

        func webView(_ webView: WKWebView,
                     didFailProvisionalNavigation navigation: WKNavigation!,
                     withError error: Error) {
            onEvent(.failed)
        }

        private static func html(code: String, dark: Bool) -> String {
            let theme = dark ? "dark" : "default"
            let escaped = code
                .replacingOccurrences(of: "&", with: "&amp;")
                .replacingOccurrences(of: "<", with: "&lt;")
                .replacingOccurrences(of: ">", with: "&gt;")
            return """
            <!DOCTYPE html>
            <html><head>
            <meta charset="utf-8">
            <meta name="viewport" content="width=device-width, initial-scale=1">
            <style>
              html, body { margin: 0; padding: 4px; background: transparent; }
              .mermaid { text-align: center; }
              .mermaid svg { max-width: 100%; height: auto; }
            </style>
            <script src="https://cdn.jsdelivr.net/npm/mermaid@10/dist/mermaid.min.js"></script>
            </head><body>
            <div class="mermaid">\(escaped)</div>
            <script>
              function report() {
                window.webkit.messageHandlers.mermaid.postMessage(
                  {height: document.body.scrollHeight});
              }
              function fail(msg) {
                window.webkit.messageHandlers.mermaid.postMessage(
                  {error: String(msg)});
              }
              if (typeof mermaid === 'undefined') {
                fail('mermaid.js failed to load');
              } else {
                mermaid.initialize({startOnLoad: false, theme: '\(theme)',
                                    securityLevel: 'strict'});
                mermaid.run().then(report).catch(fail);
              }
            </script>
            </body></html>
            """
        }
    }
}
