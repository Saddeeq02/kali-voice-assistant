package com.fox.assistant

import android.content.Context
import android.content.Intent
import android.hardware.camera2.CameraManager
import android.media.AudioManager
import android.net.Uri
import android.os.BatteryManager
import android.os.Build
import android.os.VibrationEffect
import android.os.Vibrator
import java.net.URLEncoder
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

data class CommandResult(val ok: Boolean, val message: String, val tag: String = "EXEC")

/**
 * Smart offline command engine tailored for Samsung Galaxy A52 5G (One UI).
 */
class CommandEngine(private val context: Context) {

    private val wakePrefixes = listOf(
        "hey fox", "ok fox", "okay fox", "hi fox", "hey folks", "hey vox", "fox"
    )

    private val appPackages: Map<String, List<String>> = mapOf(
        "whatsapp" to listOf("com.whatsapp"),
        "whatsapp business" to listOf("com.whatsapp.w4b"),
        "youtube" to listOf("com.google.android.youtube"),
        "chrome" to listOf("com.android.chrome"),
        "browser" to listOf("com.sec.android.app.sbrowser", "com.android.chrome"),
        "samsung internet" to listOf("com.sec.android.app.sbrowser"),
        "firefox" to listOf("org.mozilla.firefox"),
        "settings" to listOf("com.android.settings"),
        "camera" to listOf("com.sec.android.app.camera", "com.android.camera2"),
        "gallery" to listOf("com.sec.android.gallery3d", "com.google.android.apps.photos"),
        "photos" to listOf("com.sec.android.gallery3d", "com.google.android.apps.photos"),
        "messages" to listOf("com.samsung.android.messaging", "com.google.android.apps.messaging"),
        "phone" to listOf("com.samsung.android.dialer", "com.google.android.dialer"),
        "contacts" to listOf("com.samsung.android.app.contacts", "com.google.android.contacts"),
        "calculator" to listOf("com.sec.android.app.popupcalculator", "com.google.android.calculator"),
        "clock" to listOf("com.sec.android.app.clockpackage", "com.google.android.deskclock"),
        "calendar" to listOf("com.samsung.android.calendar", "com.google.android.calendar"),
        "files" to listOf("com.sec.android.app.myfiles", "com.google.android.apps.nbu.files"),
        "my files" to listOf("com.sec.android.app.myfiles"),
        "notes" to listOf("com.samsung.android.app.notes"),
        "samsung notes" to listOf("com.samsung.android.app.notes"),
        "gmail" to listOf("com.google.android.gm"),
        "maps" to listOf("com.google.android.apps.maps"),
        "spotify" to listOf("com.spotify.music"),
        "telegram" to listOf("org.telegram.messenger"),
        "instagram" to listOf("com.instagram.android"),
        "tiktok" to listOf("com.zhiliaoapp.musically"),
        "facebook" to listOf("com.facebook.katana"),
        "x" to listOf("com.twitter.android"),
        "twitter" to listOf("com.twitter.android"),
        "play store" to listOf("com.android.vending"),
        "termux" to listOf("com.termux"),
    )

    fun extractWakeCommand(raw: String): Pair<Boolean, String> {
        val text = raw.trim().lowercase(Locale.ROOT)
        if (text.isEmpty()) return false to ""
        for (phrase in wakePrefixes.sortedByDescending { it.length }) {
            val regex = Regex("""(?:^|\b)${Regex.escape(phrase)}[\s,.:;!?-]*(.*)$""")
            val match = regex.find(text)
            if (match != null) {
                return true to match.groupValues[1].trim()
            }
        }
        return false to ""
    }

    private fun normalize(raw: String): String {
        var s = raw.trim()
        s = Regex("""^(?:(?:hey|ok|okay|hi)\s+(?:fox|folks|vox)|fox)[\s,.:;!?-]+""", RegexOption.IGNORE_CASE)
            .replace(s, "")
        s = Regex("""^(?:(?:please|can you|could you|would you|will you|just|go ahead and)\s+)+""", RegexOption.IGNORE_CASE)
            .replace(s, "")
        return s.replace(Regex("""[?!.,]+$"""), "").trim()
    }

