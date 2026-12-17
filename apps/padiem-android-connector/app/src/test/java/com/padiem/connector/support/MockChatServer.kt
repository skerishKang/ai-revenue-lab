package com.padiem.connector.support

import com.padiem.connector.account.ChatSession
import com.padiem.connector.account.ChatSessionVault
import com.padiem.connector.contract.AndroidConnectorContract
import com.padiem.connector.contract.Json
import com.padiem.connector.enrollment.ConnectorEnrollmentClient
import com.padiem.connector.net.DeviceOfflineException
import com.padiem.connector.net.HttpExchange
import com.padiem.connector.net.HttpReply

/**
 * A JVM stand-in for the Chat origin the phone talks to (#9758): the existing Android sign-in
 * handoff (`android_auth_routes.py`), `/api/auth/status`, `/api/auth/logout`, the enrollment
 * challenge/redeem routes, and the #10050 disconnect route, which it checks the way the Chat server
 * does first — the one-time claim secret on the handoff, the same-origin guard on a
 * cookie-carrying POST, and the owner session on the Android challenge and disconnect.
 */
class MockChatServer(val broker: MockBrokerSurface = MockBrokerSurface()) : HttpExchange {

    class Recorded(val method: String, val path: String, val headers: Map<String, String>, val body: String?)

    val requests = mutableListOf<Recorded>()
    var offline = false

    val handoffId = "aho_mockHandoff0123456789abcdefXYZ"
    val claimSecret = "claim-secret-0123456789abcdefghijklmnopqrstuvw"
    val userCode = "ABCD-EF23"
    var handoffStatus = "awaiting_login"
    var handoffNotFound = false
    var claimReply: HttpReply? = null

    var sessionToken = "v1.bW9jay1zZXNzaW9u.bW9jay1zaWduYXR1cmU"
    var sessionMaxAge = 2_592_000L
    var authenticated = true
    var logoutStatus = 200
    var sessionRevoked = false

    var challengeReply: HttpReply? = null
    var redeemReply: HttpReply? = null
    var disconnectReply: HttpReply? = null

    override fun send(method: String, path: String, headers: Map<String, String>, bodyJson: String?): HttpReply {
        requests.add(Recorded(method, path, headers, bodyJson))
        if (offline) throw DeviceOfflineException("mock offline")
        val handoff = AndroidConnectorContract.LOGIN_HANDOFF_PATH
        return when {
            method == "POST" && path == handoff -> created()
            method == "GET" && path == "$handoff/$handoffId" -> withSecret(headers) { status() }
            method == "POST" && path == "$handoff/$handoffId/claim" -> withSecret(headers) { claim() }
            method == "GET" && path == AndroidConnectorContract.AUTH_STATUS_PATH -> authStatus(headers)
            method == "POST" && path == AndroidConnectorContract.LOGOUT_PATH -> sameOrigin(headers) { logout() }
            method == "POST" && path == AndroidConnectorContract.ENROLLMENT_CHALLENGE_PATH ->
                sameOrigin(headers) { challenge(headers, bodyJson.orEmpty()) }
            method == "POST" && path == ConnectorEnrollmentClient.REDEEM_PATH ->
                sameOrigin(headers) { redeemReply ?: broker.handle(path, "POST", "application/json", bodyJson.orEmpty()).let { HttpReply(it.status, it.body) } }
            method == "POST" && path == AndroidConnectorContract.ENROLLMENT_DISCONNECT_PATH ->
                sameOrigin(headers) { disconnect(headers, bodyJson.orEmpty()) }
            else -> HttpReply(404, "Not Found")
        }
    }

    fun sessionCookie(): String = AndroidConnectorContract.SESSION_COOKIE + "=" + sessionToken

    private fun created() = json(
        200,
        "handoff_id" to handoffId,
        "claim_secret" to claimSecret,
        "user_code" to userCode,
        "authorization_url" to "https://accounts.example.test/o/oauth2/auth?state=signed",
        "expires_in" to 600L,
    )

    private fun status(): HttpReply =
        if (handoffNotFound) error(404, "android_handoff_not_found") else json(200, "status" to handoffStatus, "expires_in" to 500L)

