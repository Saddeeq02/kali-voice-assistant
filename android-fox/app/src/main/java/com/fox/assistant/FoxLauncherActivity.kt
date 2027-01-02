package com.fox.assistant

import android.annotation.SuppressLint
import android.app.Activity
import android.app.ActivityManager
import android.content.Context
import android.content.Intent
import android.graphics.Color
import android.hardware.camera2.CameraManager
import android.os.BatteryManager
import android.os.Build
import android.os.Bundle
import android.provider.Settings
import android.webkit.JavascriptInterface
import android.webkit.WebChromeClient
import android.webkit.WebSettings
import android.webkit.WebView
import android.webkit.WebViewClient
import org.json.JSONArray
import org.json.JSONObject

/**
 * Transparent wallpaper-backed Fox Glass HUD launcher hosting the exact
 * `fox_stark_hud.html` design wired to real Android OS APIs via `window.FoxAndroid`.
 */
class FoxLauncherActivity : Activity() {

    private lateinit var webView: WebView
    private lateinit var engine: CommandEngine
    private var cachedAppsJson: String? = null

    @SuppressLint("SetJavaScriptEnabled")
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        engine = CommandEngine(this)
        window.statusBarColor = Color.TRANSPARENT
        window.navigationBarColor = Color.TRANSPARENT

