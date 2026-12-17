package com.padiem.connector.account

import com.padiem.connector.contract.AndroidConnectorContract
import com.padiem.connector.contract.Json
import com.padiem.connector.data.DeviceCredentialVault
import com.padiem.connector.data.DeviceIdentityStore
import com.padiem.connector.enrollment.ConnectorEnrollmentClient
import com.padiem.connector.net.HttpReply
import com.padiem.connector.support.ConfirmingVault
import com.padiem.connector.support.InMemoryChatSessionVault
import com.padiem.connector.support.InMemoryLocalStateStore
import com.padiem.connector.support.MockChatServer
import java.io.ByteArrayOutputStream
import java.io.PrintStream
import java.util.Base64
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.Timeout

/**
 * #9758/#10050: sign-in → consent → challenge → server confirmation → credential stored and
 * read back → connected. Nothing is sent before the owner consents; the session rides only on the
 * challenge; each refusal has its own notice; disconnect clears the phone only on a server 200,
 * and registration can run again afterwards.
 */
class PhoneRegistrationTest {

    @get:Rule
    val timeout: Timeout = Timeout.seconds(10)

    private class Fixture(credentialVault: DeviceCredentialVault? = null) {
        var now = 1_800_000_000L
        val server = MockChatServer()
        val vault = InMemoryChatSessionVault()
        val login = ChatLoginClient(server, vault) { now }
        val identityState = InMemoryLocalStateStore()
        val recordState = InMemoryLocalStateStore()
        val credentials = ConfirmingVault(credential = "earlier-device-credential".toByteArray())
        val identities = DeviceIdentityStore(identityState) { length -> "a1b2c3d4e5f6".repeat(4).substring(0, length) }
        val registration = PhoneRegistration(
            login = login,
            http = server,
            deviceId = identities::deviceId,
            records = EnrollmentRecordStore(recordState),
            credentials = credentialVault ?: credentials,
        )

        init {
            server.broker.deviceId = identities.deviceId()
        }

        fun signIn() {
            val pending = (login.start() as LoginStep.Started).pending
            server.handoffStatus = "ready"
            login.poll(pending) as LoginStep.SignedIn
            server.requests.clear()
        }
    }

    @Test
    fun `signed out, registering asks for sign-in and sends nothing`() {
        val fixture = Fixture()

        assertEquals(FlowResult(ConnectionNotice.LOGIN_REQUIRED), fixture.registration.register(consentAccepted = true))
        assertTrue(fixture.server.requests.isEmpty())
    }

    @Test
    fun `without the owner's consent nothing leaves the phone`() {
        val fixture = Fixture()
        fixture.signIn()

        assertEquals(FlowResult(ConnectionNotice.NOT_CONSENTED), fixture.registration.register(consentAccepted = false))
        assertTrue(fixture.server.requests.isEmpty())
        assertTrue(fixture.server.broker.calls.isEmpty())
        assertNull(fixture.registration.record())
    }

    @Test
    fun `an accepted consent registers with the session on the challenge only`() {
        val fixture = Fixture()
        fixture.signIn()

        assertEquals(FlowResult(ConnectionNotice.CONNECTED), fixture.registration.register(consentAccepted = true))

        val (challenge, redeem) = fixture.server.requests
        assertEquals(AndroidConnectorContract.ENROLLMENT_CHALLENGE_PATH, challenge.path)
        assertEquals(fixture.server.sessionCookie(), challenge.headers["Cookie"])
        assertEquals(AndroidConnectorContract.CHAT_ORIGIN, challenge.headers["Origin"])
        val body = Json.parseObject(challenge.body!!)!!
        assertEquals(AndroidConnectorContract.ENROLLMENT_CONSENT_VERSION, body["confirmation_version"])
        assertEquals(fixture.identities.deviceId(), body["device_id"])
        assertEquals(ConnectorEnrollmentClient.REDEEM_PATH, redeem.path)
        assertFalse("the redeem is the device's proof, not the owner's session", redeem.headers.containsKey("Cookie"))
        val record = fixture.registration.record()!!
        assertEquals("binding.android.1", record.bindingRef)
        assertEquals(fixture.identities.deviceId(), record.deviceId)
        assertEquals(1, fixture.credentials.saves)
        assertTrue("the credential is read back before the phone is connected", fixture.credentials.reads >= 1)
        assertTrue(fixture.credentials.read()!!.contentEquals(fixture.server.broker.credentialBytes()))
    }

