package com.fox.assistant

import android.app.Activity
import android.content.Intent
import android.graphics.Color
import android.graphics.Typeface
import android.graphics.drawable.GradientDrawable
import android.hardware.camera2.CameraManager
import android.os.BatteryManager
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.text.Editable
import android.text.TextWatcher
import android.view.Gravity
import android.view.KeyEvent
import android.view.inputmethod.EditorInfo
import android.widget.Button
import android.widget.EditText
import android.widget.ImageView
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import android.widget.Toast
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

data class AppEntry(val label: String, val pkg: String)

/**
 * Minimalist, technical obsidian/cyan Android Home Screen Launcher for Fox.
 * Includes live clock/battery telemetry, pinned quick apps, searchable app drawer,
 * integrated command/search bar, and one-tap Fox Voice Core + Flashlight dock.
 */
class FoxLauncherActivity : Activity() {

    private val bg = Color.parseColor("#080C12")
    private val panel = Color.parseColor("#0E1520")
    private val panelAlt = Color.parseColor("#131C29")
    private val border = Color.parseColor("#1E2D40")
    private val cyan = Color.parseColor("#00D4FF")
    private val emerald = Color.parseColor("#00E676")
    private val crimson = Color.parseColor("#FF4D5A")
    private val textCol = Color.parseColor("#E6EEF6")
    private val muted = Color.parseColor("#7B90A6")

    private lateinit var engine: CommandEngine
    private lateinit var clockLbl: TextView
    private lateinit var dateLbl: TextView
    private lateinit var batLbl: TextView
    private lateinit var coreStatusLbl: TextView
    private lateinit var coreToggleBtn: Button
    private lateinit var searchInput: EditText
    private lateinit var appListLayout: LinearLayout
    private lateinit var statusLine: TextView

    private val handler = Handler(Looper.getMainLooper())
    private var allApps: List<AppEntry> = emptyList()
    private var torchOn = false

    private val tickRunnable = object : Runnable {
        override fun run() {
            updateTelemetry()
            handler.postDelayed(this, 10_000L)
        }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        engine = CommandEngine(this)
        window.statusBarColor = bg
        window.navigationBarColor = bg
        setContentView(buildUi())
        loadInstalledApps()
        renderApps("")
    }

    override fun onResume() {
        super.onResume()
        updateTelemetry()
        handler.post(tickRunnable)
    }

    override fun onPause() {
        handler.removeCallbacks(tickRunnable)
        super.onPause()
    }

    @Deprecated("Deprecated in Java")
    override fun onBackPressed() {
        // Home launchers stay on home screen; clear active filter if any
        if (searchInput.text.isNotEmpty()) {
            searchInput.setText("")
        }
    }

    private fun dp(v: Int): Int = (v * resources.displayMetrics.density).toInt()

    private fun box(stroke: Int = border, fill: Int = panel, radius: Int = 8): GradientDrawable =
        GradientDrawable().apply {
            shape = GradientDrawable.RECTANGLE
            cornerRadius = dp(radius).toFloat()
            setColor(fill)
            setStroke(dp(1), stroke)
        }

    private fun buildUi(): LinearLayout {
        val root = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setBackgroundColor(bg)
            setPadding(dp(16), dp(20), dp(16), dp(14))
        }