    private fun claim(): HttpReply {
        claimReply?.let { return it }
        if (handoffStatus != "ready") return error(409, "android_handoff_pending")
        handoffStatus = "claimed"
        return HttpReply(
            200,
            Json.encode(linkedMapOf<String, Any?>("authenticated" to true)),
            listOf(
                "other_cookie=1; Path=/",
                sessionCookie() + "; HttpOnly; Max-Age=$sessionMaxAge; Path=/; SameSite=lax; Secure",
            ),
        )
    }

    private fun authStatus(headers: Map<String, String>): HttpReply {
        val signedIn = authenticated && !sessionRevoked && headers["Cookie"] == sessionCookie()
        return HttpReply(
            200,
            Json.encode(
                linkedMapOf<String, Any?>(
                    "ready" to true,
                    "authenticated" to signedIn,
                    "user" to if (signedIn) linkedMapOf<String, Any?>("email" to "owner@example.test", "name" to "Owner") else null,
                ),
            ),
        )
    }

    private fun logout(): HttpReply {
        if (logoutStatus == 200) sessionRevoked = true
        return json(logoutStatus, "ok" to (logoutStatus == 200))
    }

    private fun challenge(headers: Map<String, String>, body: String): HttpReply {
        if (sessionRevoked || headers["Cookie"] != sessionCookie()) {
            return HttpReply(401, Json.encode(mapOf("ok" to false, "error" to mapOf("code" to "canonical_session_required"))))
        }
        challengeReply?.let { return it }
        val reply = broker.handle(AndroidConnectorContract.ENROLLMENT_CHALLENGE_PATH, "POST", "application/json", body)
        return HttpReply(reply.status, reply.body)
    }

    /** #10050: session, closed body, exact JSON true; then the broker revoke and consent withdrawal. */
    private fun disconnect(headers: Map<String, String>, body: String): HttpReply {
        if (sessionRevoked || headers["Cookie"] != sessionCookie()) {
            return error(401, "canonical_session_required")
        }
        disconnectReply?.let { return it }
        val payload = Json.parseObject(body)
        if (payload == null || payload.keys != setOf("device_id", "confirmed") || payload["confirmed"] != true) {
            return error(400, "connector_enrollment_invalid_request")
        }
        val device = payload["device_id"] as? String ?: return error(400, "connector_enrollment_invalid_request")
        if (!broker.disconnect(device)) return error(403, "enrollment_consent_required")
        return json(
            200,
            "ok" to true,
            "disconnected" to linkedMapOf<String, Any?>(
                "device_id" to device,
                "binding_revoked" to true,
                "consent_withdrawn" to true,
            ),
        )
    }

    private fun withSecret(headers: Map<String, String>, reply: () -> HttpReply): HttpReply =
        if (headers[AndroidConnectorContract.LOGIN_HANDOFF_SECRET_HEADER] == claimSecret) reply() else error(404, "android_handoff_not_found")

    /** `same_origin_guard.py`: a cookie-carrying POST must name the Chat origin exactly. */
    private fun sameOrigin(headers: Map<String, String>, reply: () -> HttpReply): HttpReply =
        if (headers.containsKey("Cookie") && headers["Origin"] != AndroidConnectorContract.CHAT_ORIGIN) {
            error(403, "origin_rejected")
        } else {
            reply()
        }

    private fun json(status: Int, vararg fields: Pair<String, Any?>) = HttpReply(status, Json.encode(linkedMapOf(*fields)))

    private fun error(status: Int, code: String) =
        HttpReply(status, Json.encode(mapOf("error" to mapOf("code" to code, "message" to "mock"))))
}

/** The session store a test can inspect; a failing save stands for an unreadable Keystore. */
class InMemoryChatSessionVault : ChatSessionVault {
    var stored: ChatSession? = null
    var failSave = false

    override fun save(session: ChatSession): Boolean {
        if (failSave) return false
        stored = session
        return true
    }

    override fun read(): ChatSession? = stored

    override fun clear(): Boolean {
        stored = null
        return true
    }
}
