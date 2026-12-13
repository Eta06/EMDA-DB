import AppKit
import SwiftUI

// MARK: - Appearance

enum AppearanceChoice: String, CaseIterable, Identifiable {
    case system, light, dark

    var id: Self { self }
    var title: String { rawValue.capitalized }

    var symbol: String {
        switch self {
        case .system: "circle.lefthalf.filled"
        case .light: "sun.max"
        case .dark: "moon"
        }
    }

    var appearance: NSAppearance? {
        switch self {
        case .system: nil
        case .light: NSAppearance(named: .aqua)
        case .dark: NSAppearance(named: .darkAqua)
        }
    }
}

/// Owns the theme choice. It is applied to the whole app, so window controls, menus,
/// open panels and dialogs always match the content.
@MainActor
final class ThemeController: ObservableObject {
    private static let key = "appearance"
    private let defaults: UserDefaults?

    @Published var choice: AppearanceChoice {
        didSet {
            guard choice != oldValue else { return }
            defaults?.set(choice.rawValue, forKey: Self.key)
            fadeWindows()
            apply()
        }
    }

    init(defaults: UserDefaults = .standard) {
        self.defaults = defaults
        choice = defaults.string(forKey: Self.key).flatMap(AppearanceChoice.init) ?? .system
    }

    /// A fixed choice that is never saved.
    init(fixed choice: AppearanceChoice) {
        defaults = nil
        self.choice = choice
    }

    func apply() {
        NSApplication.shared.appearance = choice.appearance
    }

    private func fadeWindows() {
        guard !NSWorkspace.shared.accessibilityDisplayShouldReduceMotion else { return }
        for window in NSApplication.shared.windows where window.isVisible {
            let fade = CATransition()
            fade.type = .fade
            fade.duration = 0.28
            window.contentView?.layer?.add(fade, forKey: "appearance")
        }
    }
}

// MARK: - Color

/// Every color adapts to light, dark and Increase Contrast.
enum Theme {
    static let window = adaptive(light: 0xF5F8F7, dark: 0x101514)
    static let sidebar = adaptive(light: 0xE9EFED, dark: 0x0B0F0E)
    static let surface = adaptive(light: 0xFFFFFF, dark: 0x181F1D)
    static let field = adaptive(light: 0xF1F5F4, dark: 0x0F1413)
    static let text = adaptive(light: 0x12201C, dark: 0xE9F0EE)
    static let secondary = adaptive(light: 0x4C5C57, dark: 0xA6B4B0)
    static let tertiarySwatch = Swatch(light: 0x5F6E69, dark: 0x8A9995, lightContrast: 0x44524E, darkContrast: 0xB4C1BD)
    static let lineSwatch = Swatch(light: 0xDCE4E1, dark: 0x27302D, lightContrast: 0x8B9994, darkContrast: 0x66746F)
    static let tertiary = adaptive(tertiarySwatch)
    static let line = adaptive(lineSwatch)
    /// Teal for text, icons and rings.
    static let accent = adaptive(light: 0x0A7A62, dark: 0x5EEAB5)
    /// Fill behind `onAccent` text.
    static let accentFill = adaptive(light: 0x0B7D64, dark: 0x5EEAB5)
    static let accentHover = adaptive(light: 0x096B56, dark: 0x83F2C9)
    static let onAccent = adaptive(light: 0xFFFFFF, dark: 0x05231A)
    static let accentSoft = adaptive(light: 0xDDF1EB, dark: 0x17312A)
    static let danger = adaptive(light: 0xB3261E, dark: 0xFF9A91)
    static let dangerSoft = adaptive(light: 0xFCEBE9, dark: 0x2E1B1A)

    static let nsText = NSColor(text)

    /// Placeholder text, readable in both themes yet lighter than a value.
    static func prompt(_ text: String) -> Text {
        Text(text).foregroundStyle(tertiary.opacity(0.85))
    }

    // The brand tile looks the same in both themes.
    static let brandTop = Color(hex: 0x7CF3C8)
    static let brandBottom = Color(hex: 0x1FA98A)
    static let brandInk = Color(hex: 0x04231B)

    struct Swatch {
        let light: UInt32
        let dark: UInt32
        let lightContrast: UInt32?
        let darkContrast: UInt32?

        func hex(for appearance: NSAppearance.Name) -> UInt32 {
            switch appearance {
            case .darkAqua: dark
            case .accessibilityHighContrastAqua: lightContrast ?? light
            case .accessibilityHighContrastDarkAqua: darkContrast ?? dark
            default: light
            }
        }
    }

