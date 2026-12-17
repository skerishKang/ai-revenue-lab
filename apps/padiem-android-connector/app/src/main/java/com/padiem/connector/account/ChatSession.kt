package com.padiem.connector.account

import android.content.Context
import com.padiem.connector.contract.AndroidConnectorContract
import com.padiem.connector.contract.Json
import com.padiem.connector.data.KeystoreSealedFile

/**
 * The owner's Chat sign-in on this phone (#9758): the ordinary `padiem_session` value the sign-in
 * handoff claim returned, and when the server said it lapses. It is a bearer secret, so it only
 * lives in a [ChatSessionVault] and [toString] never prints it.
 */
class ChatSession(val token: String, val expiresAtEpochSeconds: Long?) {

    fun isLive(nowEpochSeconds: Long): Boolean =
        expiresAtEpochSeconds == null || nowEpochSeconds < expiresAtEpochSeconds

    /** The headers a session-carrying request sends: the one cookie, and the Chat Origin. */
    fun requestHeaders(): Map<String, String> = mapOf(
        "Cookie" to AndroidConnectorContract.SESSION_COOKIE + "=" + token,
        "Origin" to AndroidConnectorContract.CHAT_ORIGIN,
    )

    fun encode(): ByteArray =
        Json.encode(linkedMapOf<String, Any?>("session" to token, "expires_at" to expiresAtEpochSeconds))
            .toByteArray(Charsets.UTF_8)

    override fun toString(): String = "ChatSession(redacted)"

    companion object {
        // RFC 6265 cookie-octet: no whitespace, quote, comma, semicolon or backslash.
        private val COOKIE_VALUE = Regex("^[\\x21\\x23-\\x2B\\x2D-\\x3A\\x3C-\\x5B\\x5D-\\x7E]+$")

        fun decode(bytes: ByteArray): ChatSession? {
            val value = Json.parseObject(String(bytes, Charsets.UTF_8)) ?: return null
            val token = value["session"] as? String ?: return null
            if (!COOKIE_VALUE.matches(token)) return null
            val expires = value["expires_at"]
            if (expires != null && expires !is Long) return null
            return ChatSession(token, expires as Long?)
        }

        /**
         * The `padiem_session` cookie among the claim's `Set-Cookie` values, with its `Max-Age`
         * turned into an absolute expiry. A deletion (`Max-Age` of zero or less) or a value that
         * is not a plain cookie octet string is not a session.
         */
        fun fromSetCookies(values: List<String>, nowEpochSeconds: Long): ChatSession? {
            for (header in values) {
                val parts = header.split(';').map { it.trim() }
                val pair = parts.first()
                if ('=' !in pair) continue
                if (pair.substringBefore('=').trim() != AndroidConnectorContract.SESSION_COOKIE) continue
                val token = pair.substringAfter('=').trim()
                if (!COOKIE_VALUE.matches(token)) return null
                var maxAge: Long? = null
                for (attribute in parts.drop(1)) {
                    if ('=' !in attribute) continue
                    if (attribute.substringBefore('=').trim().equals("Max-Age", ignoreCase = true)) {
                        maxAge = attribute.substringAfter('=').trim().toLongOrNull() ?: return null
                    }
                }
                if (maxAge != null && maxAge <= 0) return null
                return ChatSession(token, maxAge?.let { nowEpochSeconds + it })
            }
            return null
        }
    }
}

/** Where the [ChatSession] lives. The production store is [KeystoreChatSessionVault]. */
interface ChatSessionVault {
    fun save(session: ChatSession): Boolean
    fun read(): ChatSession?
    fun clear(): Boolean
}

/**
 * The session sealed by its own AndroidKeyStore key into a private `no_backup` file — the same
 * sealing the device credential uses, under a separate key alias and file. Never shared
 * preferences, never a log line.
 */
class KeystoreChatSessionVault(context: Context) : ChatSessionVault {

    private val sealed = KeystoreSealedFile(context.noBackupFilesDir, KEY_ALIAS, FILE_NAME)

    override fun save(session: ChatSession): Boolean = sealed.saveAndConfirm(session.encode())

    override fun read(): ChatSession? = sealed.read()?.let(ChatSession::decode)

    override fun clear(): Boolean = sealed.clear()

    private companion object {
        const val KEY_ALIAS = "padiem-connector-chat-session"
        const val FILE_NAME = "chat-session.bin"
    }
}