        // Top HUD clock & telemetry
        val topRow = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.BOTTOM
        }
        val clockCol = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            layoutParams = LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f)
        }
        clockLbl = TextView(this).apply {
            text = "00:00"
            setTextColor(textCol)
            textSize = 42f
            typeface = Typeface.create(Typeface.MONOSPACE, Typeface.BOLD)
        }
        dateLbl = TextView(this).apply {
            text = "FRI · 01 JAN"
            setTextColor(cyan)
            textSize = 11f
            typeface = Typeface.MONOSPACE
        }
        clockCol.addView(clockLbl)
        clockCol.addView(dateLbl)

        val metaCol = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            gravity = Gravity.END
        }
        batLbl = TextView(this).apply {
            text = "BAT --%"
            setTextColor(emerald)
            textSize = 11f
            typeface = Typeface.create(Typeface.MONOSPACE, Typeface.BOLD)
        }
        coreStatusLbl = TextView(this).apply {
            text = "FOX · OFF"
            setTextColor(muted)
            textSize = 10f
            typeface = Typeface.MONOSPACE
        }
        metaCol.addView(batLbl)
        metaCol.addView(coreStatusLbl)

        topRow.addView(clockCol)
        topRow.addView(metaCol)
        root.addView(topRow)

        // Hairline divider
        root.addView(TextView(this).apply {
            setBackgroundColor(border)
            layoutParams = LinearLayout.LayoutParams(LinearLayout.LayoutParams.MATCH_PARENT, dp(1)).apply {
                topMargin = dp(12)
                bottomMargin = dp(10)
            }
        })

        // Pinned tactical quick-launch chips
        val pinnedRow = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            layoutParams = LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT,
                LinearLayout.LayoutParams.WRAP_CONTENT
            ).apply { bottomMargin = dp(8) }
        }
        val pins = listOf("PHONE" to "open phone", "MSG" to "open messages", "WA" to "open whatsapp", "CAM" to "open camera")
        pins.forEachIndexed { idx, (label, cmd) ->
            pinnedRow.addView(Button(this).apply {
                text = label
                setTextColor(textCol)
                textSize = 10f
                typeface = Typeface.create(Typeface.MONOSPACE, Typeface.BOLD)
                background = box(border, panelAlt, 6)
                layoutParams = LinearLayout.LayoutParams(0, dp(34), 1f).apply {
                    if (idx < pins.lastIndex) marginEnd = dp(5)
                }
                setOnClickListener { runCommand(cmd) }
            })
        }
        root.addView(pinnedRow)

        val pinnedRow2 = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            layoutParams = LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT,
                LinearLayout.LayoutParams.WRAP_CONTENT
            ).apply { bottomMargin = dp(10) }
        }
        val pins2 = listOf("WEB" to "open browser", "FILES" to "open files", "TERMUX" to "open termux", "SET" to "open settings")
        pins2.forEachIndexed { idx, (label, cmd) ->
            pinnedRow2.addView(Button(this).apply {
                text = label
                setTextColor(textCol)
                textSize = 10f
                typeface = Typeface.create(Typeface.MONOSPACE, Typeface.BOLD)
                background = box(border, panelAlt, 6)
                layoutParams = LinearLayout.LayoutParams(0, dp(34), 1f).apply {
                    if (idx < pins2.lastIndex) marginEnd = dp(5)
                }
                setOnClickListener { runCommand(cmd) }
            })
        }
        root.addView(pinnedRow2)

        // Status feedback ticker
        statusLine = TextView(this).apply {
            text = "> READY · TYPE APP OR COMMAND"
            setTextColor(muted)
            textSize = 10f
            typeface = Typeface.MONOSPACE
            maxLines = 1
            setPadding(dp(2), 0, dp(2), dp(6))
        }
        root.addView(statusLine)

        // Searchable App Drawer
        val drawerCard = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            background = box(border, panel, 10)
            setPadding(dp(10), dp(6), dp(10), dp(6))
            layoutParams = LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT,
                0,
                1f
            )
        }
        val scroll = ScrollView(this)
        appListLayout = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
        scroll.addView(appListLayout)
        drawerCard.addView(scroll)
        root.addView(drawerCard)

        // Integrated Command / Search Prompt Bar + compact Mic button
        val cmdRow = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            background = box(cyan, panel, 8)
            setPadding(dp(10), dp(2), dp(6), dp(2))
            layoutParams = LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT,
                LinearLayout.LayoutParams.WRAP_CONTENT
            ).apply { topMargin = dp(10) }
        }
        cmdRow.addView(TextView(this).apply {
            text = "fox ❯ "
            setTextColor(cyan)
            textSize = 12f
            typeface = Typeface.create(Typeface.MONOSPACE, Typeface.BOLD)
        })
        searchInput = EditText(this).apply {
            hint = "app or command..."
            setHintTextColor(muted)
            setTextColor(textCol)
            background = null
            textSize = 13f
            typeface = Typeface.MONOSPACE
            setSingleLine(true)
            imeOptions = EditorInfo.IME_ACTION_GO
            layoutParams = LinearLayout.LayoutParams(0, dp(42), 1f)
            addTextChangedListener(object : TextWatcher {
                override fun beforeTextChanged(s: CharSequence?, start: Int, count: Int, after: Int) {}
                override fun onTextChanged(s: CharSequence?, start: Int, before: Int, count: Int) {
                    renderApps(s?.toString().orEmpty())
                }
                override fun afterTextChanged(s: Editable?) {}
            })
            setOnEditorActionListener { _, actionId, event ->
                if (actionId == EditorInfo.IME_ACTION_GO || event?.keyCode == KeyEvent.KEYCODE_ENTER) {
                    val q = text.toString().trim()
                    if (q.isNotEmpty()) {
                        setText("")
                        runCommand(q)
                    }
                    true
                } else {
                    false
                }
            }
        }
        val micBtn = ImageView(this).apply {
            setImageResource(R.drawable.ic_mic)
            setPadding(dp(8), dp(8), dp(8), dp(8))
            layoutParams = LinearLayout.LayoutParams(dp(36), dp(36))
            setOnClickListener { triggerVoiceListen() }
        }
        cmdRow.addView(searchInput)
        cmdRow.addView(micBtn)
        root.addView(cmdRow)

        // Bottom Tactical Dock
        val dock = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            layoutParams = LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT,
                LinearLayout.LayoutParams.WRAP_CONTENT
            ).apply { topMargin = dp(8) }
        }
        dock.addView(Button(this).apply {
            text = "HUD CONSOLE"
            setTextColor(textCol)
            textSize = 10f
            typeface = Typeface.create(Typeface.MONOSPACE, Typeface.BOLD)
            background = box(border, panelAlt, 7)
            layoutParams = LinearLayout.LayoutParams(0, dp(38), 1f).apply { marginEnd = dp(5) }
            setOnClickListener { startActivity(Intent(this@FoxLauncherActivity, MainActivity::class.java)) }
        })
        coreToggleBtn = Button(this).apply {
            text = "FOX: OFF"
            setTextColor(cyan)
            textSize = 10f
            typeface = Typeface.create(Typeface.MONOSPACE, Typeface.BOLD)
            background = box(cyan, panelAlt, 7)
            layoutParams = LinearLayout.LayoutParams(0, dp(38), 1f).apply { marginEnd = dp(5) }
            setOnClickListener { toggleFoxCore() }
        }
        dock.addView(coreToggleBtn)
        dock.addView(Button(this).apply {
            text = "TORCH"
            setTextColor(textCol)
            textSize = 10f
            typeface = Typeface.create(Typeface.MONOSPACE, Typeface.BOLD)
            background = box(border, panelAlt, 7)
            layoutParams = LinearLayout.LayoutParams(0, dp(38), 0.7f)
            setOnClickListener { toggleTorch() }
        })
        root.addView(dock)

        return root
    }

    private fun updateTelemetry() {
        val now = Date()
        clockLbl.text = SimpleDateFormat("HH:mm", Locale.getDefault()).format(now)
        dateLbl.text = SimpleDateFormat("EEE · dd MMM", Locale.getDefault()).format(now).uppercase(Locale.ROOT)
        val bm = getSystemService(BATTERY_SERVICE) as BatteryManager
        val pct = bm.getIntProperty(BatteryManager.BATTERY_PROPERTY_CAPACITY)
        val chg = if (bm.isCharging) " CHG" else ""
        batLbl.text = "BAT $pct%$chg"

        val active = FoxVoiceService.isRunning
        coreStatusLbl.text = if (active) "FOX · ARMED" else "FOX · OFF"
        coreStatusLbl.setTextColor(if (active) emerald else muted)
        coreToggleBtn.text = if (active) "FOX: ON" else "FOX: OFF"
        coreToggleBtn.setTextColor(if (active) emerald else cyan)
        coreToggleBtn.background = box(if (active) emerald else cyan, panelAlt, 7)
    }

    private fun loadInstalledApps() {
        val pm = packageManager
        val intent = Intent(Intent.ACTION_MAIN).addCategory(Intent.CATEGORY_LAUNCHER)
        val seen = HashSet<String>()
        allApps = pm.queryIntentActivities(intent, 0)
            .mapNotNull { ri ->
                val pkg = ri.activityInfo.packageName
                if (pkg == packageName || !seen.add(pkg)) null
                else AppEntry(ri.loadLabel(pm).toString(), pkg)
            }
            .sortedBy { it.label.lowercase(Locale.ROOT) }
    }

    private fun renderApps(query: String) {
        appListLayout.removeAllViews()
        val q = query.trim().lowercase(Locale.ROOT)
        val filtered = if (q.isEmpty()) allApps else allApps.filter { it.label.lowercase(Locale.ROOT).contains(q) }
        for (app in filtered) {
            appListLayout.addView(TextView(this).apply {
                text = "  ${app.label}"
                setTextColor(textCol)
                textSize = 14f
                typeface = Typeface.MONOSPACE
                setPadding(dp(4), dp(9), dp(4), dp(9))
                setOnClickListener {
                    val launch = packageManager.getLaunchIntentForPackage(app.pkg)
                    if (launch != null) {
                        launch.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                        startActivity(launch)
                        statusLine.text = "> LAUNCHED: ${app.label.uppercase(Locale.ROOT)}"
                    }
                }
            })
        }
    }

    private fun runCommand(raw: String) {
        val res = engine.execute(raw)
        if (!res.ok) {
            // Try opening an installed app matching the typed query directly
            val match = allApps.firstOrNull { it.label.lowercase(Locale.ROOT).contains(raw.lowercase(Locale.ROOT)) }
            if (match != null) {
                packageManager.getLaunchIntentForPackage(match.pkg)?.let {
                    it.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                    startActivity(it)
                    statusLine.text = "> LAUNCHED: ${match.label.uppercase(Locale.ROOT)}"
                    return
                }
            }
        }
        statusLine.text = "> [${res.tag}] ${res.message}"
        statusLine.setTextColor(if (res.ok) emerald else crimson)
    }

    private fun toggleFoxCore() {
        val intent = Intent(this, FoxVoiceService::class.java)
        if (FoxVoiceService.isRunning) {
            startService(intent.setAction(FoxVoiceService.ACTION_STOP))
        } else {
            intent.action = FoxVoiceService.ACTION_START
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) startForegroundService(intent)
            else startService(intent)
        }
        handler.postDelayed({ updateTelemetry() }, 300)
    }

    private fun triggerVoiceListen() {
        if (!FoxVoiceService.isRunning) {
            toggleFoxCore()
            Toast.makeText(this, "Fox Core started — say 'Hey Fox'", Toast.LENGTH_SHORT).show()
        } else {
            startService(Intent(this, FoxVoiceService::class.java).setAction(FoxVoiceService.ACTION_LISTEN_NOW))
            statusLine.text = "> LISTENING..."
            statusLine.setTextColor(cyan)
        }
    }

    private fun toggleTorch() {
        torchOn = !torchOn
        try {
            val cm = getSystemService(CAMERA_SERVICE) as CameraManager
            val id = cm.cameraIdList.firstOrNull() ?: return
            cm.setTorchMode(id, torchOn)
            statusLine.text = "> TORCH: ${if (torchOn) "ON" else "OFF"}"
            statusLine.setTextColor(if (torchOn) emerald else muted)
        } catch (e: Exception) {
            statusLine.text = "> TORCH ERROR"
            statusLine.setTextColor(crimson)
        }
    }
}