    private static func adaptive(
        light: UInt32, dark: UInt32, lightContrast: UInt32? = nil, darkContrast: UInt32? = nil
    ) -> Color {
        adaptive(Swatch(light: light, dark: dark, lightContrast: lightContrast, darkContrast: darkContrast))
    }

    private static func adaptive(_ swatch: Swatch) -> Color {
        Color(nsColor: NSColor(name: nil) { appearance in
            let names: [NSAppearance.Name] = [
                .aqua, .darkAqua, .accessibilityHighContrastAqua, .accessibilityHighContrastDarkAqua,
            ]
            let hex = swatch.hex(for: appearance.bestMatch(from: names) ?? .aqua)
            return NSColor(
                srgbRed: CGFloat((hex >> 16) & 0xFF) / 255, green: CGFloat((hex >> 8) & 0xFF) / 255,
                blue: CGFloat(hex & 0xFF) / 255, alpha: 1)
        })
    }
}

extension Color {
    init(hex: UInt32) {
        self.init(
            .sRGB, red: Double((hex >> 16) & 0xFF) / 255, green: Double((hex >> 8) & 0xFF) / 255,
            blue: Double(hex & 0xFF) / 255)
    }
}

// MARK: - Motion

enum Motion {
    static let quick = Animation.easeOut(duration: 0.16)
    static let smooth = Animation.spring(response: 0.36, dampingFraction: 0.84)
    static let phase = Animation.spring(response: 0.5, dampingFraction: 0.9)
}

private struct MotionModifier<Value: Equatable>: ViewModifier {
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    let animation: Animation
    let value: Value

    func body(content: Content) -> some View {
        content.animation(reduceMotion ? nil : animation, value: value)
    }
}

extension View {
    /// `animation(_:value:)` that does nothing when Reduce Motion is on.
    func motion<Value: Equatable>(_ animation: Animation, value: Value) -> some View {
        modifier(MotionModifier(animation: animation, value: value))
    }
}

extension AnyTransition {
    /// New content settles upward. Old content only fades, so the two never compete.
    static var rise: AnyTransition {
        .asymmetric(insertion: .opacity.combined(with: .offset(y: 10)), removal: .opacity)
    }
}

/// A short horizontal shake each time `count` increases.
struct Shake: GeometryEffect {
    var count: CGFloat
    var amplitude: CGFloat

    var animatableData: CGFloat {
        get { count }
        set { count = newValue }
    }

    func effectValue(size: CGSize) -> ProjectionTransform {
        ProjectionTransform(CGAffineTransform(translationX: amplitude * sin(count * .pi * 6), y: 0))
    }
}

/// View-local state. Used instead of `@State`, a macro the Command Line Tools cannot expand.
@MainActor
final class Local<Value>: ObservableObject {
    @Published var value: Value
    init(_ value: Value) { self.value = value }
}

// MARK: - Surfaces

extension View {
    func card() -> some View {
        background(Theme.surface, in: RoundedRectangle(cornerRadius: 14, style: .continuous))
            .overlay(RoundedRectangle(cornerRadius: 14, style: .continuous).strokeBorder(Theme.line))
    }

    /// Input well. Focus draws a ring and a soft halo; a problem turns both red.
    func inputChrome(
        focused: Bool, invalid: Bool = false, height: CGFloat = 34, radius: CGFloat = 8, fill: Color = Theme.field
    ) -> some View {
        let color = invalid ? Theme.danger : Theme.accent
        let shape = RoundedRectangle(cornerRadius: radius, style: .continuous)
        return padding(.horizontal, 10)
            .frame(height: height)
            .background(fill, in: shape)
            .overlay(shape.strokeBorder(focused || invalid ? color : Theme.line, lineWidth: focused ? 1.5 : 1))
            .background(
                RoundedRectangle(cornerRadius: radius + 3, style: .continuous)
                    .fill(color.opacity(focused ? 0.2 : 0))
                    .padding(focused ? -3 : 2))
            .motion(Motion.quick, value: focused)
            .motion(Motion.quick, value: invalid)
    }
}

// MARK: - Buttons

struct PrimaryButtonStyle: ButtonStyle {
    /// Keeps the filled look while work is in progress.
    var busy = false
    var height: CGFloat = 34

    func makeBody(configuration: Configuration) -> some View {
        Face(configuration: configuration, busy: busy, height: height)
    }

    private struct Face: View {
        let configuration: Configuration
        let busy: Bool
        let height: CGFloat
        @Environment(\.isEnabled) private var isEnabled
        @Environment(\.accessibilityReduceMotion) private var reduceMotion
        @StateObject private var hover = Local(false)