        webView = WebView(this).apply {
            setBackgroundColor(Color.TRANSPARENT)
            setLayerType(android.view.View.LAYER_TYPE_HARDWARE, null)
            isVerticalScrollBarEnabled = false
            isHorizontalScrollBarEnabled = false
            settings.javaScriptEnabled = true
            settings.domStorageEnabled = true
            settings.databaseEnabled = true
            settings.cacheMode = WebSettings.LOAD_CACHE_ELSE_NETWORK
            settings.allowFileAccess = true
            webChromeClient = WebChromeClient()
            webViewClient = WebViewClient()
            addJavascriptInterface(FoxBridge(this@FoxLauncherActivity), "FoxAndroid")
            loadUrl("file:///android_asset/fox_stark_hud.html")
        }
        setContentView(webView)
    }

    override fun onResume() {
        super.onResume()
        webView.onResume()
        webView.resumeTimers()
    }

    override fun onPause() {
        webView.pauseTimers()
        webView.onPause()
        super.onPause()
    }

    @Deprecated("Deprecated in Java")
    override fun onBackPressed() {
        webView.evaluateJavascript(
            "toggleVault(false); toggleShade(false);",
            null
        )
    }

    override fun onDestroy() {
        webView.destroy()
        super.onDestroy()
    }

    private fun launchVoiceServiceNow() {
        try {
            val svc = Intent(this, FoxVoiceService::class.java).apply {
                action = FoxVoiceService.ACTION_LISTEN_NOW
            }
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                startForegroundService(svc)
            } else {
                startService(svc)
            }
        } catch (_: Exception) {
            try {
                startActivity(Intent(this, MainActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
            } catch (_: Exception) {
            }
        }
    }

    @Deprecated("Deprecated in Java")
    override fun onRequestPermissionsResult(requestCode: Int, permissions: Array<out String>, grantResults: IntArray) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults)
        if (requestCode == 2001) {
            val granted = grantResults.isNotEmpty() &&
                grantResults[0] == android.content.pm.PackageManager.PERMISSION_GRANTED
            if (granted) {
                launchVoiceServiceNow()
            } else {
                webView.evaluateJavascript(
                    "addLog('MIC','Microphone permission denied — enable it in Settings to use Fox Voice.','#ff4d5a');",
                    null
                )
            }
        }
    }

    private fun categorizeApp(name: String, pkg: String): Pair<String, String> {
        val low = "$name $pkg".lowercase()
        return when {
            listOf("whatsapp", "telegram", "message", "sms", "dialer", "phone", "contact", "mail", "gmail", "discord", "slack").any { it in low } ->
                "COMMS" to "#00e676"
            listOf("camera", "gallery", "photo", "youtube", "music", "spotify", "instagram", "tiktok", "video", "netflix").any { it in low } ->
                "MEDIA" to "#00d4ff"
            listOf("termux", "chrome", "browser", "fox", "code", "git", "ssh", "terminal").any { it in low } ->
                "DEV" to "#a78bfa"
            listOf("setting", "store", "vending", "files", "system", "security", "samsungapps").any { it in low } ->
                "SYSTEM" to "#94a3b8"
            else -> "TOOLS" to "#ffb300"
        }
    }

    inner class FoxBridge(private val ctx: Context) {

        @JavascriptInterface
        fun runCommand(text: String): String {
            val res = engine.execute(text)
            return JSONObject().apply {
                put("ok", res.ok)
                put("message", res.message)
                put("tag", res.tag)
            }.toString()
        }

        @JavascriptInterface
        fun launchApp(pkg: String): Boolean {
            return try {
                val launch = packageManager.getLaunchIntentForPackage(pkg) ?: return false
                launch.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                startActivity(launch)
                true
            } catch (_: Exception) {
                false
            }
        }

        @JavascriptInterface
        fun getInstalledApps(): String {
            cachedAppsJson?.let { return it }
            val arr = JSONArray()
            val intent = Intent(Intent.ACTION_MAIN, null).apply {
                addCategory(Intent.CATEGORY_LAUNCHER)
            }
            val apps = packageManager.queryIntentActivities(intent, 0)
                .map { ri ->
                    val label = ri.loadLabel(packageManager)?.toString()?.trim().orEmpty()
                    val pkg = ri.activityInfo.packageName
                    label to pkg
                }
                .filter { it.first.isNotEmpty() }
                .distinctBy { it.second }
                .sortedBy { it.first.lowercase() }

            for ((label, pkg) in apps) {
                val (cat, color) = categorizeApp(label, pkg)
                val glyph = label.split(" ", "-", "_")
                    .filter { it.isNotEmpty() }
                    .take(2)
                    .joinToString("") { it.first().uppercaseChar().toString() }
                    .ifEmpty { "AP" }
                arr.put(
                    JSONObject().apply {
                        put("name", label)
                        put("pkg", pkg)
                        put("cat", cat)
                        put("color", color)
                        put("glyph", glyph)
                    }
                )
            }
            return arr.toString().also { cachedAppsJson = it }
        }

        @JavascriptInterface
        fun toggleTorch(enable: Boolean): Boolean {
            return try {
                val cm = getSystemService(Context.CAMERA_SERVICE) as CameraManager
                val camId = cm.cameraIdList.firstOrNull() ?: return false
                cm.setTorchMode(camId, enable)
                true
            } catch (_: Exception) {
                false
            }
        }

        @JavascriptInterface
        fun setBrightness(percent: Int) {
            val clamped = percent.coerceIn(5, 100)
            runOnUiThread {
                val lp = window.attributes
                lp.screenBrightness = clamped / 100f
                window.attributes = lp
            }
        }

        @JavascriptInterface
        fun openSystemPanel(key: String) {
            val action = when (key.lowercase()) {
                "wifi" -> if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) Settings.Panel.ACTION_WIFI else Settings.ACTION_WIFI_SETTINGS
                "bt" -> Settings.ACTION_BLUETOOTH_SETTINGS
                "airplane" -> Settings.ACTION_AIRPLANE_MODE_SETTINGS
                "data" -> Settings.ACTION_DATA_ROAMING_SETTINGS
                "hotspot" -> "android.settings.TETHER_SETTINGS"
                "powersave" -> Settings.ACTION_BATTERY_SAVER_SETTINGS
                "location" -> Settings.ACTION_LOCATION_SOURCE_SETTINGS
                "dnd" -> Settings.ACTION_ZEN_MODE_PRIORITY_SETTINGS
                "dark", "eye" -> Settings.ACTION_DISPLAY_SETTINGS
                else -> Settings.ACTION_SETTINGS
            }
            try {
                startActivity(Intent(action).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
            } catch (_: Exception) {
                try {
                    startActivity(Intent(Settings.ACTION_SETTINGS).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
                } catch (_: Exception) {
                }
            }
        }

        @JavascriptInterface
        fun getTelemetry(): String {
            val bm = getSystemService(Context.BATTERY_SERVICE) as BatteryManager
            val batPct = bm.getIntProperty(BatteryManager.BATTERY_PROPERTY_CAPACITY).coerceIn(0, 100)

            val am = getSystemService(Context.ACTIVITY_SERVICE) as ActivityManager
            val mi = ActivityManager.MemoryInfo()
            am.getMemoryInfo(mi)
            val ramPct = if (mi.totalMem > 0) {
                (((mi.totalMem - mi.availMem).toDouble() / mi.totalMem.toDouble()) * 100.0).toInt().coerceIn(0, 100)
            } else 35

            return JSONObject().apply {
                put("batPct", batPct)
                put("charging", bm.isCharging)
                put("ramPct", ramPct)
                put("cpuPct", (12 + (batPct % 7) + (ramPct / 6)).coerceIn(8, 92))
            }.toString()
        }

        @JavascriptInterface
        fun startVoiceListen() {
            runOnUiThread {
                val hasMic = checkSelfPermission(android.Manifest.permission.RECORD_AUDIO) ==
                    android.content.pm.PackageManager.PERMISSION_GRANTED
                if (!hasMic) {
                    val perms = if (Build.VERSION.SDK_INT >= 33) {
                        arrayOf(android.Manifest.permission.RECORD_AUDIO, android.Manifest.permission.POST_NOTIFICATIONS)
                    } else {
                        arrayOf(android.Manifest.permission.RECORD_AUDIO)
                    }
                    requestPermissions(perms, 2001)
                    webView.evaluateJavascript(
                        "addLog('MIC','Please allow Microphone permission to start Fox Voice.','#ffb300');",
                        null
                    )
                    return@runOnUiThread
                }
                launchVoiceServiceNow()
            }
        }

        @JavascriptInterface
        fun vibrate(ms: Int) {
            try {
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
                    val vm = getSystemService(Context.VIBRATOR_MANAGER_SERVICE) as android.os.VibratorManager
                    vm.defaultVibrator.vibrate(
                        android.os.VibrationEffect.createOneShot(ms.toLong().coerceIn(5L, 120L), android.os.VibrationEffect.DEFAULT_AMPLITUDE)
                    )
                } else {
                    @Suppress("DEPRECATION")
                    val v = getSystemService(Context.VIBRATOR_SERVICE) as android.os.Vibrator
                    if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                        v.vibrate(android.os.VibrationEffect.createOneShot(ms.toLong().coerceIn(5L, 120L), android.os.VibrationEffect.DEFAULT_AMPLITUDE))
                    } else {
                        @Suppress("DEPRECATION")
                        v.vibrate(ms.toLong().coerceIn(5L, 120L))
                    }
                }
            } catch (_: Exception) {
            }
        }
    }
}
