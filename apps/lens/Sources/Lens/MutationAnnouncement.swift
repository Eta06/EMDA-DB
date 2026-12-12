import Accessibility
import Foundation

/// Announce a confirmed outcome even when a sheet is dismissing. Never
/// include credentials, user data or statement text in the announcement.
@MainActor
func announceMutation(_ message: String) {
    var text = AttributedString(message)
    text.accessibilitySpeechAnnouncementPriority = .high
    AccessibilityNotification.Announcement(text).post()
}