    @Test
    fun `a vault that cannot confirm the save never marks the phone connected`() {
        val fixture = Fixture()
        fixture.signIn()
        fixture.credentials.confirmReadback = false

        assertEquals(
            FlowResult(ConnectionNotice.DEVICE_CREDENTIAL_UNSAVED),
            fixture.registration.register(consentAccepted = true),
        )

        assertEquals(1, fixture.credentials.saves)
        assertNull("no enrollment record is kept", fixture.registration.record())
        assertNull("a failed save leaves no credential", fixture.credentials.read())
        assertNull(fixture.recordState.load())
    }

    @Test
    fun `a readback that differs from the saved bytes never marks the phone connected`() {
        val divergent = DivergentVault()
        val fixture = Fixture(divergent)
        fixture.signIn()

        assertEquals(
            FlowResult(ConnectionNotice.DEVICE_CREDENTIAL_UNSAVED),
            fixture.registration.register(consentAccepted = true),
        )

        assertTrue("the unconfirmed value is cleared", divergent.cleared)
        assertNull(divergent.read())
        assertNull(fixture.registration.record())
    }

    @Test
    fun `a redeem answer without the device credential never marks the phone connected`() {
        val fixture = Fixture()
        fixture.signIn()
        fixture.server.broker.deviceCredentialB64 = null

        val outcome = fixture.registration.register(consentAccepted = true)

        assertEquals(ConnectionNotice.CONFIRMATION_FAILED, outcome.notice)
        assertEquals("device_credential_missing", outcome.code)
        assertNull(fixture.registration.record())
        assertEquals(0, fixture.credentials.saves)
    }

    @Test
    fun `each registration failure has its own notice and leaves the phone unregistered`() {
        val version = failure { it.server.broker.acceptedConsentVersion = "android-enrollment-consent-v2" }
        assertEquals(ConnectionNotice.CONSENT_VERSION_CHANGED, version.notice)
        assertEquals(AndroidConnectorContract.ENROLLMENT_CONSENT_REQUIRED, version.code)
        assertTrue(version.serverMessage.orEmpty().contains("업데이트"))

        assertEquals(
            ConnectionNotice.INVALID_REQUEST,
            failure { it.server.challengeReply = refusal(400, "connector_enrollment_invalid_request") }.notice,
        )
        assertEquals(ConnectionNotice.OFFLINE, failure { it.server.offline = true }.notice)
        assertEquals(ConnectionNotice.ORIGIN_REJECTED, failure { it.server.challengeReply = refusal(403, "origin_rejected") }.notice)
        assertEquals(ConnectionNotice.ROUTE_UNAVAILABLE, failure { it.server.challengeReply = HttpReply(405, "Method Not Allowed") }.notice)
        assertEquals(
            ConnectionNotice.SERVER_UNAVAILABLE,
            failure { it.server.challengeReply = refusal(503, "enrollment_server_dependency_unavailable") }.notice,
        )
        assertEquals(
            ConnectionNotice.CONFIRMATION_UNAVAILABLE,
            failure { it.server.redeemReply = HttpReply(405, "Method Not Allowed") }.notice,
        )
        val gateway = failure { it.server.broker.enrollmentGatewayTrusts = false }
        assertEquals(ConnectionNotice.CONFIRMATION_FAILED, gateway.notice)
        assertEquals("connector_enrollment_device_gateway_denied", gateway.code)
        assertEquals(
            ConnectionNotice.ALREADY_REGISTERED,
            failure { it.server.redeemReply = refusal(409, "enrollment_duplicate_device_denied") }.notice,
        )
    }

