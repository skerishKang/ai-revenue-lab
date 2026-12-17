package com.padiem.connector.account

/**
 * What the owner is told after a sign-in, registration or disconnect step (#9758). Each value has
 * its own `connection_notice_<name>` string; a JVM test keeps the two sets equal.
 */
enum class ConnectionNotice(val isProblem: Boolean) {
    LOGIN_REQUIRED(true),
    LOGIN_WAITING(false),
    LOGIN_EXPIRED(true),
    LOGIN_ALREADY_USED(true),
    LOGIN_NOT_FOUND(true),
    LOGIN_NOT_ACCEPTED(true),
    SECURE_STORE_FAILED(true),
    BROWSER_UNAVAILABLE(true),
    SIGNED_IN(false),
    SESSION_EXPIRED(true),
    NOT_CONSENTED(false),
    CONSENT_VERSION_CHANGED(true),
    INVALID_REQUEST(true),
    ORIGIN_REJECTED(true),
    ROUTE_UNAVAILABLE(true),
    ALREADY_REGISTERED(true),
    CONFIRMATION_UNAVAILABLE(true),
    CONFIRMATION_FAILED(true),
    CHALLENGE_EXPIRED(true),
    CONFIRMATION_ALREADY_USED(true),
    PAIRING_PROOF_REFUSED(true),
    CONSENT_WITHDRAWN(true),
    DEVICE_CREDENTIAL_UNSAVED(true),
    SERVER_UNAVAILABLE(true),
    OFFLINE(true),
    REFUSED(true),
    CONNECTED(false),
    DISCONNECTED(false),
    DISCONNECT_FAILED(true),
    SIGNED_OUT(false),
    SIGNED_OUT_LOCAL_ONLY(false),
}

/**
 * One step's result. [code] is the server's bounded error code (shown so the owner can report it);
 * [serverMessage] is the server's own Korean guidance when it sent one.
 */
data class FlowResult(
    val notice: ConnectionNotice,
    val code: String? = null,
    val serverMessage: String? = null,
)
