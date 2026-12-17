package com.padiem.connector.account

import android.app.Activity
import android.app.AlertDialog
import android.content.ActivityNotFoundException
import android.content.Intent
import android.content.res.ColorStateList
import android.net.Uri
import android.os.Handler
import android.view.View
import com.padiem.connector.R
import com.padiem.connector.contract.AndroidConnectorContract
import com.padiem.connector.data.DeviceIdentityStore
import com.padiem.connector.data.KeystoreDeviceCredentialVault
import com.padiem.connector.data.PreferencesLocalStateStore
import com.padiem.connector.databinding.ActivityMainBinding
import com.padiem.connector.enrollment.EnrollmentConsentDialog
import com.padiem.connector.net.HttpsClient
import java.time.Duration
import java.util.concurrent.ExecutorService
import java.util.concurrent.Executors

/**
 * #9758: the "서버 연결 상태" card — Chat sign-in, the consent screen, registration of this phone,
 * disconnect and sign-out. Network work runs on its own single thread; results come back on the
 * main thread. The session lives only in [KeystoreChatSessionVault]; what the shared preferences
 * hold is the device handle and the opaque enrollment record.
 */
class ConnectionPanel(
    private val activity: Activity,
    private val binding: ActivityMainBinding,
    private val handler: Handler,
) {

    private val worker: ExecutorService = Executors.newSingleThreadExecutor()
    private val http = HttpsClient(AndroidConnectorContract.CHAT_ORIGIN)
    private val login = ChatLoginClient(http, KeystoreChatSessionVault(activity))
    private val identities = DeviceIdentityStore(PreferencesLocalStateStore(activity, KEY_IDENTITY, PREFERENCES))
    private val registration = PhoneRegistration(
        login = login,
        http = http,
        deviceId = identities::deviceId,
        records = EnrollmentRecordStore(PreferencesLocalStateStore(activity, KEY_ENROLLMENT, PREFERENCES)),
        credentials = KeystoreDeviceCredentialVault(activity),
    )

    private var signedIn = false
    private var account: AccountSummary? = null
    private var record: EnrollmentRecord? = null
    private var pending: PendingLogin? = null
    private var result: FlowResult? = null
    private var busy = false
    private var resumed = false
    private var destroyed = false
    private var pollScheduled = false
    private val pollTask = Runnable {
        pollScheduled = false
        pollLogin()
    }

    fun start() {
        binding.connectionPrimaryButton.setOnClickListener { onPrimary() }
        binding.connectionSecondaryButton.setOnClickListener { onSecondary() }
        render()
        background({ login.check() to registration.record() }) { (check, stored) ->
            record = stored
            when (check) {
                AccountCheck.SignedOut -> signedIn = false
                AccountCheck.Expired -> {
                    signedIn = false
                    result = FlowResult(ConnectionNotice.SESSION_EXPIRED)
                }
                is AccountCheck.SignedIn -> {
                    signedIn = true
                    account = check.account
                }
            }
        }
    }

    fun onResume() {
        resumed = true
        if (pending != null) {
            handler.removeCallbacks(pollTask)
            pollScheduled = false
            pollLogin()
        }
    }

    fun onPause() {
        resumed = false
        handler.removeCallbacks(pollTask)
        pollScheduled = false
    }

    fun onDestroy() {
        destroyed = true
        pending = null
        handler.removeCallbacks(pollTask)
        worker.shutdownNow()
    }

    private fun onPrimary() {
        if (busy) return
        val waiting = pending
        when {
            waiting != null -> openBrowser(waiting.authorizationUrl)
            record != null && signedIn -> confirmDisconnect()
            signedIn -> EnrollmentConsentDialog.show(
                activity,
                onAccepted = { register(consentAccepted = true) },
                onCancelled = { register(consentAccepted = false) },
            )
            else -> startLogin()
        }
    }

    private fun onSecondary() {
        if (busy) return
        when {
            pending != null -> {
                pending = null
                handler.removeCallbacks(pollTask)
                pollScheduled = false
                result = null
                render()
            }
            signedIn -> background({ login.signOut() }) { outcome ->
                result = outcome
                signedIn = false
                account = null
            }
        }
    }

    private fun startLogin() {
        background({ login.start() }) { step ->
            when (step) {
                is LoginStep.Started -> {
                    pending = step.pending
                    result = FlowResult(ConnectionNotice.LOGIN_WAITING)
                    openBrowser(step.pending.authorizationUrl)
                    schedulePoll()
                }
                is LoginStep.Failed -> result = step.result
                is LoginStep.Waiting, is LoginStep.SignedIn -> Unit
            }
        }
    }

    private fun pollLogin() {
        val current = pending ?: return
        background({ login.poll(current) }, quiet = true) { step ->
            if (pending !== current) return@background
            when (step) {
                is LoginStep.Waiting -> {
                    result = FlowResult(step.transient ?: ConnectionNotice.LOGIN_WAITING)
                    schedulePoll()
                }
                is LoginStep.SignedIn -> {
                    pending = null
                    signedIn = true
                    account = step.account
                    result = FlowResult(ConnectionNotice.SIGNED_IN)
                }
                is LoginStep.Failed -> {
                    pending = null
                    result = step.result
                }
                is LoginStep.Started -> Unit
            }
        }
    }

    private fun schedulePoll() {
        if (pending == null || !resumed || pollScheduled || destroyed) return
        pollScheduled = true
        handler.postDelayed(pollTask, POLL_DELAY.toMillis())
    }

    private fun register(consentAccepted: Boolean) {
        background({ registration.register(consentAccepted) to registration.record() }) { (outcome, stored) ->
            result = outcome
            record = stored
            if (outcome.notice == ConnectionNotice.SESSION_EXPIRED || outcome.notice == ConnectionNotice.LOGIN_REQUIRED) {
                signedIn = false
                account = null
            }
        }
    }

    private fun confirmDisconnect() {
        AlertDialog.Builder(activity)
            .setTitle(R.string.connection_disconnect_title)
            .setMessage(R.string.connection_disconnect_body)
            .setPositiveButton(R.string.connection_disconnect_confirm) { _, _ ->
                background({ registration.disconnect() to registration.record() }) { (outcome, stored) ->
                    result = outcome
                    record = stored
                    if (outcome.notice == ConnectionNotice.SESSION_EXPIRED ||
                        outcome.notice == ConnectionNotice.LOGIN_REQUIRED
                    ) {
                        signedIn = false
                        account = null
                    }
                }
            }
            .setNegativeButton(R.string.connection_dialog_cancel, null)
            .show()
    }

    private fun openBrowser(url: String) {
        val intent = Intent(Intent.ACTION_VIEW, Uri.parse(url)).addCategory(Intent.CATEGORY_BROWSABLE)
        try {
            activity.startActivity(intent)
        } catch (error: ActivityNotFoundException) {
            result = FlowResult(ConnectionNotice.BROWSER_UNAVAILABLE)
            render()
        }
    }

    private fun <T> background(work: () -> T, quiet: Boolean = false, done: (T) -> Unit) {
        if (destroyed) return
        if (!quiet) {
            busy = true
            render()
        }
        worker.execute {
            val outcome = runCatching(work)
            handler.post {
                if (destroyed) return@post
                if (!quiet) busy = false
                outcome.fold(done) { result = FlowResult(ConnectionNotice.REFUSED, "app_error") }
                render()
            }
        }
    }

    private fun render() {
        if (destroyed) return
        val stored = record
        val waiting = pending
        val state = when {
            stored != null -> CardState(R.string.connection_badge_connected, R.string.connection_status_connected, R.color.green, R.drawable.bg_badge_green)
            waiting != null -> CardState(R.string.connection_badge_login, R.string.connection_status_login, R.color.amber, R.drawable.bg_badge_pending)
            signedIn -> CardState(R.string.connection_badge_signed_in, R.string.connection_status_signed_in, R.color.accent, R.drawable.bg_badge_txt)
            else -> CardState(R.string.connection_badge_signed_out, R.string.server_status_not_connected, R.color.amber, R.drawable.bg_badge_pending)
        }
        binding.connectionBadge.setText(state.badge)
        binding.connectionBadge.setTextColor(color(state.color))
        binding.connectionBadge.setBackgroundResource(state.badgeBackground)
        binding.connectionStatus.setText(state.status)
        binding.connectionStatus.setTextColor(color(state.color))
        binding.connectionDot.backgroundTintList = ColorStateList.valueOf(color(state.color))
        binding.connectionProgress.visibility = if (busy) View.VISIBLE else View.GONE

        val details = buildList {
            if (signedIn) {
                val name = account?.email ?: account?.name
                add(if (name != null) activity.getString(R.string.connection_account, name) else activity.getString(R.string.connection_account_unconfirmed))
            }
            if (stored != null) add(activity.getString(R.string.connection_device, stored.deviceId))
        }
        binding.connectionAccount.visibility = if (details.isEmpty()) View.GONE else View.VISIBLE
        binding.connectionAccount.text = details.joinToString("\n")

        binding.connectionCode.visibility = if (waiting != null) View.VISIBLE else View.GONE
        binding.connectionCode.text = waiting?.userCode.orEmpty()

        val shown = result
        binding.connectionNote.text = if (shown != null) message(shown) else activity.getString(R.string.server_status_note)
        binding.connectionNote.setTextColor(color(if (shown?.notice?.isProblem == true) R.color.red else R.color.text_secondary))

        binding.connectionPrimaryButton.setText(
            when {
                waiting != null -> R.string.connection_reopen_browser
                stored != null && signedIn -> R.string.connection_disconnect_button
                signedIn -> R.string.connection_register_button
                else -> R.string.connection_login_button
            },
        )
        binding.connectionPrimaryButton.isEnabled = !busy
        val secondary = when {
            waiting != null -> R.string.connection_cancel_login
            signedIn -> R.string.connection_logout_button
            else -> null
        }
        binding.connectionSecondaryButton.visibility = if (secondary == null) View.GONE else View.VISIBLE
        if (secondary != null) binding.connectionSecondaryButton.setText(secondary)
        binding.connectionSecondaryButton.isEnabled = !busy
    }

    private fun message(shown: FlowResult): String {
        val serverWording = shown.serverMessage?.takeIf { shown.notice == ConnectionNotice.CONSENT_VERSION_CHANGED }
        val text = serverWording ?: activity.getString(noticeText(shown.notice))
        val code = shown.code
        return if (code != null && shown.notice.isProblem) activity.getString(R.string.connection_with_code, text, code) else text
    }

    private fun color(resourceId: Int): Int = activity.resources.getColor(resourceId, activity.theme)

    private class CardState(val badge: Int, val status: Int, val color: Int, val badgeBackground: Int)

    companion object {
        private const val PREFERENCES = "padiem_connector_device"
        private const val KEY_IDENTITY = "device_identity"
        private const val KEY_ENROLLMENT = "enrollment_record"
        private val POLL_DELAY: Duration = Duration.ofSeconds(3)

        /** One string per notice; the `when` is exhaustive, and a JVM test checks the names. */
        fun noticeText(notice: ConnectionNotice): Int = when (notice) {
            ConnectionNotice.LOGIN_REQUIRED -> R.string.connection_notice_login_required
            ConnectionNotice.LOGIN_WAITING -> R.string.connection_notice_login_waiting
            ConnectionNotice.LOGIN_EXPIRED -> R.string.connection_notice_login_expired
            ConnectionNotice.LOGIN_ALREADY_USED -> R.string.connection_notice_login_already_used
            ConnectionNotice.LOGIN_NOT_FOUND -> R.string.connection_notice_login_not_found
            ConnectionNotice.LOGIN_NOT_ACCEPTED -> R.string.connection_notice_login_not_accepted
            ConnectionNotice.SECURE_STORE_FAILED -> R.string.connection_notice_secure_store_failed
            ConnectionNotice.BROWSER_UNAVAILABLE -> R.string.connection_notice_browser_unavailable
            ConnectionNotice.SIGNED_IN -> R.string.connection_notice_signed_in
            ConnectionNotice.SESSION_EXPIRED -> R.string.connection_notice_session_expired
            ConnectionNotice.NOT_CONSENTED -> R.string.connection_notice_not_consented
            ConnectionNotice.CONSENT_VERSION_CHANGED -> R.string.connection_notice_consent_version_changed
            ConnectionNotice.INVALID_REQUEST -> R.string.connection_notice_invalid_request
            ConnectionNotice.ORIGIN_REJECTED -> R.string.connection_notice_origin_rejected
            ConnectionNotice.ROUTE_UNAVAILABLE -> R.string.connection_notice_route_unavailable
            ConnectionNotice.ALREADY_REGISTERED -> R.string.connection_notice_already_registered
            ConnectionNotice.CONFIRMATION_UNAVAILABLE -> R.string.connection_notice_confirmation_unavailable
            ConnectionNotice.CONFIRMATION_FAILED -> R.string.connection_notice_confirmation_failed
            ConnectionNotice.CHALLENGE_EXPIRED -> R.string.connection_notice_challenge_expired
            ConnectionNotice.CONFIRMATION_ALREADY_USED -> R.string.connection_notice_confirmation_already_used
            ConnectionNotice.PAIRING_PROOF_REFUSED -> R.string.connection_notice_pairing_proof_refused
            ConnectionNotice.CONSENT_WITHDRAWN -> R.string.connection_notice_consent_withdrawn
            ConnectionNotice.DEVICE_CREDENTIAL_UNSAVED -> R.string.connection_notice_device_credential_unsaved
            ConnectionNotice.SERVER_UNAVAILABLE -> R.string.connection_notice_server_unavailable
            ConnectionNotice.OFFLINE -> R.string.connection_notice_offline
            ConnectionNotice.REFUSED -> R.string.connection_notice_refused
            ConnectionNotice.CONNECTED -> R.string.connection_notice_connected
            ConnectionNotice.DISCONNECTED -> R.string.connection_notice_disconnected
            ConnectionNotice.DISCONNECT_FAILED -> R.string.connection_notice_disconnect_failed
            ConnectionNotice.SIGNED_OUT -> R.string.connection_notice_signed_out
            ConnectionNotice.SIGNED_OUT_LOCAL_ONLY -> R.string.connection_notice_signed_out_local_only
        }
    }
}
