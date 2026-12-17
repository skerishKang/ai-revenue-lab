package com.padiem.connector.connector

import com.padiem.connector.contract.AndroidConnectorContract
import com.padiem.connector.enrollment.ConnectorEnrollmentClient
import com.padiem.connector.enrollment.ConnectorEnrollmentClient.ChallengeOutcome
import com.padiem.connector.support.MockBrokerSurface
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * #7732: the phone sends the server's Android consent version, and only after the owner accepted
 * the consent screen. The mock restates the server literal, so a client constant that drifts from
 * it is refused here; the Python contract test pins the same constant to the server's list.
 */
class EnrollmentConsentChallengeTest {

    @Test
    fun `an accepted consent sends the server's Android consent version and receives the challenge`() {
        val surface = MockBrokerSurface()

        val outcome = ConnectorEnrollmentClient(surface.enrollmentClient(), surface.deviceId)
            .requestChallenge(consentAccepted = true)

        val issued = outcome as ChallengeOutcome.Issued
        assertEquals("challenge.android.1", issued.challengeId)
        assertEquals(listOf(AndroidConnectorContract.ENROLLMENT_CHALLENGE_PATH), surface.calls)
        val body = surface.requestBodies.single()
        assertEquals(setOf("device_id", "confirmed", "confirmation_version"), body.keys)
        assertEquals(true, body["confirmed"])
        assertEquals("android-enrollment-consent-v1", body["confirmation_version"])
        assertEquals(surface.deviceId, body["device_id"])
    }

    @Test
    fun `without the owner's acceptance nothing is sent`() {
        val surface = MockBrokerSurface()

        val outcome = ConnectorEnrollmentClient(surface.enrollmentClient(), surface.deviceId)
            .requestChallenge(consentAccepted = false)

        assertEquals(ChallengeOutcome.NotConsented, outcome)
        assertTrue(surface.calls.isEmpty())
    }

    @Test
    fun `a consent version the server no longer takes asks for re-consent with the server's guidance`() {
        val surface = MockBrokerSurface()
        surface.acceptedConsentVersion = "android-enrollment-consent-v2"

        val outcome = ConnectorEnrollmentClient(surface.enrollmentClient(), surface.deviceId)
            .requestChallenge(consentAccepted = true)

        val refused = outcome as ChallengeOutcome.Refused
        assertEquals(403, refused.status)
        assertEquals("connector_enrollment_explicit_consent_required", refused.code)
        assertTrue(refused.needsReconsent)
        assertTrue(refused.message.orEmpty().contains("업데이트"))
    }

    @Test
    fun `a malformed refusal is not mistaken for a re-consent request`() {
        val refused = ChallengeOutcome.Refused(400, "connector_enrollment_invalid_request", null)
        assertFalse(refused.needsReconsent)
    }
}