    fun execute(rawInput: String): CommandResult {
        val cleaned = normalize(rawInput)
        val low = cleaned.lowercase(Locale.ROOT)
        if (low.isEmpty()) return CommandResult(false, "No command heard.", "IDLE")

        // Time & Battery
        if (Regex("""\b(what time|current time|time is it|tell me the time)\b""").containsMatchIn(low)) {
            val fmt = SimpleDateFormat("EEEE, h:mm a", Locale.getDefault())
            return CommandResult(true, "It is ${fmt.format(Date())}.", "TIME")
        }
        if (Regex("""\b(battery|charge|charging)\b""").containsMatchIn(low)) {
            val bm = context.getSystemService(Context.BATTERY_SERVICE) as BatteryManager
            val pct = bm.getIntProperty(BatteryManager.BATTERY_PROPERTY_CAPACITY)
            val status = if (bm.isCharging) "charging" else "on battery"
            return CommandResult(true, "Battery is at $pct% ($status).", "PWR")
        }

        // Flashlight
        if (Regex("""\b(turn on (?:the )?(?:flashlight|torch)|(?:flashlight|torch) on|light on)\b""").containsMatchIn(low)) {
            return setTorch(true)
        }
        if (Regex("""\b(turn off (?:the )?(?:flashlight|torch)|(?:flashlight|torch) off|light off)\b""").containsMatchIn(low)) {
            return setTorch(false)
        }

        // Vibrate
        if (Regex("""\b(vibrate|buzz)\b""").containsMatchIn(low)) {
            vibrate()
            return CommandResult(true, "Vibrated.", "SYS")
        }

        // Volume
        if (low.contains("unmute")) return setVolumePercent(60)
        if (low.contains("mute")) return setVolumePercent(0)
        Regex("""\b(?:set )?volume(?: to)?\s+(\d{1,3})""").find(low)?.let {
            return setVolumePercent(it.groupValues[1].toInt().coerceIn(0, 100))
        }
        if (Regex("""\b(volume up|louder|turn (?:the )?(?:volume |it )?up)\b""").containsMatchIn(low)) {
            return adjustVolume(true)
        }
        if (Regex("""\b(volume down|quieter|softer|turn (?:the )?(?:volume |it )?down)\b""").containsMatchIn(low)) {
            return adjustVolume(false)
        }

        // Accessibility navigation & screen reading
        val a11y = FoxAccessibilityService.instance
        if (Regex("""\b(read (?:my )?screen|what(?:'s| is) on (?:my )?screen|see (?:my )?screen)\b""").containsMatchIn(low)) {
            return if (a11y != null) {
                CommandResult(true, a11y.readScreenText(), "SCAN")
            } else {
                CommandResult(false, "Enable Fox Screen Navigator in Accessibility Settings.", "A11Y")
            }
        }
        if (low in listOf("go home", "home screen", "home")) {
            return navResult(a11y?.goHome(), "Home screen.")
        }
        if (low in listOf("go back", "back")) {
            return navResult(a11y?.goBack(), "Back.")
        }
        if (Regex("""\b(recent apps|recents|app switcher)\b""").containsMatchIn(low)) {
            return navResult(a11y?.openRecents(), "Recent apps.")
        }
        if (Regex("""\b(open notifications|show notifications|notifications)\b""").containsMatchIn(low)) {
            return navResult(a11y?.openNotifications(), "Notifications opened.")
        }
        if (Regex("""\b(quick settings|control center)\b""").containsMatchIn(low)) {
            return navResult(a11y?.openQuickSettings(), "Quick settings opened.")
        }
        if (Regex("""\b(scroll down|swipe up)\b""").containsMatchIn(low)) {
            return navResult(a11y?.scroll(down = true), "Scrolled down.")
        }
        if (Regex("""\b(scroll up|swipe down)\b""").containsMatchIn(low)) {
            return navResult(a11y?.scroll(down = false), "Scrolled up.")
        }
        Regex("""^(?:tap|click|press)\s+(.+)$""", RegexOption.IGNORE_CASE).find(cleaned)?.let {
            val target = it.groupValues[1].trim()
            return if (a11y != null && a11y.clickByText(target)) {
                CommandResult(true, "Tapped $target.", "TAP")
            } else if (a11y == null) {
                CommandResult(false, "Enable Fox Screen Navigator in Accessibility Settings.", "A11Y")
            } else {
                CommandResult(false, "Could not find '$target' on screen.", "TAP")
            }
        }

        // Calls, SMS & WhatsApp (safe composer/dialer handoff so user confirms)
        Regex("""^call\s+([+\d\s\-()]{5,})$""", RegexOption.IGNORE_CASE).find(cleaned)?.let {
            val num = it.groupValues[1].filter { c -> c.isDigit() || c == '+' }
            val intent = Intent(Intent.ACTION_DIAL, Uri.parse("tel:$num")).apply {
                addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
            }
            context.startActivity(intent)
            return CommandResult(true, "Dialer ready for $num.", "CALL")
        }
        Regex("""^(?:send )?(?:sms|text|reply(?: to)?)\s+([+\d\s\-()]{5,})\s+(?:saying|with|:)?\s*(.+)$""", RegexOption.IGNORE_CASE)
            .find(cleaned)?.let {
                val num = it.groupValues[1].filter { c -> c.isDigit() || c == '+' }
                val body = it.groupValues[2].trim()
                val intent = Intent(Intent.ACTION_SENDTO, Uri.parse("smsto:$num")).apply {
                    putExtra("sms_body", body)
                    addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                }
                context.startActivity(intent)
                return CommandResult(true, "SMS ready for $num.", "SMS")
            }
        Regex("""^(?:whatsapp|message on whatsapp)\s+([+\d\s\-()]{5,})\s+(?:saying|with|:)?\s*(.+)$""", RegexOption.IGNORE_CASE)
            .find(cleaned)?.let {
                val num = it.groupValues[1].filter { c -> c.isDigit() }
                val body = URLEncoder.encode(it.groupValues[2].trim(), "UTF-8")
                return openUrl("https://wa.me/$num?text=$body", "WhatsApp reply ready for $num.")
            }

        // Google Search
        Regex("""^(?:search(?: google)? for|google)\s+(.+)$""", RegexOption.IGNORE_CASE).find(cleaned)?.let {
            val q = URLEncoder.encode(it.groupValues[1].trim(), "UTF-8")
            return openUrl("https://www.google.com/search?q=$q", "Searching Google.")
        }

        // Open URL or App
        Regex("""^(?:open|launch|start)\s+(.+)$""", RegexOption.IGNORE_CASE).find(cleaned)?.let {
            val rawTarget = it.groupValues[1].trim()
                .replace(Regex("""^(?:the|my|app)\s+""", RegexOption.IGNORE_CASE), "")
                .replace(Regex("""\s+app$""", RegexOption.IGNORE_CASE), "")
                .trim()
            val tLow = rawTarget.lowercase(Locale.ROOT)
            if (tLow.startsWith("http://") || tLow.startsWith("https://") ||
                Regex("""^[a-z0-9\-]+\.(com|org|net|io|ng|dev|ai)(/.*)?$""").matches(tLow)
            ) {
                val url = if (tLow.startsWith("http")) rawTarget else "https://$rawTarget"
                return openUrl(url, "Opened $rawTarget.")
            }
            return openApp(rawTarget)
        }

        // Help
        if (low in listOf("help", "commands", "what can you do")) {
            return CommandResult(
                true,
                "Try: open WhatsApp, flashlight on, battery status, read screen, go home, scroll down, volume up, tap <name>, call <number>.",
                "HELP"
            )
        }

        return CommandResult(false, "Didn't match '$cleaned'.", "MISS")
    }

