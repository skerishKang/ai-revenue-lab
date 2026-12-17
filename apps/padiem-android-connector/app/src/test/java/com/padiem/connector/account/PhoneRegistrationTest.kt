package com.padiem.connector.account

import com.padiem.connector.contract.AndroidConnectorContract
import com.padiem.connector.contract.Json
import com.padiem.connector.data.DeviceIdentityStore
import com.padiem.connector.enrollment.ConnectorEnrollmentClient
import com.padiem.connector.net.HttpReply
import com.padiem.connector.support.ConfirmingVault
import com.padiem.connector.support.InMemoryChatSessionVault
import com.padiem.connector.support.InMemoryLocalStateStore
import com.padiem.connector.support.MockChatServer
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.Timeout

/**
 * #9758: sign-in → consent → challenge → server confirmation → connected. Nothing is sent before
 * the owner consents; the session rides only on the challenge; each refusal has its own notice;
 * disconnect forgets the phone locally and registration can run again.
 */
class PhoneRegistrationTest {

    @get:Rule
    val timeout: Timeout = Timeout.seconds(10)

    private class Fixture {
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
            credentials = credentials,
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
    fun `a refused session signs the phone out`() {
        val fixture = Fixture()
        fixture.signIn()
        fixture.server.sessionRevoked = true

        assertEquals(ConnectionNotice.SESSION_EXPIRED, fixture.registration.register(consentAccepted = true).notice)
        assertNull(fixture.vault.stored)
        assertNull(fixture.registration.record())
    }

    @Test
    fun `disconnecting forgets this phone and the phone can register again`() {
        val fixture = Fixture()
        fixture.signIn()
        fixture.registration.register(consentAccepted = true)

        assertEquals(FlowResult(ConnectionNotice.DISCONNECTED_LOCAL_ONLY), fixture.registration.disconnect())
        assertNull(fixture.registration.record())
        assertNull(fixture.credentials.read())

        assertEquals(FlowResult(ConnectionNotice.CONNECTED), fixture.registration.register(consentAccepted = true))
        val challenges = fixture.server.requests.filter { it.path == AndroidConnectorContract.ENROLLMENT_CHALLENGE_PATH }
        assertEquals(2, challenges.size)
        assertEquals(1, challenges.map { Json.parseObject(it.body!!)!!["device_id"] }.toSet().size)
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
}
