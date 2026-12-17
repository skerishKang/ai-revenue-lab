package com.padiem.connector.account

import com.padiem.connector.contract.AndroidConnectorContract
import com.padiem.connector.contract.Json
import com.padiem.connector.data.DeviceCredentialVault
import com.padiem.connector.data.LocalStateStore
import com.padiem.connector.enrollment.ConnectorEnrollmentClient
import com.padiem.connector.enrollment.ConnectorEnrollmentClient.ChallengeOutcome
import com.padiem.connector.enrollment.ConnectorEnrollmentClient.Outcome
import com.padiem.connector.enrollment.EnrollmentReceipt
import com.padiem.connector.enrollment.PairingProof
import com.padiem.connector.net.DeviceHttpResponse
import com.padiem.connector.net.DeviceOfflineException
import com.padiem.connector.net.DeviceProtocolException
import com.padiem.connector.net.HttpExchange
import com.padiem.connector.net.JsonClient

/**
 * #9758: registers THIS phone for the signed-in owner on the existing connector enrollment
 * contract — consent and challenge on the Android route with the owner's session, then the
 * redeem with the possession proof and no session. The phone is "connected" only after the
 * redeem's one-time `device_credential_b64` (#10050) was saved in the protected credential vault
 * AND read back from it byte for byte, and the verified, secret-free receipt was recorded; the
 * record itself keeps opaque references only, never a credential.
 *
 * [register] with `consentAccepted = false` sends nothing: the challenge client refuses before
 * any request. [disconnect] asks the server, with this owner's session, to revoke the Broker
 * binding and withdraw the enrollment consent for this device; only a 200 answer lets the app
 * forget the local record and credential. A 401 keeps them and reports the expired session,
 * every other failure keeps them and reports a failed disconnect.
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
                if (!storeCredential(redeemed.deviceCredential)) {
                    FlowResult(ConnectionNotice.DEVICE_CREDENTIAL_UNSAVED)
                } else {
                    records.save(redeemed.receipt)
                    FlowResult(ConnectionNotice.CONNECTED)
                }
            }
            is Outcome.Offline -> FlowResult(ConnectionNotice.OFFLINE)
            is Outcome.Refused -> confirmationRefusal(redeemed)
        }
    }

    fun disconnect(): FlowResult {
        val session = login.session() ?: return FlowResult(ConnectionNotice.SESSION_EXPIRED)
        val device = deviceId()
        val body = Json.encode(linkedMapOf<String, Any?>("device_id" to device, "confirmed" to true))
        val reply = try {
            http.send(
                "POST",
                AndroidConnectorContract.ENROLLMENT_DISCONNECT_PATH,
                session.requestHeaders(),
                body,
            )
        } catch (error: DeviceOfflineException) {
            return FlowResult(ConnectionNotice.DISCONNECT_FAILED)
        } catch (error: DeviceProtocolException) {
            return FlowResult(ConnectionNotice.DISCONNECT_FAILED, REPLY_UNREADABLE)
        }
        val payload = Json.parseObject(reply.body)
        val code = (payload?.get("error") as? Map<*, *>)?.get("code") as? String
        if (reply.status == 401) {
            login.forget()
            return FlowResult(ConnectionNotice.SESSION_EXPIRED, code)
        }
        val disconnected = payload?.get("disconnected") as? Map<*, *>
        if (reply.status != 200 || payload?.get("ok") != true || disconnected?.get("device_id") != device) {
            val failure = code ?: if (reply.status == 200) REPLY_UNREADABLE else reply.status.toString()
            return FlowResult(ConnectionNotice.DISCONNECT_FAILED, failure)
        }
        records.clear()
        credentials.clear()
        return FlowResult(ConnectionNotice.DISCONNECTED)
    }

    /**
     * Saves the phone's credential into the protected vault, then reads it back through the
     * vault: only a byte-identical readback counts as stored. On any failure the vault is cleared
     * so a half-installed or stale value is never left behind, and the caller must not connect.
     */
    private fun storeCredential(credential: ByteArray): Boolean {
        if (credential.isEmpty()) return false
        val saved = credentials.saveAndConfirm(credential)
        val reopened = if (saved) credentials.read() else null
        if (reopened == null || !reopened.contentEquals(credential)) {
            credentials.clear()
            return false
        }
        return true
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
            refused.code == PAIRING_CHALLENGE_EXPIRED -> ConnectionNotice.CHALLENGE_EXPIRED
            refused.code == PAIRING_CHALLENGE_ALREADY_REDEEMED ->
                ConnectionNotice.CONFIRMATION_ALREADY_USED
            refused.code == INVALID_PAIRING_PROOF -> ConnectionNotice.PAIRING_PROOF_REFUSED
            refused.code == ENROLLMENT_CONSENT_WITHDRAWN -> ConnectionNotice.CONSENT_WITHDRAWN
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
        const val PAIRING_CHALLENGE_EXPIRED = "pairing_challenge_expired"
        const val PAIRING_CHALLENGE_ALREADY_REDEEMED = "pairing_challenge_already_redeemed"
        const val INVALID_PAIRING_PROOF = "invalid_pairing_proof"
        const val ENROLLMENT_CONSENT_WITHDRAWN = "enrollment_consent_withdrawn"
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
