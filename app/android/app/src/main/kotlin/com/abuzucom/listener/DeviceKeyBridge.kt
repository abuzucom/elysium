package com.abuzucom.listener

import android.content.Context
import android.os.Handler
import android.os.Looper
import io.flutter.plugin.common.BinaryMessenger
import io.flutter.plugin.common.MethodCall
import io.flutter.plugin.common.MethodChannel
import java.util.concurrent.Executors

/** Android side of the device key bridge (docs/contracts/device-key-v0.md). */
class DeviceKeyBridge private constructor(private val store: DeviceKeyStore) : MethodChannel.MethodCallHandler {
    companion object {
        const val METHOD_CHANNEL = "com.abuzucom.listener/device_key"
        private const val MAX_MESSAGE_BYTES = 1024

        // One thread for the whole process. Two first calls therefore
        // create one key, even from two Flutter engines.
        private val executor = Executors.newSingleThreadExecutor()
        private val mainThread = Handler(Looper.getMainLooper())

        /** Registers the bridge channel on [messenger]. */
        fun register(messenger: BinaryMessenger, context: Context) {
            val bridge = DeviceKeyBridge(DeviceKeyStore(context.applicationContext))
            MethodChannel(messenger, METHOD_CHANNEL).setMethodCallHandler(bridge)
        }
    }

    override fun onMethodCall(call: MethodCall, result: MethodChannel.Result) {
        when (call.method) {
            "getPublicKey" -> answer(result) { store.publicKey() }
            "sign" -> {
                val message = call.arguments as? ByteArray
                answer(result) {
                    if (message == null || message.isEmpty() || message.size > MAX_MESSAGE_BYTES) {
                        throw DeviceKeyException(DeviceKeyError.BAD_ARGUMENTS)
                    }
                    store.sign(message)
                }
            }
            else -> result.notImplemented()
        }
    }

    /** Runs [action] off the main thread and answers on the main thread. */
    private fun answer(result: MethodChannel.Result, action: () -> ByteArray) {
        executor.execute {
            try {
                val bytes = action()
                mainThread.post { result.success(bytes) }
            } catch (error: DeviceKeyException) {
                mainThread.post { result.error(error.error.code, null, null) }
            }
        }
    }
}