    private fun navResult(ok: Boolean?, msg: String): CommandResult {
        if (ok == null) return CommandResult(false, "Enable Fox Screen Navigator in Accessibility Settings.", "A11Y")
        return if (ok) CommandResult(true, msg, "NAV") else CommandResult(false, "Navigation failed.", "ERR")
    }

    private fun openApp(name: String): CommandResult {
        val key = name.lowercase(Locale.ROOT)
        val pm = context.packageManager
        val candidates = appPackages[key] ?: emptyList()

        for (pkg in candidates) {
            val launch = pm.getLaunchIntentForPackage(pkg)
            if (launch != null) {
                launch.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                context.startActivity(launch)
                return CommandResult(true, "Opened $name.", "APP")
            }
        }

        // Fallback: search installed apps by visible label (works for any app on the phone!)
        val mainIntent = Intent(Intent.ACTION_MAIN).addCategory(Intent.CATEGORY_LAUNCHER)
        val resolved = pm.queryIntentActivities(mainIntent, 0)
        for (ri in resolved) {
            val label = ri.loadLabel(pm)?.toString()?.lowercase(Locale.ROOT).orEmpty()
            if (label == key || (key.length >= 4 && label.contains(key))) {
                val pkg = ri.activityInfo.packageName
                val launch = pm.getLaunchIntentForPackage(pkg)
                if (launch != null) {
                    launch.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                    context.startActivity(launch)
                    return CommandResult(true, "Opened ${ri.loadLabel(pm)}.", "APP")
                }
            }
        }
        return CommandResult(false, "App '$name' not found.", "ERR")
    }

