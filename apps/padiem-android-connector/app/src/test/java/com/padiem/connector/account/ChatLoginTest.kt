package com.padiem.connector.account

import com.padiem.connector.contract.AndroidConnectorContract
import com.padiem.connector.net.HttpReply
import com.padiem.connector.support.InMemoryChatSessionVault
import com.padiem.connector.support.MockChatServer
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.Timeout

/**
 * #9758: Chat sign-in over the existing Android handoff. The app never holds a password; the
 * claim secret stays in memory; the session lands only in the vault; each failure the server can
 * give has its own notice.
 */
class ChatLoginTest {

    @get:Rule
    val timeout: Timeout = Timeout.seconds(10)

    private var now = 1_800_000_000L
    private val server = MockChatServer()
    private val vault = InMemoryChatSessionVault()
    private val login = ChatLoginClient(server, vault) { now }

    private fun started(client: ChatLoginClient = login): PendingLogin =
        (client.start() as LoginStep.Started).pending

    @Test
    fun `starting shows the code and the browser address and stores nothing`() {
        val pending = started()

        assertEquals(server.userCode, pending.userCode)
        assertTrue(pending.authorizationUrl.startsWith("https://"))
        assertNull(vault.stored)
        val create = server.requests.single()
        assertEquals("POST", create.method)
        assertEquals(AndroidConnectorContract.LOGIN_HANDOFF_PATH, create.path)
        assertFalse(create.headers.containsKey("Cookie"))
        assertFalse(pending.toString().contains(server.claimSecret))
    }

    @Test
    fun `until the browser confirms the code the app waits and never claims`() {
        val pending = started()

        for (status in listOf("awaiting_login", "awaiting_confirmation")) {
            server.handoffStatus = status
            assertEquals(LoginStep.Waiting(pending), login.poll(pending))
        }

        assertTrue(server.requests.none { it.path.endsWith("/claim") })
        assertEquals(server.claimSecret, server.requests.last().headers[AndroidConnectorContract.LOGIN_HANDOFF_SECRET_HEADER])
        assertNull(vault.stored)
        assertNull(login.session())
    }

    @Test
    fun `a confirmed sign-in is claimed once and the session goes only into the vault`() {
        val pending = started()
        server.handoffStatus = "ready"

        val step = login.poll(pending) as LoginStep.SignedIn

        assertEquals("owner@example.test", step.account?.email)
        assertEquals(1, server.requests.count { it.path.endsWith("/claim") })
        val stored = vault.stored!!
        assertEquals(server.sessionToken, stored.token)
        assertEquals(now + server.sessionMaxAge, stored.expiresAtEpochSeconds)
        assertFalse(stored.toString().contains(server.sessionToken))
        assertNotNull(login.session())
        val confirm = server.requests.last()
        assertEquals(AndroidConnectorContract.AUTH_STATUS_PATH, confirm.path)
        assertEquals(server.sessionCookie(), confirm.headers["Cookie"])
    }

    @Test
    fun `each sign-in failure has its own notice and keeps no session`() {
        assertEquals(ConnectionNotice.LOGIN_EXPIRED, failure { server, _ -> server.handoffStatus = "expired" }.notice)
        assertEquals(ConnectionNotice.LOGIN_EXPIRED, failure { server, _ -> server.handoffStatus = "cancelled" }.notice)
        assertEquals(ConnectionNotice.LOGIN_ALREADY_USED, failure { server, _ -> server.handoffStatus = "claimed" }.notice)
        assertEquals(ConnectionNotice.LOGIN_NOT_FOUND, failure { server, _ -> server.handoffNotFound = true }.notice)
        assertEquals(
            ConnectionNotice.LOGIN_EXPIRED,
            failure { server, _ ->
                server.handoffStatus = "ready"
                server.claimReply = HttpReply(410, """{"error":{"code":"android_handoff_expired","message":"m"}}""")
            }.notice,
        )
        assertEquals(
            ConnectionNotice.LOGIN_NOT_ACCEPTED,
            failure { server, _ ->
                server.handoffStatus = "ready"
                server.claimReply = HttpReply(200, """{"authenticated":true}""")
            }.notice,
        )
        assertEquals(
            ConnectionNotice.LOGIN_NOT_ACCEPTED,
            failure { server, _ ->
                server.handoffStatus = "ready"
                server.authenticated = false
            }.notice,
        )
        assertEquals(
            ConnectionNotice.SECURE_STORE_FAILED,
            failure { server, vault ->
                server.handoffStatus = "ready"
                vault.failSave = true
            }.notice,
        )
    }

