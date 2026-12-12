// swift-tools-version: 6.0
import PackageDescription

let package = Package(
    name: "Lens",
    platforms: [.macOS(.v14)],
    targets: [
        .target(name: "LensCore"),
        .executableTarget(name: "Lens", dependencies: ["LensCore"]),
        .testTarget(name: "LensCoreTests", dependencies: ["LensCore"]),
    ]
)
