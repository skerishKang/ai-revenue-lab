package com.padiem.connector.account

import com.padiem.connector.contract.AndroidConnectorContract
import com.padiem.connector.contract.Json
import com.padiem.connector.net.DeviceOfflineException
import com.padiem.connector.net.DeviceProtocolException
import com.padiem.connector.net.HttpExchange
import com.padiem.connector.net.HttpReply
import java.time.Instant

/** The signed-in Chat account as the server reports it, for display only. */
data class AccountSummary(val email: String?, val name: String?)

/**
 * One sign-in in progress. [claimSecret] stays in memory: it is never written to a store, and a
 * process restart simply starts a new sign-in. [toString] never prints it.
 */
class PendingLogin(
    val handoffId: String,
    internal val claimSecret: String,
    val userCode: String,
    val authorizationUrl: String,
    val expiresAtEpochSeconds: Long,
) {
    override fun toString(): String = "PendingLogin(handoffId=$handoffId)"
}

sealed interface LoginStep {
    /** The browser should open [PendingLogin.authorizationUrl]; the app shows [PendingLogin.userCode]. */
    data class Started(val pending: PendingLogin) : LoginStep

    /** Not finished yet. [transient] says why the last check could not tell, when it could not. */
    data class Waiting(val pending: PendingLogin, val transient: ConnectionNotice? = null) : LoginStep

    /** Signed in. [account] is null when the confirmation read could not reach the server. */
    data class SignedIn(val account: AccountSummary?) : LoginStep

    data class Failed(val result: FlowResult) : LoginStep
}

/** What the app knows about the stored sign-in on launch. */
sealed interface AccountCheck {
    data object SignedOut : AccountCheck
    data class SignedIn(val account: AccountSummary?) : AccountCheck
    data object Expired : AccountCheck
}

/**
 * #9758: Chat sign-in for this app over the existing Android sign-in handoff — no password in the
 * app, no new authority. [start] creates the handoff, [poll] reads its state with the one-time
 * claim secret, and once the owner has confirmed the app-shown code in the browser that finished
 * Google, the claim returns the ordinary `padiem_session` cookie, which goes straight into the
 * [ChatSessionVault]. [signOut] revokes that one canonical session on the server, then forgets it
 * locally whatever the server answered.
 */