    private fun openUrl(url: String, okMsg: String): CommandResult {
        return try {
            val intent = Intent(Intent.ACTION_VIEW, Uri.parse(url)).apply {
                addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
            }
            context.startActivity(intent)
            CommandResult(true, okMsg, "WEB")
        } catch (e: Exception) {
            CommandResult(false, "Could not open URL.", "ERR")
        }
    }

    private fun setTorch(on: Boolean): CommandResult {
        return try {
            val cm = context.getSystemService(Context.CAMERA_SERVICE) as CameraManager
            val id = cm.cameraIdList.firstOrNull() ?: return CommandResult(false, "No camera flash found.", "ERR")
            cm.setTorchMode(id, on)
            CommandResult(true, if (on) "Flashlight on." else "Flashlight off.", "HW")
        } catch (e: Exception) {
            CommandResult(false, "Flashlight error: ${e.message}", "ERR")
        }
    }

    private fun setVolumePercent(pct: Int): CommandResult {
        val am = context.getSystemService(Context.AUDIO_SERVICE) as AudioManager
        val max = am.getStreamMaxVolume(AudioManager.STREAM_MUSIC)
        val target = ((pct / 100f) * max).toInt().coerceIn(0, max)
        am.setStreamVolume(AudioManager.STREAM_MUSIC, target, 0)
        return CommandResult(true, "Volume set to $pct%.", "VOL")
    }

    private fun adjustVolume(up: Boolean): CommandResult {
        val am = context.getSystemService(Context.AUDIO_SERVICE) as AudioManager
        val dir = if (up) AudioManager.ADJUST_RAISE else AudioManager.ADJUST_LOWER
        am.adjustStreamVolume(AudioManager.STREAM_MUSIC, dir, 0)
        return CommandResult(true, if (up) "Volume up." else "Volume down.", "VOL")
    }

    private fun vibrate() {
        val v = context.getSystemService(Context.VIBRATOR_SERVICE) as? Vibrator ?: return
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            v.vibrate(VibrationEffect.createOneShot(180, VibrationEffect.DEFAULT_AMPLITUDE))
        } else {
            @Suppress("DEPRECATION")
            v.vibrate(180)
        }
    }
}
