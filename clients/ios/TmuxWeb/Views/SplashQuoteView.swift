import SwiftUI

/// Launch splash （启动页名人格言）: the daily quote over the
/// already-loading root, for a user-set duration (default
/// 3s, 0 = off). Countdown reaching zero dismisses it;
/// tapping anywhere force-skips immediately. Cold launch
/// only — the state lives in the App scene, so foreground
/// resumes never replay it, and the content underneath
/// keeps loading while the quote shows.
struct SplashQuoteView: View {
    @AppStorage(SplashQuoteLogic.defaultsKey)
    private var seconds = SplashQuoteLogic.defaultSeconds
    @State private var shown = true
    @State private var remaining: Double = 0

    var body: some View {
        if shown, SplashQuoteLogic.shouldShow(seconds) {
            ZStack {
                Color.twGroupedBackground
                    .ignoresSafeArea()
                QuoteView(showSpinner: false)
                VStack {
                    HStack {
                        Spacer()
                        Button {
                            skip()
                        } label: {
                            Text("跳过 \(SplashQuoteLogic.badgeSeconds(remaining: remaining))")
                                .font(.caption.monospacedDigit())
                                .foregroundStyle(.secondary)
                                .padding(.horizontal, 12)
                                .padding(.vertical, 6)
                                .background(
                                    Color.twSecondaryGroupedBackground,
                                    in: Capsule())
                        }
                        .buttonStyle(.plain)
                        .accessibilityLabel("跳过启动页")
                    }
                    Spacer()
                }
                .padding(.horizontal, 20)
                .padding(.top, 12)
            }
            .contentShape(Rectangle())
            .onTapGesture { skip() }
            .transition(.opacity)
            .task { await countdown() }
            .onAppear {
                remaining = Double(
                    SplashQuoteLogic.clamped(seconds))
            }
        }
    }

    private func skip() {
        guard shown else { return }
        AppLog.log("splash", "skipped by tap")
        withAnimation(.easeOut(duration: 0.25)) {
            shown = false
        }
    }

    /// 10Hz tick on this leaf view only; the root underneath
    /// is a sibling, not a child, so its body never reruns
    /// for the countdown.
    private func countdown() async {
        let total = Double(SplashQuoteLogic.clamped(seconds))
        remaining = total
        let deadline = Date().addingTimeInterval(total)
        while shown {
            let left = deadline.timeIntervalSinceNow
            if left <= 0 { break }
            remaining = left
            try? await Task.sleep(
                nanoseconds: 100_000_000)
            if Task.isCancelled { return }
        }
        guard shown else { return }
        AppLog.log("splash", "countdown finished")
        withAnimation(.easeOut(duration: 0.25)) {
            shown = false
        }
    }
}