class ChatLoginClient(
    private val http: HttpExchange,
    private val vault: ChatSessionVault,
    private val nowEpochSeconds: () -> Long = { Instant.now().epochSecond },
) {

    fun start(): LoginStep {
        val reply = when (val sent = exchange("POST", AndroidConnectorContract.LOGIN_HANDOFF_PATH, emptyMap(), EMPTY_BODY)) {
            is Sent.Reply -> sent.reply
            Sent.Offline -> return LoginStep.Failed(FlowResult(ConnectionNotice.OFFLINE))
            Sent.Unreadable -> return LoginStep.Failed(FlowResult(ConnectionNotice.REFUSED, REPLY_UNREADABLE))
        }
        if (reply.status != 200) return LoginStep.Failed(handoffFailure(reply))
        val payload = Json.parseObject(reply.body)
        val handoffId = payload?.get("handoff_id") as? String
        val claimSecret = payload?.get("claim_secret") as? String
        val userCode = payload?.get("user_code") as? String
        val url = payload?.get("authorization_url") as? String
        val expiresIn = payload?.get("expires_in") as? Long
        if (handoffId == null || !HANDOFF_ID.matches(handoffId) ||
            claimSecret == null || !CLAIM_SECRET.matches(claimSecret) ||
            userCode == null || !USER_CODE.matches(userCode) ||
            url == null || !url.startsWith("https://") ||
            expiresIn == null || expiresIn <= 0
        ) {
            return LoginStep.Failed(FlowResult(ConnectionNotice.REFUSED, "android_handoff_invalid_reply"))
        }
        return LoginStep.Started(PendingLogin(handoffId, claimSecret, userCode, url, nowEpochSeconds() + expiresIn))
    }

    fun poll(pending: PendingLogin): LoginStep {
        if (nowEpochSeconds() >= pending.expiresAtEpochSeconds) {
            return LoginStep.Failed(FlowResult(ConnectionNotice.LOGIN_EXPIRED))
        }
        val path = AndroidConnectorContract.LOGIN_HANDOFF_PATH + "/" + pending.handoffId
        val reply = when (val sent = exchange("GET", path, secretHeader(pending), null)) {
            is Sent.Reply -> sent.reply
            Sent.Offline -> return LoginStep.Waiting(pending, ConnectionNotice.OFFLINE)
            Sent.Unreadable -> return LoginStep.Waiting(pending, ConnectionNotice.SERVER_UNAVAILABLE)
        }
        if (reply.status == 503) return LoginStep.Waiting(pending, ConnectionNotice.SERVER_UNAVAILABLE)
        if (reply.status != 200) return LoginStep.Failed(handoffFailure(reply))
        return when (Json.parseObject(reply.body)?.get("status")) {
            "awaiting_login", "awaiting_confirmation" -> LoginStep.Waiting(pending)
            "ready" -> claim(pending)
            "claimed" -> LoginStep.Failed(FlowResult(ConnectionNotice.LOGIN_ALREADY_USED))
            "expired", "cancelled" -> LoginStep.Failed(FlowResult(ConnectionNotice.LOGIN_EXPIRED))
            else -> LoginStep.Failed(FlowResult(ConnectionNotice.REFUSED, "android_handoff_invalid_reply"))
        }
    }

    /** The stored session while it is live; a lapsed one is forgotten here. */
    fun session(): ChatSession? {
        val stored = vault.read() ?: return null
        if (stored.isLive(nowEpochSeconds())) return stored
        vault.clear()
        return null
    }

    /** On launch: is the stored session still the server's signed-in account? */
    fun check(): AccountCheck {
        val session = session() ?: return AccountCheck.SignedOut
        return when (val read = readAccount(session)) {
            AccountRead.Rejected -> {
                vault.clear()
                AccountCheck.Expired
            }
            is AccountRead.Known -> AccountCheck.SignedIn(read.account)
            AccountRead.Unknown -> AccountCheck.SignedIn(null)
        }
    }

    /** The server refused the session (401): it is no longer usable on this phone. */
    fun forget() {
        vault.clear()
    }

    fun signOut(): FlowResult {
        val session = vault.read()
        val revoked = session != null &&
            (exchange("POST", AndroidConnectorContract.LOGOUT_PATH, session.requestHeaders(), EMPTY_BODY) as? Sent.Reply)
                ?.reply?.status == 200
        vault.clear()
        return FlowResult(
            if (session == null || revoked) ConnectionNotice.SIGNED_OUT else ConnectionNotice.SIGNED_OUT_LOCAL_ONLY,
        )
    }

    private fun claim(pending: PendingLogin): LoginStep {
        val path = AndroidConnectorContract.LOGIN_HANDOFF_PATH + "/" + pending.handoffId + "/claim"
        val reply = when (val sent = exchange("POST", path, secretHeader(pending), EMPTY_BODY)) {
            is Sent.Reply -> sent.reply
            Sent.Offline -> return LoginStep.Waiting(pending, ConnectionNotice.OFFLINE)
            Sent.Unreadable -> return LoginStep.Failed(FlowResult(ConnectionNotice.REFUSED, REPLY_UNREADABLE))
        }
        if (reply.status != 200) {
            if (errorCode(reply) == "android_handoff_pending") return LoginStep.Waiting(pending)
            return LoginStep.Failed(handoffFailure(reply))
        }
        val session = ChatSession.fromSetCookies(reply.setCookies, nowEpochSeconds())
            ?: return LoginStep.Failed(FlowResult(ConnectionNotice.LOGIN_NOT_ACCEPTED, "session_cookie_missing"))
        if (!vault.save(session)) return LoginStep.Failed(FlowResult(ConnectionNotice.SECURE_STORE_FAILED))
        return when (val read = readAccount(session)) {
            AccountRead.Rejected -> {
                vault.clear()
                LoginStep.Failed(FlowResult(ConnectionNotice.LOGIN_NOT_ACCEPTED))
            }
            is AccountRead.Known -> LoginStep.SignedIn(read.account)
            AccountRead.Unknown -> LoginStep.SignedIn(null)
        }
    }

    private fun readAccount(session: ChatSession): AccountRead {
        val headers = mapOf("Cookie" to AndroidConnectorContract.SESSION_COOKIE + "=" + session.token)
        val reply = (exchange("GET", AndroidConnectorContract.AUTH_STATUS_PATH, headers, null) as? Sent.Reply)?.reply
            ?: return AccountRead.Unknown
        if (reply.status != 200) return AccountRead.Unknown
        val payload = Json.parseObject(reply.body) ?: return AccountRead.Unknown
        if (payload["authenticated"] != true) return AccountRead.Rejected
        val user = payload["user"] as? Map<*, *>
        return AccountRead.Known(AccountSummary(user?.get("email") as? String, user?.get("name") as? String))
    }

    private fun handoffFailure(reply: HttpReply): FlowResult {
        val code = errorCode(reply)
        val notice = when {
            code == "android_handoff_claimed" -> ConnectionNotice.LOGIN_ALREADY_USED
            code == "android_handoff_expired" || reply.status == 410 -> ConnectionNotice.LOGIN_EXPIRED
            code == "android_handoff_not_found" -> ConnectionNotice.LOGIN_NOT_FOUND
            reply.status == 404 || reply.status == 405 -> ConnectionNotice.ROUTE_UNAVAILABLE
            reply.status == 503 -> ConnectionNotice.SERVER_UNAVAILABLE
            else -> ConnectionNotice.REFUSED
        }
        return FlowResult(notice, code ?: reply.status.toString())
    }

    private fun errorCode(reply: HttpReply): String? =
        (Json.parseObject(reply.body)?.get("error") as? Map<*, *>)?.get("code") as? String

    private fun secretHeader(pending: PendingLogin): Map<String, String> =
        mapOf(AndroidConnectorContract.LOGIN_HANDOFF_SECRET_HEADER to pending.claimSecret)

    private fun exchange(method: String, path: String, headers: Map<String, String>, body: String?): Sent =
        try {
            Sent.Reply(http.send(method, path, headers, body))
        } catch (error: DeviceOfflineException) {
            Sent.Offline
        } catch (error: DeviceProtocolException) {
            Sent.Unreadable
        }

    private sealed interface Sent {
        data class Reply(val reply: HttpReply) : Sent
        data object Offline : Sent
        data object Unreadable : Sent
    }

    private sealed interface AccountRead {
        data class Known(val account: AccountSummary) : AccountRead
        data object Rejected : AccountRead
        data object Unknown : AccountRead
    }

    private companion object {
        const val EMPTY_BODY = "{}"
        const val REPLY_UNREADABLE = "reply_unreadable"
        val HANDOFF_ID = Regex("^aho_[A-Za-z0-9_-]{8,96}$")
        val CLAIM_SECRET = Regex("^[A-Za-z0-9_-]{16,128}$")
        val USER_CODE = Regex("^[A-Z0-9]{4}-[A-Z0-9]{4}$")
    }
}
