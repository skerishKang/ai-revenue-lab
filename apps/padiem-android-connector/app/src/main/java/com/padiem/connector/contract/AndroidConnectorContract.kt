package com.padiem.connector.contract

import java.text.Normalizer

/**
 * The #5163 Android connector wire contract, transcribed from
 * `docs/operations/ANDROID_CONNECTOR_SERVER_CONTRACT_20261019.md`.
 *
 * These are server-owned literals. A client-side edit here is a contract change and
 * needs the matching server revision, not the other way round.
 */
object AndroidConnectorContract {
    const val PROFILE_CONTRACT_VERSION = "claw-local-android-saf-profile.v1"
    const val PROFILE_REF = "profile.android.saf-txt.v1"
    const val TEXT_RESULT_CONTRACT_VERSION = "claw-local-agent-text-result.v1"
    const val COMMAND_MATERIAL_CONTRACT_VERSION = "claw-local-command-material.v2"

    const val RECEIPT_FORMAT = "claw-android-saf-txt-read-approval.v1"
    const val LOCAL_POLICY_REF = "padiem_android_saf_selected_root_read_policy_v1"
    const val APPROVAL_AUTHORITY_REF = "claw_connector_android_txt_request_v1"
    const val AGENT_RUNTIME_ID = "claw_android_saf_txt_v1"
    const val TOOL_ID = "local.filesystem.read"
    const val CAPABILITY = "local.filesystem.read"
    const val READ_OPERATION = "read"
    const val READ_SUFFIX = ".txt"
    const val REQUIREMENT_USER_CONFIRMATION = "user_confirmation"

    const val MAX_TEXT_RESULT_BYTES = 768
    const val MAX_DECLARED_FOLDERS = 8
    const val MAX_FOLDER_DISPLAY_NAME = 80
    const val MAX_PATH_CHARS = 1024
    const val APPROVAL_WINDOW_SECONDS = 300L
    const val MAX_REQUEST_BODY_BYTES = 262_144
    const val MAX_RESPONSE_BODY_BYTES = 262_144

    const val ROUTE_SESSION = "/session"
    const val ROUTE_POLL = "/poll"
    const val ROUTE_MATERIAL = "/material"
    const val ROUTE_HEARTBEAT = "/heartbeat"
    const val ROUTE_ACKNOWLEDGE = "/acknowledge"
    const val ROUTE_TEXT_RESULT = "/text-result"
    const val ROUTE_ANDROID_PROFILE = "/android-profile"

    const val STATE_PENDING = "pending"
    const val STATE_CONTENT = "content"
    const val TERMINATION_EXITED = "exited"

    const val PAIRING_PROOF_TRANSCRIPT = "claw-local-agent-pairing-proof.v1"
    const val PAIRING_PROOF_REF_PREFIX = "pairing-proof:"
    const val INSTALL_ACK_TRANSCRIPT_VERSION = "padiem.connector-device-install-ack.v1"
    const val INSTALL_PROOF_KIND = "protected_store_save_readback"

    /**
     * #7732: the version of the enrollment consent this app shows (strings.xml
     * `enrollment_consent_*`), sent with that consent. The server owns the value: it is
     * `padiem_connector_enrollment.CONNECTOR_ENROLLMENT_ANDROID_UI_CONSENT_VERSION`, a member of
     * the server's single accepted list, and a contract test fails when the two differ. New
     * consent wording means a new version here AND in that server list, in the same change.
     */
    const val ENROLLMENT_CONSENT_VERSION = "android-enrollment-consent-v1"
    const val ENROLLMENT_CHALLENGE_PATH = "/api/claw/connector/android-enrollment/challenge"
    const val ENROLLMENT_CONSENT_REQUIRED = "connector_enrollment_explicit_consent_required"

    /**
     * #9758/#10050: the app-session disconnect route on the Chat origin. The request carries the
     * owner's `padiem_session` cookie and [CHAT_ORIGIN], and the closed body `{device_id,
     * confirmed: true}`. On 200 the server has revoked this device's canonical Broker binding and
     * credential and withdrawn its enrollment consent; only then does the app forget them.
     */
    const val ENROLLMENT_DISCONNECT_PATH = "/api/claw/connector/android-enrollment/disconnect"

    /**
     * #9758: the Chat origin this app signs in to and enrolls through, and the existing Android
     * sign-in handoff it uses (`apps/padiem-chat/app/android_auth_routes.py`). The app keeps the
     * one-time claim secret in memory, the owner confirms the app-shown code in the browser that
     * finished Google, and the claim returns the ordinary `padiem_session` cookie. Every
     * session-carrying POST sends [CHAT_ORIGIN] as its Origin, which is what the server's
     * same-origin guard compares (`same_origin_guard.py`).
     */
    const val CHAT_ORIGIN = "https://chat.padiem.net"
    const val LOGIN_HANDOFF_PATH = "/auth/android/handoff"
    const val LOGIN_HANDOFF_SECRET_HEADER = "X-Padiem-Handoff-Secret"
    const val AUTH_STATUS_PATH = "/api/auth/status"
    const val LOGOUT_PATH = "/api/auth/logout"
    const val SESSION_COOKIE = "padiem_session"

    /** Canonical broker route set for this device class; anything else fails closed. */
    val DEVICE_ROUTES = setOf(
        ROUTE_SESSION, ROUTE_POLL, ROUTE_MATERIAL, ROUTE_HEARTBEAT,
        ROUTE_ACKNOWLEDGE, ROUTE_TEXT_RESULT, ROUTE_ANDROID_PROFILE,
    )

    private val REF = Regex("^[A-Za-z0-9][A-Za-z0-9._:@+\\-]{0,255}$")
    private val HEX64 = Regex("^[0-9a-f]{64}$")

    fun isOpaqueRef(value: Any?): Boolean = value is String && REF.matches(value)

    fun isDigest(value: Any?): Boolean = value is String && HEX64.matches(value)

    /**
     * A relative display path the server accepts: at most [MAX_PATH_CHARS] characters,
     * already NFC, no surrounding whitespace, no control character, no URI, no drive
     * letter, no empty / `.` / `..` segment, and it names an exact `.txt` document.
     * Mirrors `connector_android_saf_approval_material._relative_txt_path` so the phone
     * refuses the same values the server refuses instead of attempting them.
     */
    fun isRelativeReadPath(value: Any?): Boolean {
        if (value !is String || value.isEmpty() || value.length > MAX_PATH_CHARS) return false
        if (Normalizer.normalize(value, Normalizer.Form.NFC) != value) return false
        if (value.trim { ch -> ch <= ' ' } != value) return false
        if (value.any { it.code < 32 || it.code == 127 }) return false
        if (value.contains("://") || value.lowercase().startsWith("content:")) return false
        val parts = value.replace('\\', '/').split("/")
        if (value.startsWith("/") || value.startsWith("\\")) return false
        if (value.length >= 2 && value[1] == ':') return false
        if (parts.first().contains(':')) return false
        if (parts.any { it.isEmpty() || it == "." || it == ".." }) return false
        return value.lowercase().endsWith(READ_SUFFIX)
    }
}