    @Test
    fun `the new redeem refusal codes each have their own notice`() {
        val expired = failure { it.server.redeemReply = refusal(409, "pairing_challenge_expired") }
        assertEquals(ConnectionNotice.CHALLENGE_EXPIRED, expired.notice)
        assertEquals("pairing_challenge_expired", expired.code)

        val used = failure { it.server.redeemReply = refusal(409, "pairing_challenge_already_redeemed") }
        assertEquals(ConnectionNotice.CONFIRMATION_ALREADY_USED, used.notice)
        assertEquals("pairing_challenge_already_redeemed", used.code)

        val proof = failure { it.server.redeemReply = refusal(409, "invalid_pairing_proof") }
        assertEquals(ConnectionNotice.PAIRING_PROOF_REFUSED, proof.notice)
        assertEquals("invalid_pairing_proof", proof.code)

        val withdrawn = failure { it.server.redeemReply = refusal(503, "enrollment_consent_withdrawn") }
        assertEquals(ConnectionNotice.CONSENT_WITHDRAWN, withdrawn.notice)
        assertEquals("enrollment_consent_withdrawn", withdrawn.code)
    }

    @Test
    fun `a refused session signs the phone out`() {
        val fixture = Fixture()
        fixture.signIn()
        fixture.server.sessionRevoked = true

        assertEquals(ConnectionNotice.SESSION_EXPIRED, fixture.registration.register(consentAccepted = true).notice)
        assertNull(fixture.vault.stored)
        assertNull(fixture.registration.record())
    }

    @Test
    fun `disconnecting asks the server with the owner session and clears the phone only on 200`() {
        val fixture = Fixture()
        fixture.signIn()
        fixture.registration.register(consentAccepted = true)
        fixture.server.requests.clear()

        assertEquals(FlowResult(ConnectionNotice.DISCONNECTED), fixture.registration.disconnect())

        val sent = fixture.server.requests.single()
        assertEquals("POST", sent.method)
        assertEquals(AndroidConnectorContract.ENROLLMENT_DISCONNECT_PATH, sent.path)
        assertEquals(fixture.server.sessionCookie(), sent.headers["Cookie"])
        assertEquals(AndroidConnectorContract.CHAT_ORIGIN, sent.headers["Origin"])
        val body = Json.parseObject(sent.body!!)!!
        assertEquals(setOf("device_id", "confirmed"), body.keys)
        assertEquals(fixture.identities.deviceId(), body["device_id"])
        assertEquals(true, body["confirmed"])
        assertEquals(listOf(fixture.identities.deviceId()), fixture.server.broker.disconnectCalls)
        assertTrue(fixture.server.broker.bindingRevoked)
        assertTrue(fixture.server.broker.consentWithdrawn)
        assertNull(fixture.registration.record())
        assertNull(fixture.credentials.read())
    }

    @Test
    fun `a failed disconnect keeps the record and credential`() {
        val cases = listOf(
            Triple(refusal(401, "canonical_session_required"), ConnectionNotice.SESSION_EXPIRED, "canonical_session_required"),
            Triple(HttpReply(500, "server error"), ConnectionNotice.DISCONNECT_FAILED, "500"),
            Triple(refusal(403, "enrollment_consent_withdrawn"), ConnectionNotice.DISCONNECT_FAILED, "enrollment_consent_withdrawn"),
            Triple(HttpReply(200, Json.encode(mapOf("ok" to false))), ConnectionNotice.DISCONNECT_FAILED, "reply_unreadable"),
        )
        for ((reply, notice, code) in cases) {
            val fixture = Fixture()
            fixture.signIn()
            fixture.registration.register(consentAccepted = true)
            val stored = fixture.credentials.read()!!
            fixture.server.disconnectReply = reply

            val outcome = fixture.registration.disconnect()

            assertEquals("status ${reply.status}", notice, outcome.notice)
            assertEquals(code, outcome.code)
            assertEquals(
                "a failed disconnect keeps the record",
                fixture.identities.deviceId(),
                fixture.registration.record()?.deviceId,
            )
            assertTrue(
                "a failed disconnect keeps the credential",
                fixture.credentials.read()!!.contentEquals(stored),
            )
            assertFalse(fixture.server.broker.bindingRevoked)
            if (reply.status == 401) {
                assertNull("an expired session is forgotten", fixture.vault.stored)
            } else {
                assertNotNull("any other failure keeps the session", fixture.vault.stored)
            }
        }
    }

