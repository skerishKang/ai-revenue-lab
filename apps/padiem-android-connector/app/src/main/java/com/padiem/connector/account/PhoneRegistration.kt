package com.padiem.connector.account

import com.padiem.connector.contract.Json
import com.padiem.connector.data.DeviceCredentialVault
import com.padiem.connector.data.LocalStateStore
import com.padiem.connector.enrollment.ConnectorEnrollmentClient
import com.padiem.connector.enrollment.ConnectorEnrollmentClient.ChallengeOutcome
import com.padiem.connector.enrollment.ConnectorEnrollmentClient.Outcome
import com.padiem.connector.enrollment.EnrollmentReceipt
import com.padiem.connector.enrollment.PairingProof
import com.padiem.connector.net.DeviceHttpResponse
import com.padiem.connector.net.DeviceProtocolException
import com.padiem.connector.net.HttpExchange
import com.padiem.connector.net.JsonClient

/**
 * #9758: registers THIS phone for the signed-in owner on the existing connector enrollment
 * contract — consent and challenge on the Android route with the owner's session, then the
 * redeem with the possession proof and no session. Only a verified, secret-free receipt makes
 * the phone "connected"; what is kept of it is opaque references, never a credential.
 *
 * [register] with `consentAccepted = false` sends nothing: the challenge client refuses before
 * any request. Disconnect forgets this phone's registration and device credential locally; the
 * server keeps its binding until an owner route for the phone exists.
 */
class PhoneRegistration(
    private val login: ChatLoginClient,
    private val http: HttpExchange,
    private val deviceId: () -> String,
    private val records: EnrollmentRecordStore,
    private val credentials: DeviceCredentialVault,
) {

    fun record(): EnrollmentRecord? = records.load()

    fun register(consentAccepted: Boolean): FlowResult {
        if (records.load() != null) return FlowResult(ConnectionNotice.CONNECTED)
        val session = login.session() ?: return FlowResult(ConnectionNotice.LOGIN_REQUIRED)
        val device = deviceId()
        val challenge = try {
            ConnectorEnrollmentClient(ChatJsonClient(http, session.requestHeaders()), device)
                .requestChallenge(consentAccepted)
        } catch (error: DeviceProtocolException) {
            return FlowResult(ConnectionNotice.REFUSED, REPLY_UNREADABLE)
        }
        val issued = when (challenge) {
            is ChallengeOutcome.Issued -> challenge
            ChallengeOutcome.NotConsented -> return FlowResult(ConnectionNotice.NOT_CONSENTED)
            is ChallengeOutcome.Offline -> return FlowResult(ConnectionNotice.OFFLINE)
            is ChallengeOutcome.Refused -> return challengeRefusal(challenge)
        }
        val proof = PairingProof.proofRef(issued.pairingCode, issued.challengeId, device)
        val redeemed = try {
            // The redeem is the device's possession proof: the owner's session does not ride on it.
            ConnectorEnrollmentClient(ChatJsonClient(http, emptyMap()), device).redeem(issued.challengeId, proof)
        } catch (error: DeviceProtocolException) {
            return FlowResult(ConnectionNotice.CONFIRMATION_FAILED, REPLY_UNREADABLE)
        }
        return when (redeemed) {
            is Outcome.Redeemed -> {
                records.save(redeemed.receipt)
                FlowResult(ConnectionNotice.CONNECTED)
            }
            is Outcome.Offline -> FlowResult(ConnectionNotice.OFFLINE)
            is Outcome.Refused -> confirmationRefusal(redeemed)
        }
    }

    fun disconnect(): FlowResult {
        records.clear()
        credentials.clear()
        return FlowResult(ConnectionNotice.DISCONNECTED_LOCAL_ONLY)
    }

    private fun challengeRefusal(refused: ChallengeOutcome.Refused): FlowResult {
        val notice = when {
            refused.status == 401 -> {
                login.forget()
                ConnectionNotice.SESSION_EXPIRED
            }
            refused.needsReconsent -> ConnectionNotice.CONSENT_VERSION_CHANGED
            refused.code == ORIGIN_REJECTED -> ConnectionNotice.ORIGIN_REJECTED
            refused.code in ALREADY_REGISTERED_CODES -> ConnectionNotice.ALREADY_REGISTERED
            refused.status == 400 -> ConnectionNotice.INVALID_REQUEST
            refused.status == 404 || refused.status == 405 -> ConnectionNotice.ROUTE_UNAVAILABLE
            refused.status == 503 -> ConnectionNotice.SERVER_UNAVAILABLE
            else -> ConnectionNotice.REFUSED
        }
        return FlowResult(notice, refused.code, refused.message)
    }

    private fun confirmationRefusal(refused: Outcome.Refused): FlowResult {
        val notice = when {
            refused.code in ALREADY_REGISTERED_CODES -> ConnectionNotice.ALREADY_REGISTERED
            refused.status == 404 || refused.status == 405 || refused.status == 503 ->
                ConnectionNotice.CONFIRMATION_UNAVAILABLE
            else -> ConnectionNotice.CONFIRMATION_FAILED
        }
        return FlowResult(notice, refused.code)
    }

    private companion object {
        const val REPLY_UNREADABLE = "reply_unreadable"
        const val ORIGIN_REJECTED = "origin_rejected"
        val ALREADY_REGISTERED_CODES = setOf(
            "enrollment_duplicate_device_denied",
            "enrollment_binding_revoked_denied",
        )
    }
}

/** Enrollment JSON over the Chat origin; [headers] carry the owner's session only where given. */
internal class ChatJsonClient(
    private val http: HttpExchange,
    private val headers: Map<String, String>,
) : JsonClient {
    override fun post(path: String, bodyJson: String): DeviceHttpResponse {
        val reply = http.send("POST", path, headers, bodyJson)
        return DeviceHttpResponse(reply.status, reply.body)
    }
}

/** The opaque, secret-free part of a verified enrollment receipt this phone keeps. */
data class EnrollmentRecord(
    val bindingRef: String,
    val deviceId: String,
    val consentId: String,
    val credentialGeneration: Long,
    val credentialExpiresAt: String,
)

/** One enrollment record in app-local state. Never a credential, never the session. */
class EnrollmentRecordStore(private val store: LocalStateStore) {

    fun load(): EnrollmentRecord? {
        val value = store.load()?.let(Json::parseObject) ?: return null
        return EnrollmentRecord(
            bindingRef = value["binding_ref"] as? String ?: return null,
            deviceId = value["device_id"] as? String ?: return null,
            consentId = value["consent_id"] as? String ?: return null,
            credentialGeneration = value["credential_generation"] as? Long ?: return null,
            credentialExpiresAt = value["credential_expires_at"] as? String ?: return null,
        )
    }

    fun save(receipt: EnrollmentReceipt) {
        store.save(
            Json.encode(
                linkedMapOf<String, Any?>(
                    "binding_ref" to receipt.bindingRef,
                    "device_id" to receipt.deviceId,
                    "consent_id" to receipt.consentId,
                    "credential_generation" to receipt.credentialGeneration,
                    "credential_expires_at" to receipt.credentialExpiresAt,
                ),
            ),
        )
    }

    fun clear() {
        store.clear()
    }
}
