import CryptoKit
import Flutter
import Security
import UIKit

@main
@objc class AppDelegate: FlutterAppDelegate, FlutterImplicitEngineDelegate {
  override func application(
    _ application: UIApplication,
    didFinishLaunchingWithOptions launchOptions: [UIApplication.LaunchOptionsKey: Any]?
  ) -> Bool {
    return super.application(application, didFinishLaunchingWithOptions: launchOptions)
  }

  func didInitializeImplicitFlutterEngine(_ engineBridge: FlutterImplicitEngineBridge) {
    GeneratedPluginRegistrant.register(with: engineBridge.pluginRegistry)
    if let registrar = engineBridge.pluginRegistry.registrar(forPlugin: "NativeAudioBridge") {
      NativeAudioBridge.register(with: registrar)
    }
    if let registrar = engineBridge.pluginRegistry.registrar(forPlugin: "DeviceKeyBridge") {
      DeviceKeyBridge.register(with: registrar)
    }
  }
}

/// iOS side of the native audio bridge (stub).
///
/// Native code owns WebRTC, PCM, and rendering (D-012, D-013). The bridge only
/// reports status and, later, the approved one-second diagnostics summary.
/// No audio crosses it. The diagnostics stream emits nothing until a native
/// renderer exists. The class lives in this file to avoid hand-editing the
/// Xcode project.
final class NativeAudioBridge: NSObject, FlutterPlugin, FlutterStreamHandler {
  static let methodChannelName = "com.abuzucom.listener/native_audio"
  static let diagnosticsChannelName = "com.abuzucom.listener/diagnostics"

  // PCM block and provenance contract version (docs/contracts).
  private static let contractMajor = 0
  private static let contractMinor = 1

  static func register(with registrar: FlutterPluginRegistrar) {
    let bridge = NativeAudioBridge()
    let methods = FlutterMethodChannel(name: methodChannelName, binaryMessenger: registrar.messenger())
    registrar.addMethodCallDelegate(bridge, channel: methods)
    let diagnostics = FlutterEventChannel(name: diagnosticsChannelName, binaryMessenger: registrar.messenger())
    diagnostics.setStreamHandler(bridge)
  }

  func handle(_ call: FlutterMethodCall, result: @escaping FlutterResult) {
    switch call.method {
    case "getStatus":
      result([
        "platform": "ios",
        "renderer": "stub",
        "contractMajor": NativeAudioBridge.contractMajor,
        "contractMinor": NativeAudioBridge.contractMinor,
      ])
    default:
      result(FlutterMethodNotImplemented)
    }
  }

  func onListen(withArguments arguments: Any?, eventSink events: @escaping FlutterEventSink) -> FlutterError? {
    // The stub renderer produces no diagnostics yet.
    return nil
  }

  func onCancel(withArguments arguments: Any?) -> FlutterError? {
    // Nothing to release while the renderer is a stub.
    return nil
  }
}

/// Failure of the device key with an error code of
/// docs/contracts/device-key-v0.md. No case holds key or message bytes.
enum DeviceKeyError: Error, Equatable {
  case unsupported
  case locked
  case noKey
  case badArguments
  case failed(status: Int?)

  var code: String {
    switch self {
    case .unsupported: return "unsupported"
    case .locked: return "locked"
    case .noKey: return "no_key"
    case .badArguments: return "bad_arguments"
    case .failed: return "failed"
    }
  }

  var status: Int? {
    if case .failed(let status) = self { return status }
    return nil
  }

  /// Maps a status of the Security framework.
  init(status: Int) {
    self = status == Int(errSecInteractionNotAllowed) ? .locked : .failed(status: status)
  }
}

/// The one ECDSA P-256 key of this phone in the Secure Enclave.
///
/// The private key never leaves the Secure Enclave. The store is not safe
/// for concurrent use, so the bridge runs one call at a time.
struct DeviceKeyStore {
  static let defaultTag = "com.abuzucom.listener.device-key.v0"

  // DER header of a PKIX P-256 public key. The 65 bytes of the
  // uncompressed point follow it.
  private static let pkixHeader = Data([
    0x30, 0x59, 0x30, 0x13, 0x06, 0x07, 0x2A, 0x86, 0x48, 0xCE, 0x3D, 0x02, 0x01,
    0x06, 0x08, 0x2A, 0x86, 0x48, 0xCE, 0x3D, 0x03, 0x01, 0x07, 0x03, 0x42, 0x00,
  ])
  private static let keySizeInBits = 256
  private static let pointBytes = 65

  let tag: Data

  init(tag: String = DeviceKeyStore.defaultTag) {
    self.tag = Data(tag.utf8)
  }

  /// Returns the PKIX DER public key and creates the key when none exists.
  func publicKey() throws -> Data {
    let key = try findKey() ?? createKey()
    var error: Unmanaged<CFError>?
    guard let publicKey = SecKeyCopyPublicKey(key),
      let point = SecKeyCopyExternalRepresentation(publicKey, &error) as Data?
    else {
      throw DeviceKeyStore.failure(error)
    }
    guard point.count == DeviceKeyStore.pointBytes else {
      throw DeviceKeyError.failed(status: nil)
    }
    return DeviceKeyStore.pkixHeader + point
  }