        var body: some View {
            let filled = isEnabled || busy
            configuration.label
                .font(.system(size: 13, weight: .semibold))
                .foregroundStyle(filled ? Theme.onAccent : Theme.tertiary)
                .padding(.horizontal, 16)
                .frame(height: height)
                .background(
                    filled ? (hover.value && isEnabled ? Theme.accentHover : Theme.accentFill) : Theme.line.opacity(0.6),
                    in: RoundedRectangle(cornerRadius: 9, style: .continuous))
                .opacity(configuration.isPressed ? 0.85 : 1)
                .scaleEffect(configuration.isPressed && !reduceMotion ? 0.98 : 1)
                .contentShape(Rectangle())
                .onHover { hover.value = $0 }
                .motion(Motion.quick, value: hover.value)
                .motion(Motion.quick, value: filled)
                .motion(Motion.smooth, value: configuration.isPressed)
        }
    }
}

struct SecondaryButtonStyle: ButtonStyle {
    var height: CGFloat = 34

    func makeBody(configuration: Configuration) -> some View {
        Face(configuration: configuration, height: height)
    }

    private struct Face: View {
        let configuration: Configuration
        let height: CGFloat
        @Environment(\.isEnabled) private var isEnabled
        @Environment(\.accessibilityReduceMotion) private var reduceMotion
        @StateObject private var hover = Local(false)

        var body: some View {
            let shape = RoundedRectangle(cornerRadius: 8, style: .continuous)
            let active = isEnabled && (hover.value || configuration.isPressed)
            configuration.label
                .font(.system(size: 12.5, weight: .medium))
                .foregroundStyle(active ? Theme.accent : Theme.text)
                .padding(.horizontal, 12)
                .frame(height: height)
                .background(active ? Theme.accentSoft : Theme.surface, in: shape)
                .overlay(shape.strokeBorder(active ? Theme.accent.opacity(0.45) : Theme.line))
                .scaleEffect(configuration.isPressed && !reduceMotion ? 0.97 : 1)
                .contentShape(Rectangle())
                .onHover { hover.value = $0 }
                .motion(Motion.quick, value: active)
                .motion(Motion.smooth, value: configuration.isPressed)
        }
    }
}

/// A borderless square button for a single symbol.
struct IconButtonStyle: ButtonStyle {
    func makeBody(configuration: Configuration) -> some View { Face(configuration: configuration) }

    private struct Face: View {
        let configuration: Configuration
        @StateObject private var hover = Local(false)

        var body: some View {
            configuration.label
                .font(.system(size: 12, weight: .semibold))
                .foregroundStyle(hover.value ? Theme.accent : Theme.secondary)
                .frame(width: 24, height: 24)
                .background(
                    Theme.accent.opacity(configuration.isPressed ? 0.22 : hover.value ? 0.12 : 0),
                    in: RoundedRectangle(cornerRadius: 6, style: .continuous))
                .contentShape(Rectangle())
                .onHover { hover.value = $0 }
                .motion(Motion.quick, value: hover.value)
        }
    }
}

// MARK: - Feedback

struct ErrorBanner: View {
    let message: String
    @AccessibilityFocusState(for: .voiceOver) private var focused: Bool

    var body: some View {
        HStack(alignment: .firstTextBaseline, spacing: 8) {
            Image(systemName: "exclamationmark.triangle.fill").foregroundStyle(Theme.danger)
            Text(message).textSelection(.enabled).fixedSize(horizontal: false, vertical: true)
            Spacer(minLength: 0)
        }
        .font(.system(size: 12))
        .foregroundStyle(Theme.text)
        .padding(12)
        .background(Theme.dangerSoft, in: RoundedRectangle(cornerRadius: 10, style: .continuous))
        .overlay(RoundedRectangle(cornerRadius: 10, style: .continuous).strokeBorder(Theme.danger.opacity(0.35)))
        .accessibilityElement(children: .ignore)
        .accessibilityLabel("Error")
        .accessibilityValue(message)
        .accessibilityFocused($focused)
        .onChange(of: message, initial: true) { focused = true }
    }
}

/// An arc spinner that takes the surrounding foreground color.
struct Spinner: View {
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    var body: some View {
        TimelineView(.animation(minimumInterval: nil, paused: reduceMotion)) { timeline in
            let turn = reduceMotion ? 0 : timeline.date.timeIntervalSinceReferenceDate.truncatingRemainder(dividingBy: 0.9) / 0.9
            Circle()
                .trim(from: 0, to: 0.7)
                .stroke(style: StrokeStyle(lineWidth: 2, lineCap: .round))
                .rotationEffect(.degrees(turn * 360))
        }
        .frame(width: 13, height: 13)
        .accessibilityHidden(true)
    }
}