    @Test
    fun `a network failure keeps the sign-in waiting, and a lapsed one is refused without a request`() {
        server.offline = true
        assertEquals(LoginStep.Failed(FlowResult(ConnectionNotice.OFFLINE)), login.start())
        server.offline = false
        val pending = started()

        server.offline = true
        assertEquals(LoginStep.Waiting(pending, ConnectionNotice.OFFLINE), login.poll(pending))

        server.offline = false
        now = pending.expiresAtEpochSeconds
        val before = server.requests.size
        assertEquals(LoginStep.Failed(FlowResult(ConnectionNotice.LOGIN_EXPIRED)), login.poll(pending))
        assertEquals(before, server.requests.size)
    }

    @Test
    fun `a lapsed stored session counts as signed out and is forgotten`() {
        vault.stored = ChatSession("v1.lapsed.token", now - 1)

        assertNull(login.session())
        assertNull(vault.stored)
        assertEquals(AccountCheck.SignedOut, login.check())
    }

    @Test
    fun `signing out revokes the session on the server and forgets it even when offline`() {
        val pending = started()
        server.handoffStatus = "ready"
        login.poll(pending) as LoginStep.SignedIn

        assertEquals(FlowResult(ConnectionNotice.SIGNED_OUT), login.signOut())
        val logout = server.requests.last()
        assertEquals(AndroidConnectorContract.LOGOUT_PATH, logout.path)
        assertEquals(server.sessionCookie(), logout.headers["Cookie"])
        assertEquals(AndroidConnectorContract.CHAT_ORIGIN, logout.headers["Origin"])
        assertTrue(server.sessionRevoked)
        assertNull(vault.stored)

        vault.stored = ChatSession(server.sessionToken, null)
        server.offline = true
        assertEquals(FlowResult(ConnectionNotice.SIGNED_OUT_LOCAL_ONLY), login.signOut())
        assertNull(vault.stored)
    }

    @Test
    fun `only the padiem_session cookie becomes a session`() {
        val session = ChatSession.fromSetCookies(
            listOf("other=1; Path=/", "padiem_session=v1.a.b; HttpOnly; max-age=60; Path=/"),
            now,
        )!!
        assertEquals("v1.a.b", session.token)
        assertEquals(now + 60, session.expiresAtEpochSeconds)
        assertNull(ChatSession.fromSetCookies(listOf("padiem_session=\"\"; Max-Age=0; Path=/"), now))
        assertNull(ChatSession.fromSetCookies(listOf("padiem_session=v1.a.b; Max-Age=0"), now))
        assertNull(ChatSession.fromSetCookies(listOf("padiem_session=has space"), now))
        assertNull(ChatSession.fromSetCookies(listOf("padiem_sessionx=v1.a.b"), now))
        assertNull(ChatSession.fromSetCookies(emptyList(), now))
        assertNull(ChatSession.fromSetCookies(listOf("padiem_session=v1.a.b"), now)!!.expiresAtEpochSeconds)
        assertEquals("v1.a.b", ChatSession.decode(session.encode())?.token)
    }

    @Test
    fun `cookie parsing keeps an equals sign inside the value and skips a cookie without one`() {
        val session = ChatSession.fromSetCookies(
            listOf("padiem_session=v1.a=b=c; Max-Age=60; Path=/"),
            now,
        )!!
        assertEquals("v1.a=b=c", session.token)
        assertEquals(now + 60, session.expiresAtEpochSeconds)
        assertNull(ChatSession.fromSetCookies(listOf("padiem_session; Path=/"), now))
        assertNull(ChatSession.fromSetCookies(listOf("padiem_session=v1.a.b; Max-Age; Path=/"), now)!!.expiresAtEpochSeconds)
        assertNull(ChatSession.fromSetCookies(listOf("padiem_session=v1.a.b; Max-Age=60=1"), now))
    }

    private fun failure(arrange: (MockChatServer, InMemoryChatSessionVault) -> Unit): FlowResult {
        val server = MockChatServer()
        val vault = InMemoryChatSessionVault()
        val client = ChatLoginClient(server, vault) { now }
        val pending = started(client)
        arrange(server, vault)
        val step = client.poll(pending)
        assertNull("a failed sign-in keeps no session", vault.stored)
        return (step as LoginStep.Failed).result
    }
}
