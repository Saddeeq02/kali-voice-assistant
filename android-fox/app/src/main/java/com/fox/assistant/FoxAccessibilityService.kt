package com.fox.assistant

import android.accessibilityservice.AccessibilityService
import android.accessibilityservice.GestureDescription
import android.graphics.Path
import android.view.accessibility.AccessibilityEvent
import android.view.accessibility.AccessibilityNodeInfo

/**
 * Native AccessibilityService enabling screen reading, global navigation
 * (Home, Back, Recents, Notifications), scrolling, and text-based tapping
 * on Samsung Galaxy A52 5G without requiring Wireless Debugging / ADB.
 */
class FoxAccessibilityService : AccessibilityService() {

    companion object {
        @Volatile
        var instance: FoxAccessibilityService? = null
            private set

        fun isEnabled(): Boolean = instance != null
    }

    override fun onServiceConnected() {
        super.onServiceConnected()
        instance = this
    }

    override fun onAccessibilityEvent(event: AccessibilityEvent?) {
        // On-demand reading only (keeps battery & CPU usage near zero)
    }

    override fun onInterrupt() {
        // No-op
    }

    override fun onDestroy() {
        instance = null
        super.onDestroy()
    }

    fun goHome(): Boolean = performGlobalAction(GLOBAL_ACTION_HOME)
    fun goBack(): Boolean = performGlobalAction(GLOBAL_ACTION_BACK)
    fun openRecents(): Boolean = performGlobalAction(GLOBAL_ACTION_RECENTS)
    fun openNotifications(): Boolean = performGlobalAction(GLOBAL_ACTION_NOTIFICATIONS)
    fun openQuickSettings(): Boolean = performGlobalAction(GLOBAL_ACTION_QUICK_SETTINGS)

    fun scroll(down: Boolean): Boolean {
        val dm = resources.displayMetrics
        val x = dm.widthPixels * 0.5f
        val startY = if (down) dm.heightPixels * 0.72f else dm.heightPixels * 0.30f
        val endY = if (down) dm.heightPixels * 0.28f else dm.heightPixels * 0.74f
        val path = Path().apply {
            moveTo(x, startY)
            lineTo(x, endY)
        }
        val gesture = GestureDescription.Builder()
            .addStroke(GestureDescription.StrokeDescription(path, 0, 260))
            .build()
        return dispatchGesture(gesture, null, null)
    }

    fun readScreenText(maxItems: Int = 18): String {
        val root = rootInActiveWindow ?: return "Screen not accessible right now."
        val labels = LinkedHashSet<String>()
        collectLabels(root, labels, maxItems)
        if (labels.isEmpty()) return "No readable text found on screen."
        return labels.joinToString(separator = " | ")
    }

    private fun collectLabels(node: AccessibilityNodeInfo?, out: MutableSet<String>, limit: Int) {
        if (node == null || out.size >= limit) return
        val txt = node.text?.toString()?.trim().orEmpty()
        val desc = node.contentDescription?.toString()?.trim().orEmpty()
        val label = if (txt.isNotEmpty()) txt else desc
        if (label.isNotEmpty() && label.length <= 80) {
            out.add(label)
        }
        for (i in 0 until node.childCount) {
            if (out.size >= limit) break
            collectLabels(node.getChild(i), out, limit)
        }
    }

    fun clickByText(target: String): Boolean {
        val root = rootInActiveWindow ?: return false
        val matches = root.findAccessibilityNodeInfosByText(target)
        for (node in matches) {
            var cur: AccessibilityNodeInfo? = node
            while (cur != null) {
                if (cur.isClickable) {
                    return cur.performAction(AccessibilityNodeInfo.ACTION_CLICK)
                }
                cur = cur.parent
            }
        }
        return false
    }
}
