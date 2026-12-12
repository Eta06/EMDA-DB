import AppKit
import SwiftUI

/// A read-only AppKit text view, so large values and results stay responsive and selectable.
struct CodeTextView: NSViewRepresentable {
    let text: String
    var accessibilityLabel = "Value"

    func makeNSView(context: Context) -> NSScrollView {
        let scroll = NSTextView.scrollableTextView()
        scroll.drawsBackground = false
        scroll.autohidesScrollers = true
        scroll.scrollerStyle = .overlay
        scroll.hasHorizontalScroller = true
        if let view = scroll.documentView as? NSTextView {
            view.isEditable = false
            view.isRichText = false
            view.drawsBackground = false
            view.isHorizontallyResizable = true
            view.textContainer?.widthTracksTextView = false
            view.textContainer?.containerSize = NSSize(
                width: CGFloat.greatestFiniteMagnitude, height: CGFloat.greatestFiniteMagnitude)
            view.font = .monospacedSystemFont(ofSize: 12.5, weight: .regular)
            view.textColor = Theme.nsText
            view.textContainerInset = NSSize(width: 8, height: 10)
            view.setAccessibilityLabel(accessibilityLabel)
        }
        return scroll
    }

    func updateNSView(_ scroll: NSScrollView, context: Context) {
        guard let view = scroll.documentView as? NSTextView, !view.string.utf8.elementsEqual(text.utf8) else { return }
        view.string = text
        view.setAccessibilityLabel(accessibilityLabel)
        view.scrollToBeginningOfDocument(nil)
    }
}

/// An editable AppKit text view that keeps a SwiftUI string binding in step.
struct EditableCodeTextView: NSViewRepresentable {
    @Binding var text: String
    var focused: FocusState<Bool>.Binding
    var accessibilityLabel = "Value"

    func makeCoordinator() -> Coordinator { Coordinator(text: $text) }

    func makeNSView(context: Context) -> NSScrollView {
        let scroll = NSTextView.scrollableTextView()
        scroll.drawsBackground = false
        scroll.autohidesScrollers = true
        scroll.scrollerStyle = .overlay
        if let view = scroll.documentView as? NSTextView {
            view.delegate = context.coordinator
            view.isEditable = true
            view.isRichText = false
            view.isAutomaticQuoteSubstitutionEnabled = false
            view.isAutomaticDashSubstitutionEnabled = false
            view.isAutomaticTextReplacementEnabled = false
            view.isAutomaticSpellingCorrectionEnabled = false
            view.allowsUndo = true
            view.drawsBackground = false
            view.font = .monospacedSystemFont(ofSize: 12.5, weight: .regular)
            view.textColor = Theme.nsText
            view.insertionPointColor = NSColor(Theme.accent)
            view.textContainerInset = NSSize(width: 8, height: 10)
            view.string = text
            view.setAccessibilityLabel(accessibilityLabel)
        }
        return scroll
    }

    func updateNSView(_ scroll: NSScrollView, context: Context) {
        guard let view = scroll.documentView as? NSTextView else { return }
        if !view.string.utf8.elementsEqual(text.utf8) { view.string = text }
    }

    final class Coordinator: NSObject, NSTextViewDelegate {
        private let text: Binding<String>
        init(text: Binding<String>) { self.text = text }

        func textDidChange(_ notification: Notification) {
            guard let view = notification.object as? NSTextView else { return }
            text.wrappedValue = view.string
        }
    }
}
