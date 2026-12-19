package com.padiem.connector.net

/**
 * One HTTPS JSON POST seam, shared by the private broker device surface and the existing
 * connector enrollment API. The transport rules (HTTPS only, no userinfo or query, no redirects,
 * bounded bodies) live in [HttpsClient]; this adapter keeps the narrow POST-only [JsonClient]
 * shape those callers were written against.
 */
class HttpsJsonClient(
    endpoint: String,
    connectTimeoutMillis: Int = 10_000,
    readTimeoutMillis: Int = 30_000,
) : JsonClient {

    private val https = HttpsClient(endpoint, connectTimeoutMillis, readTimeoutMillis)

    override fun post(path: String, bodyJson: String): DeviceHttpResponse {
        val reply = https.send("POST", path, emptyMap(), bodyJson)
        return DeviceHttpResponse(reply.status, reply.body)
    }
}
