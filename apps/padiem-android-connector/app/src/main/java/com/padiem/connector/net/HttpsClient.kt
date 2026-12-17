package com.padiem.connector.net

import com.padiem.connector.contract.AndroidConnectorContract
import java.io.ByteArrayOutputStream
import java.io.IOException
import java.net.HttpURLConnection
import java.net.URL
import java.nio.charset.StandardCharsets

/** One reply: the status, the bounded body text and every `Set-Cookie` value the server sent. */
data class HttpReply(val status: Int, val body: String, val setCookies: List<String> = emptyList())

/**
 * One GET or JSON POST to a fixed HTTPS origin. [HttpsClient] is the production implementation;
 * tests implement the same seam. A transport failure throws [DeviceOfflineException] (nothing was
 * learned) and an oversized or unreadable reply throws [DeviceProtocolException].
 */
fun interface HttpExchange {
    fun send(method: String, path: String, headers: Map<String, String>, bodyJson: String?): HttpReply
}

/**
 * The app's one HTTPS transport, shared by the broker device surface, the connector enrollment
 * API and the Chat sign-in (#9758). Cleartext, userinfo, query-carried secrets and redirects are
 * refused at construction or per call: a redirected request would re-send a credential or the
 * owner's session to a target this client never validated. No cookie jar is installed; a caller
 * that needs a cookie passes it explicitly and reads [HttpReply.setCookies] itself.
 */
class HttpsClient(
    endpoint: String,
    private val connectTimeoutMillis: Int = 10_000,
    private val readTimeoutMillis: Int = 30_000,
) : HttpExchange {

    private val base: String = normalize(endpoint)

    override fun send(method: String, path: String, headers: Map<String, String>, bodyJson: String?): HttpReply {
        if (method != "GET" && method != "POST") throw DeviceProtocolException("unsupported method")
        if (method == "GET" && bodyJson != null) throw DeviceProtocolException("a GET carries no body")
        if (!path.startsWith("/") || path.contains("://")) throw DeviceProtocolException("path must be origin-relative")
        if (headers.any { (name, value) -> !HEADER_NAME.matches(name) || value.any { it == '\r' || it == '\n' } }) {
            throw DeviceProtocolException("request header refused")
        }
        val payload = bodyJson?.toByteArray(Charsets.UTF_8)
        if (payload != null && payload.size > AndroidConnectorContract.MAX_REQUEST_BODY_BYTES) {
            throw DeviceProtocolException("request exceeds the JSON body bound")
        }
        var connection: HttpURLConnection? = null
        return try {
            val opened = open(method, base + path.removePrefix("/"), headers, payload != null)
            connection = opened
            if (payload != null) opened.outputStream.use { it.write(payload) }
            val status = opened.responseCode
            HttpReply(status, readBounded(opened, status >= 400), setCookies(opened))
        } catch (error: IOException) {
            throw DeviceOfflineException("endpoint unreachable", error)
        } finally {
            connection?.disconnect()
        }
    }

    private fun open(method: String, target: String, headers: Map<String, String>, hasBody: Boolean): HttpURLConnection =
        (URL(target).openConnection() as HttpURLConnection).apply {
            requestMethod = method
            doOutput = hasBody
            useCaches = false
            instanceFollowRedirects = false
            connectTimeout = connectTimeoutMillis
            readTimeout = readTimeoutMillis
            if (hasBody) setRequestProperty("Content-Type", "application/json")
            setRequestProperty("Accept", "application/json")
            setRequestProperty("Cache-Control", "no-store")
            headers.forEach { (name, value) -> setRequestProperty(name, value) }
        }

    private fun setCookies(connection: HttpURLConnection): List<String> =
        connection.headerFields.orEmpty().entries
            .filter { (name, _) -> name != null && name.equals("Set-Cookie", ignoreCase = true) }
            .flatMap { (_, values) -> values.orEmpty() }

    private fun readBounded(connection: HttpURLConnection, isError: Boolean): String {
        val stream = if (isError) connection.errorStream else connection.inputStream
        if (stream == null) return ""
        stream.use { input ->
            val collected = ByteArrayOutputStream(16_384)
            val chunk = ByteArray(8_192)
            var overflowed = false
            while (true) {
                val read = input.read(chunk)
                if (read == -1) break
                if (collected.size() + read > AndroidConnectorContract.MAX_RESPONSE_BODY_BYTES) {
                    overflowed = true
                    continue
                }
                collected.write(chunk, 0, read)
            }
            if (overflowed) throw DeviceProtocolException("response exceeds the JSON body bound")
            return String(collected.toByteArray(), StandardCharsets.UTF_8)
        }
    }

    private companion object {
        val HEADER_NAME = Regex("^[A-Za-z0-9-]+$")

        fun normalize(endpoint: String): String {
            val url = try {
                URL(endpoint)
            } catch (error: java.net.MalformedURLException) {
                throw DeviceProtocolException("endpoint is not a valid URL", error)
            }
            val cleared = url.toExternalForm()
            if (url.protocol.lowercase() != "https" || url.host.isEmpty() || url.userInfo != null ||
                url.query != null || url.ref != null
            ) {
                throw DeviceProtocolException("endpoint must be an HTTPS origin without credentials or a query")
            }
            return if (cleared.endsWith("/")) cleared else cleared + "/"
        }
    }
}
