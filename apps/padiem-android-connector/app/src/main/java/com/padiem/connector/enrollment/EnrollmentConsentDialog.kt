package com.padiem.connector.enrollment

import android.app.Activity
import android.app.AlertDialog
import android.graphics.Typeface
import android.widget.CheckBox
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import com.padiem.connector.R

/**
 * #7732: the device enrollment consent screen. Its wording is the `enrollment_consent_*` strings,
 * versioned by [com.padiem.connector.contract.AndroidConnectorContract.ENROLLMENT_CONSENT_VERSION]
 * — the value the server keeps in its single accepted list. The confirm button stays disabled
 * until the owner ticks the acknowledgement, and [onAccepted] is the only path that may call
 * [ConnectorEnrollmentClient.requestChallenge] with `consentAccepted = true`.
 */
object EnrollmentConsentDialog {

    fun show(activity: Activity, onAccepted: () -> Unit, onCancelled: () -> Unit = {}): AlertDialog {
        val gap = (activity.resources.displayMetrics.density * 12).toInt()
        val content = LinearLayout(activity).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(gap * 2, gap, gap * 2, 0)
        }
        fun section(title: Int, body: Int) {
            content.addView(TextView(activity).apply {
                setText(title)
                setTypeface(typeface, Typeface.BOLD)
                setPadding(0, gap, 0, 0)
            })
            content.addView(TextView(activity).apply { setText(body) })
        }
        section(R.string.enrollment_consent_allowed_title, R.string.enrollment_consent_allowed_body)
        section(R.string.enrollment_consent_denied_title, R.string.enrollment_consent_denied_body)
        val acknowledgement = CheckBox(activity).apply { setText(R.string.enrollment_consent_ack) }
        content.addView(acknowledgement)

        val dialog = AlertDialog.Builder(activity)
            .setTitle(R.string.enrollment_consent_title)
            .setView(ScrollView(activity).apply { addView(content) })
            .setPositiveButton(R.string.enrollment_consent_confirm) { _, _ ->
                if (acknowledgement.isChecked) onAccepted() else onCancelled()
            }
            .setNegativeButton(R.string.enrollment_consent_cancel) { _, _ -> onCancelled() }
            .setOnCancelListener { onCancelled() }
            .create()
        dialog.setOnShowListener {
            val confirm = dialog.getButton(AlertDialog.BUTTON_POSITIVE)
            confirm.isEnabled = acknowledgement.isChecked
            acknowledgement.setOnCheckedChangeListener { _, checked -> confirm.isEnabled = checked }
        }
        dialog.show()
        return dialog
    }
}