    @Test
    fun `a disconnect with no session or no network keeps the phone and sends nothing or fails cleanly`() {
        val signedOut = Fixture()
        assertEquals(FlowResult(ConnectionNotice.SESSION_EXPIRED), signedOut.registration.disconnect())
        assertTrue(signedOut.server.requests.isEmpty())

        val offline = Fixture()
        offline.signIn()
        offline.registration.register(consentAccepted = true)
        val stored = offline.credentials.read()!!
        offline.server.offline = true

        val outcome = offline.registration.disconnect()

        assertEquals(ConnectionNotice.DISCONNECT_FAILED, outcome.notice)
        assertNull(outcome.code)
        assertNotNull(offline.registration.record())
        assertTrue(offline.credentials.read()!!.contentEquals(stored))
    }

    @Test
    fun `after a server disconnect the phone can register again`() {
        val fixture = Fixture()
        fixture.signIn()
        fixture.registration.register(consentAccepted = true)
        assertEquals(FlowResult(ConnectionNotice.DISCONNECTED), fixture.registration.disconnect())

        assertEquals(FlowResult(ConnectionNotice.CONNECTED), fixture.registration.register(consentAccepted = true))
        val challenges = fixture.server.requests.filter { it.path == AndroidConnectorContract.ENROLLMENT_CHALLENGE_PATH }
        assertEquals(2, challenges.size)
        assertEquals(1, challenges.map { Json.parseObject(it.body!!)!!["device_id"] }.toSet().size)
        assertNotNull(fixture.registration.record())
        assertTrue(fixture.credentials.read()!!.contentEquals(fixture.server.broker.credentialBytes()))
    }

    @Test
    fun `the device credential never appears in logs, outcomes or general state`() {
        val fixture = Fixture()
        fixture.signIn()
        val printed = ByteArrayOutputStream()
        val previousOut = System.out
        val previousErr = System.err
        System.setOut(PrintStream(printed, true))
        System.setErr(PrintStream(printed, true))
        val outcome = try {
            fixture.registration.register(consentAccepted = true)
        } finally {
            System.setOut(previousOut)
            System.setErr(previousErr)
        }
        assertEquals(FlowResult(ConnectionNotice.CONNECTED), outcome)

        val secret = fixture.server.broker.credentialBytes()
        val observed = listOf(
            String(printed.toByteArray(), Charsets.UTF_8),
            outcome.toString(),
            fixture.identityState.load().orEmpty(),
            fixture.recordState.load().orEmpty(),
        ).joinToString("\n")
        val exposed = listOf(
            String(secret, Charsets.UTF_8),
            Base64.getEncoder().encodeToString(secret),
            secret.joinToString("") { "%02x".format(it) },
        )
        for (value in exposed) {
            assertFalse("the credential must not leak: $value", observed.contains(value))
        }
        assertTrue("the vault alone holds it", fixture.credentials.read()!!.contentEquals(secret))
    }

    @Test
    fun `no session, claim secret or pairing code lands in the general stores`() {
        val fixture = Fixture()
        fixture.signIn()
        fixture.registration.register(consentAccepted = true)

        val general = listOf(fixture.identityState.load(), fixture.recordState.load()).joinToString("\n")
        val secrets = listOf(fixture.server.sessionToken, fixture.server.claimSecret, "0123456789abcdef0123456789abcdef")
        for (secret in secrets) {
            assertFalse(general.contains(secret))
        }
        assertEquals(fixture.server.sessionToken, fixture.vault.stored?.token)
    }

    private fun failure(arrange: (Fixture) -> Unit): FlowResult {
        val fixture = Fixture()
        fixture.signIn()
        arrange(fixture)
        val result = fixture.registration.register(consentAccepted = true)
        assertNull("a failed registration keeps no record", fixture.registration.record())
        return result
    }

    private fun refusal(status: Int, code: String) =
        HttpReply(status, Json.encode(mapOf("ok" to false, "error" to mapOf("code" to code))))

    /** A vault whose save reports success but whose readback differs from what was saved. */
    private class DivergentVault : DeviceCredentialVault {
        private var stored: ByteArray? = null
        var cleared = false

        override fun saveAndConfirm(credential: ByteArray): Boolean {
            stored = credential.reversedArray()
            return true
        }

        override fun read(): ByteArray? = stored?.copyOf()

        override fun clear(): Boolean {
            cleared = true
            stored = null
            return true
        }
    }
}
