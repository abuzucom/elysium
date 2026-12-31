import Flutter
import Security
import XCTest

@testable import Runner

/// Runs in the simulator, which has no real Secure Enclave. A real phone
/// needs a manual test (docs/contracts/device-key-v0.md).
final class DeviceKeyTests: XCTestCase {
  private let tag = "com.abuzucom.listener.device-key.test"
  private let message = Data("elysium/session-challenge/v1".utf8)

  override func setUp() {
    super.setUp()
    deleteKey()
  }

  override func tearDown() {
    deleteKey()
    super.tearDown()
  }

  private func deleteKey() {
    let query: [CFString: Any] = [kSecClass: kSecClassKey, kSecAttrApplicationTag: Data(tag.utf8)]
    let status = SecItemDelete(query as CFDictionary)
    XCTAssertTrue(status == errSecSuccess || status == errSecItemNotFound, "status \(status)")
  }

  private func verifies(_ signature: Data, publicKey: Data, message: Data) throws -> Bool {
    let attributes: [CFString: Any] = [
      kSecAttrKeyType: kSecAttrKeyTypeECSECPrimeRandom, kSecAttrKeyClass: kSecAttrKeyClassPublic,
    ]
    let point = publicKey.suffix(65)
    let key = try XCTUnwrap(SecKeyCreateWithData(Data(point) as CFData, attributes as CFDictionary, nil))
    return SecKeyVerifySignature(
      key, .ecdsaSignatureMessageX962SHA256, message as CFData, signature as CFData, nil)
  }

  func testPublicKeyHasPkixForm() throws {
    let key = try DeviceKeyStore(tag: tag).publicKey()

    XCTAssertEqual(key.count, 91)
    XCTAssertEqual(
      key.prefix(27).map { String(format: "%02x", $0) }.joined(),
      "3059301306072a8648ce3d020106082a8648ce3d03010703420004")
  }

  func testKeyStaysTheSame() throws {
    let first = try DeviceKeyStore(tag: tag).publicKey()

    XCTAssertEqual(try DeviceKeyStore(tag: tag).publicKey(), first)
  }

  func testSignatureVerifies() throws {
    let store = DeviceKeyStore(tag: tag)
    let publicKey = try store.publicKey()

    let signature = try store.sign(message)

    XCTAssertLessThanOrEqual(signature.count, 72)
    XCTAssertTrue(try verifies(signature, publicKey: publicKey, message: message))
    XCTAssertFalse(try verifies(signature, publicKey: publicKey, message: message + Data([0])))
  }

  func testSignNeverCreatesKey() throws {
    let store = DeviceKeyStore(tag: tag)

    XCTAssertThrowsError(try store.sign(message)) { XCTAssertEqual($0 as? DeviceKeyError, .noKey) }
    XCTAssertThrowsError(try store.sign(message)) { XCTAssertEqual($0 as? DeviceKeyError, .noKey) }
  }

  func testStatusMapping() {
    XCTAssertEqual(DeviceKeyError(status: Int(errSecInteractionNotAllowed)), .locked)
    XCTAssertEqual(DeviceKeyError(status: Int(errSecParam)).status, Int(errSecParam))
    XCTAssertEqual(DeviceKeyError(status: Int(errSecParam)).code, "failed")
  }

  private func call(_ method: String, _ arguments: Any? = nil) -> Any? {
    let answered = expectation(description: method)
    var answer: Any?
    DeviceKeyBridge(store: DeviceKeyStore(tag: tag)).handle(
      FlutterMethodCall(methodName: method, arguments: arguments)
    ) {
      XCTAssertTrue(Thread.isMainThread)
      answer = $0
      answered.fulfill()
    }
    wait(for: [answered], timeout: 30)
    return answer
  }

  func testNamesFollowContract() {
    XCTAssertEqual(DeviceKeyBridge.methodChannelName, "com.abuzucom.listener/device_key")
    XCTAssertEqual(DeviceKeyStore.defaultTag, "com.abuzucom.listener.device-key.v0")
  }

  func testBridgeAnswersBothMethods() throws {
    let publicKey = try XCTUnwrap(call("getPublicKey") as? FlutterStandardTypedData).data

    let signature = try XCTUnwrap(call("sign", FlutterStandardTypedData(bytes: message)) as? FlutterStandardTypedData)

    XCTAssertTrue(try verifies(signature.data, publicKey: publicKey, message: message))
  }

  func testBridgeNamesErrors() {
    let cases: [(Any?, String)] = [
      (nil, "bad_arguments"),
      ("text", "bad_arguments"),
      (FlutterStandardTypedData(bytes: Data()), "bad_arguments"),
      (FlutterStandardTypedData(bytes: Data(count: 1025)), "bad_arguments"),
      (FlutterStandardTypedData(bytes: Data(count: 1024)), "no_key"),
    ]
    for (arguments, code) in cases {
      let error = call("sign", arguments) as? FlutterError
      XCTAssertEqual(error?.code, code)
      XCTAssertNil(error?.message)
      XCTAssertNil(error?.details)
    }
    XCTAssertTrue(call("deleteKey") as AnyObject === FlutterMethodNotImplemented)
  }

  func testParallelFirstCallsCreateOneKey() {
    let answered = expectation(description: "answers")
    answered.expectedFulfillmentCount = 8
    var keys = Set<Data>()
    for _ in 0..<8 {
      DeviceKeyBridge(store: DeviceKeyStore(tag: tag)).handle(
        FlutterMethodCall(methodName: "getPublicKey", arguments: nil)
      ) {
        if let key = $0 as? FlutterStandardTypedData { keys.insert(key.data) }
        answered.fulfill()
      }
    }
    wait(for: [answered], timeout: 60)
    XCTAssertEqual(keys.count, 1)
  }
}