  /// Signs the SHA-256 digest of the message. Never creates a key.
  func sign(_ message: Data) throws -> Data {
    guard let key = try findKey() else {
      throw DeviceKeyError.noKey
    }
    var error: Unmanaged<CFError>?
    guard
      let signature = SecKeyCreateSignature(
        key, .ecdsaSignatureMessageX962SHA256, message as CFData, &error) as Data?
    else {
      throw DeviceKeyStore.failure(error)
    }
    return signature
  }

  private func findKey() throws -> SecKey? {
    let query: [CFString: Any] = [
      kSecClass: kSecClassKey,
      kSecAttrApplicationTag: tag,
      kSecAttrKeyType: kSecAttrKeyTypeECSECPrimeRandom,
      kSecAttrTokenID: kSecAttrTokenIDSecureEnclave,
      kSecReturnRef: true,
    ]
    var item: CFTypeRef?
    let status = SecItemCopyMatching(query as CFDictionary, &item)
    if status == errSecItemNotFound {
      return nil
    }
    guard status == errSecSuccess, let item, CFGetTypeID(item) == SecKeyGetTypeID() else {
      throw DeviceKeyError(status: Int(status))
    }
    // The type check above makes this cast safe.
    return (item as! SecKey)
  }

  private func createKey() throws -> SecKey {
    guard SecureEnclave.isAvailable else {
      throw DeviceKeyError.unsupported
    }
    var error: Unmanaged<CFError>?
    // The app renews its token with a locked screen, so the key works
    // after the first unlock and asks for no user presence.
    guard
      let access = SecAccessControlCreateWithFlags(
        nil, kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly, .privateKeyUsage, &error)
    else {
      throw DeviceKeyStore.failure(error)
    }
    let attributes: [CFString: Any] = [
      kSecAttrKeyType: kSecAttrKeyTypeECSECPrimeRandom,
      kSecAttrKeySizeInBits: DeviceKeyStore.keySizeInBits,
      kSecAttrTokenID: kSecAttrTokenIDSecureEnclave,
      kSecPrivateKeyAttrs: [
        kSecAttrIsPermanent: true,
        kSecAttrApplicationTag: tag,
        kSecAttrAccessControl: access,
      ] as [CFString: Any],
    ]
    guard let key = SecKeyCreateRandomKey(attributes as CFDictionary, &error) else {
      throw DeviceKeyStore.failure(error)
    }
    return key
  }

  private static func failure(_ error: Unmanaged<CFError>?) -> DeviceKeyError {
    guard let error = error?.takeRetainedValue() else {
      return .failed(status: nil)
    }
    return DeviceKeyError(status: CFErrorGetCode(error))
  }
}

/// iOS side of the device key bridge (docs/contracts/device-key-v0.md). The
/// class lives in this file to avoid hand-editing the Xcode project.
final class DeviceKeyBridge: NSObject, FlutterPlugin {
  static let methodChannelName = "com.abuzucom.listener/device_key"
  private static let maxMessageBytes = 1024

  // One queue for the whole process. Two first calls therefore create one
  // key, even from two Flutter engines.
  private static let queue = DispatchQueue(label: "com.abuzucom.listener.device-key")

  private let store: DeviceKeyStore

  init(store: DeviceKeyStore = DeviceKeyStore()) {
    self.store = store
  }

  static func register(with registrar: FlutterPluginRegistrar) {
    let channel = FlutterMethodChannel(name: methodChannelName, binaryMessenger: registrar.messenger())
    registrar.addMethodCallDelegate(DeviceKeyBridge(), channel: channel)
  }

  func handle(_ call: FlutterMethodCall, result: @escaping FlutterResult) {
    let store = self.store
    switch call.method {
    case "getPublicKey":
      DeviceKeyBridge.answer(result) { try store.publicKey() }
    case "sign":
      let message = (call.arguments as? FlutterStandardTypedData)?.data
      DeviceKeyBridge.answer(result) {
        guard let message, (1...DeviceKeyBridge.maxMessageBytes).contains(message.count) else {
          throw DeviceKeyError.badArguments
        }
        return try store.sign(message)
      }
    default:
      result(FlutterMethodNotImplemented)
    }
  }

  /// Runs the action off the main thread and answers on the main thread.
  private static func answer(_ result: @escaping FlutterResult, action: @escaping () throws -> Data) {
    queue.async {
      let answer: Any
      do {
        answer = FlutterStandardTypedData(bytes: try action())
      } catch {
        let failure = error as? DeviceKeyError ?? .failed(status: nil)
        answer = FlutterError(code: failure.code, message: nil, details: failure.status)
      }
      DispatchQueue.main.async { result(answer) }
    }
  }
}
