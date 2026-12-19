package com.padiem.connector.account

import java.io.File
import javax.xml.parsers.DocumentBuilderFactory
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.Timeout

/** #9758: every notice the flow can produce has its own non-empty owner-facing string. */
class ConnectionNoticeStringsTest {

    @get:Rule
    val timeout: Timeout = Timeout.seconds(10)

    @Test
    fun `every notice has its own string and no string is left without a notice`() {
        val file = listOf(File("src/main/res/values/strings.xml"), File("app/src/main/res/values/strings.xml"))
            .first { it.isFile }
        val nodes = DocumentBuilderFactory.newInstance().newDocumentBuilder().parse(file).getElementsByTagName("string")
        val strings = (0 until nodes.length).associate { index ->
            val node = nodes.item(index)
            node.attributes.getNamedItem("name").nodeValue to node.textContent.trim()
        }

        val expected = ConnectionNotice.values().map { "connection_notice_" + it.name.lowercase() }.toSet()
        assertEquals(expected, strings.keys.filter { it.startsWith("connection_notice_") }.toSet())
        for (key in expected) {
            assertTrue(key, strings[key].orEmpty().isNotEmpty())
        }
    }
}
