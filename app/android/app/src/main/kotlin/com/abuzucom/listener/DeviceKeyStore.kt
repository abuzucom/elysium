package com.abuzucom.listener

import android.content.Context
import android.os.Build
import android.os.UserManager
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyInfo
import android.security.keystore.KeyProperties
import java.io.IOException
import java.security.GeneralSecurityException
import java.security.KeyFactory
import java.security.KeyPairGenerator
import java.security.KeyStore
import java.security.PrivateKey
import java.security.Signature
import java.security.spec.ECGenParameterSpec

/** Error codes of docs/contracts/device-key-v0.md. */
enum class DeviceKeyError(val code: String) {
    UNSUPPORTED("unsupported"),
    LOCKED("locked"),
    NO_KEY("no_key"),
    BAD_ARGUMENTS("bad_arguments"),
    FAILED("failed"),
}

/** The device key is not usable. No message holds key or message bytes. */
class DeviceKeyException(val error: DeviceKeyError, cause: Throwable? = null) : Exception(error.code, cause)

/**
 * The one ECDSA P-256 key of this phone in the Android Keystore.
 *
 * The private key stays in secure hardware. The store refuses a phone that
 * keeps the key in software. It is not safe for concurrent use, so the
 * bridge runs one call at a time.
 */
class DeviceKeyStore(private val context: Context) {
    companion object {
        private const val PROVIDER = "AndroidKeyStore"
        private const val ALIAS = "com.abuzucom.listener.device-key.v0"
        private const val CURVE = "secp256r1"
        private const val SIGNATURE = "SHA256withECDSA"
    }

    /** Returns the PKIX DER public key and creates the key when none exists. */
    fun publicKey(): ByteArray = guarded { keyStore ->
        if (!keyStore.containsAlias(ALIAS)) {
            createKey()
        }
        requireHardwareKey(keyStore)
        val certificate = keyStore.getCertificate(ALIAS) ?: throw DeviceKeyException(DeviceKeyError.FAILED)
        certificate.publicKey.encoded
    }

    /** Signs the SHA-256 digest of [message]. Never creates a key. */
    fun sign(message: ByteArray): ByteArray = guarded { keyStore ->
        if (!keyStore.containsAlias(ALIAS)) {
            throw DeviceKeyException(DeviceKeyError.NO_KEY)
        }
        val signature = Signature.getInstance(SIGNATURE)
        signature.initSign(requireHardwareKey(keyStore))
        signature.update(message)
        signature.sign()
    }

    private fun createKey() {
        val generator = KeyPairGenerator.getInstance(KeyProperties.KEY_ALGORITHM_EC, PROVIDER)
        // The app renews its token with a locked screen, so the key asks
        // for no user authentication and no unlocked device.
        generator.initialize(
            KeyGenParameterSpec.Builder(ALIAS, KeyProperties.PURPOSE_SIGN)
                .setAlgorithmParameterSpec(ECGenParameterSpec(CURVE))
                .setDigests(KeyProperties.DIGEST_SHA256)
                .build(),
        )
        generator.generateKeyPair()
    }

    /**
     * Returns the private key when secure hardware holds it. Deletes it and
     * refuses otherwise. The check runs at every use, because the process
     * can end between the creation of a key and its first check.
     */
    private fun requireHardwareKey(keyStore: KeyStore): PrivateKey {
        val key = keyStore.getKey(ALIAS, null) as? PrivateKey ?: throw DeviceKeyException(DeviceKeyError.FAILED)
        val info = KeyFactory.getInstance(key.algorithm, PROVIDER).getKeySpec(key, KeyInfo::class.java)
        if (!isInSecureHardware(info)) {
            keyStore.deleteEntry(ALIAS)
            throw DeviceKeyException(DeviceKeyError.UNSUPPORTED)
        }
        return key
    }

    private fun isInSecureHardware(info: KeyInfo): Boolean {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
            return info.securityLevel == KeyProperties.SECURITY_LEVEL_TRUSTED_ENVIRONMENT ||
                info.securityLevel == KeyProperties.SECURITY_LEVEL_STRONGBOX
        }
        // The replacement of this deprecated check needs Android 12.
        return info.isInsideSecureHardware
    }

    /** Maps every platform failure to an error code of the contract. */
    private fun <T> guarded(action: (KeyStore) -> T): T {
        val userManager = context.getSystemService(UserManager::class.java)
        if (userManager != null && !userManager.isUserUnlocked) {
            throw DeviceKeyException(DeviceKeyError.LOCKED)
        }
        try {
            return action(KeyStore.getInstance(PROVIDER).apply { load(null) })
        } catch (error: GeneralSecurityException) {
            throw DeviceKeyException(DeviceKeyError.FAILED, error)
        } catch (error: RuntimeException) {
            // The keystore reports failures of its service with several
            // unchecked types. An uncaught one would end the app, and Dart
            // would wait for an answer that never comes.
            throw DeviceKeyException(DeviceKeyError.FAILED, error)
        } catch (error: IOException) {
            throw DeviceKeyException(DeviceKeyError.FAILED, error)
        }
    }
}
