package com.fox.assistant

import android.Manifest
import android.app.Activity
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.content.pm.PackageManager
import android.graphics.Color
import android.graphics.Typeface
import android.graphics.drawable.GradientDrawable
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.provider.Settings
import android.view.Gravity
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

/**
 * Minimalist dark tactical console for granting permissions,
 * launching the floating mic pill, and testing Fox commands on Samsung A52 5G.
 */
class MainActivity : Activity() {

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
    private lateinit var statusLbl: TextView
    private lateinit var startStopBtn: Button
    private lateinit var permMicLbl: TextView
    private lateinit var permOverlayLbl: TextView
    private lateinit var permA11yLbl: TextView
    private lateinit var logView: TextView
    private lateinit var logScroll: ScrollView
    private lateinit var cmdInput: EditText

    private val logReceiver = object : BroadcastReceiver() {
        override fun onReceive(context: Context?, intent: Intent?) {
            val line = intent?.getStringExtra(FoxVoiceService.EXTRA_LOG_LINE) ?: return
            appendLog(line)
        }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        engine = CommandEngine(this)
        window.statusBarColor = bg
        window.navigationBarColor = bg
        setContentView(buildUi())

        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            registerReceiver(logReceiver, IntentFilter(FoxVoiceService.ACTION_LOG), RECEIVER_NOT_EXPORTED)
        } else {
            @Suppress("UnspecifiedRegisterReceiverFlag")
            registerReceiver(logReceiver, IntentFilter(FoxVoiceService.ACTION_LOG))
        }
        appendLog("[SYS] Fox HUD console ready. Samsung A52 5G profile.")
    }

    override fun onResume() {
        super.onResume()
        refreshState()
    }

    override fun onDestroy() {
        try {
            unregisterReceiver(logReceiver)
        } catch (_: Exception) {
        }
        super.onDestroy()
    }

    private fun dp(v: Int): Int = (v * resources.displayMetrics.density).toInt()

    private fun cardBg(stroke: Int = border, fill: Int = panel, radius: Int = 10): GradientDrawable =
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
            setPadding(dp(14), dp(14), dp(14), dp(14))
        }

        // Header
        val header = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            background = cardBg(stroke = cyan, fill = panel)
            setPadding(dp(12), dp(10), dp(12), dp(10))
        }
        val logo = ImageView(this).apply {
            setImageResource(R.drawable.ic_fox)
            layoutParams = LinearLayout.LayoutParams(dp(38), dp(38)).apply { marginEnd = dp(10) }
        }
        val titleCol = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            layoutParams = LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f)
        }
        titleCol.addView(TextView(this).apply {
            text = "FOX // ANDROID HUD"
            setTextColor(textCol)
            textSize = 16f
            typeface = Typeface.create(Typeface.MONOSPACE, Typeface.BOLD)
        })
        statusLbl = TextView(this).apply {
            text = "STANDBY · OFF"
            setTextColor(muted)
            textSize = 10f
            typeface = Typeface.MONOSPACE
        }
        titleCol.addView(statusLbl)
        header.addView(logo)
        header.addView(titleCol)
        root.addView(header)

        // Permissions card
        val permsCard = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            background = cardBg()
            setPadding(dp(12), dp(10), dp(12), dp(10))
            layoutParams = LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT,
                LinearLayout.LayoutParams.WRAP_CONTENT
            ).apply { topMargin = dp(10) }
        }
        permsCard.addView(sectionLabel("PERMISSIONS CHECK"))

        permMicLbl = permRow(permsCard, "MICROPHONE") {
            val req = mutableListOf(Manifest.permission.RECORD_AUDIO)
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
                req.add(Manifest.permission.POST_NOTIFICATIONS)
            }
            requestPermissions(req.toTypedArray(), 101)
        }
        permOverlayLbl = permRow(permsCard, "FLOATING MIC (OVERLAY)") {
            if (!Settings.canDrawOverlays(this)) {
                startActivity(Intent(Settings.ACTION_MANAGE_OVERLAY_PERMISSION, Uri.parse("package:$packageName")))
            } else {
                toast("Overlay already enabled.")
            }
        }
        permA11yLbl = permRow(permsCard, "SCREEN NAV (ACCESSIBILITY)") {
            startActivity(Intent(Settings.ACTION_ACCESSIBILITY_SETTINGS))
        }
        val launcherRow = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            setPadding(0, dp(6), 0, dp(2))
        }
        launcherRow.addView(Button(this).apply {
            text = "OPEN FOX LAUNCHER"
            setTextColor(cyan)
            textSize = 10f
            typeface = Typeface.create(Typeface.MONOSPACE, Typeface.BOLD)
            background = cardBg(stroke = border, fill = panelAlt, radius = 6)
            layoutParams = LinearLayout.LayoutParams(0, dp(34), 1f).apply { marginEnd = dp(6) }
            setOnClickListener { startActivity(Intent(this@MainActivity, FoxLauncherActivity::class.java)) }
        })
        launcherRow.addView(Button(this).apply {
            text = "SET DEFAULT HOME"
            setTextColor(textCol)
            textSize = 10f
            typeface = Typeface.create(Typeface.MONOSPACE, Typeface.BOLD)
            background = cardBg(stroke = border, fill = panelAlt, radius = 6)
            layoutParams = LinearLayout.LayoutParams(0, dp(34), 1f)
            setOnClickListener { startActivity(Intent(Settings.ACTION_HOME_SETTINGS)) }
        })
        permsCard.addView(launcherRow)
        root.addView(permsCard)

        // Control buttons
        val btnRow = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            layoutParams = LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT,
                LinearLayout.LayoutParams.WRAP_CONTENT
            ).apply { topMargin = dp(10) }
        }
        startStopBtn = Button(this).apply {
            text = "START FOX CORE"
            setTextColor(Color.parseColor("#04131C"))
            textSize = 12f
            typeface = Typeface.create(Typeface.MONOSPACE, Typeface.BOLD)
            background = cardBg(stroke = cyan, fill = cyan, radius = 8)
            layoutParams = LinearLayout.LayoutParams(0, dp(46), 1f).apply { marginEnd = dp(6) }
            setOnClickListener { toggleService() }
        }
        val listenBtn = Button(this).apply {
            text = "LISTEN NOW"
            setTextColor(cyan)
            textSize = 12f
            typeface = Typeface.create(Typeface.MONOSPACE, Typeface.BOLD)
            background = cardBg(stroke = cyan, fill = panelAlt, radius = 8)
            layoutParams = LinearLayout.LayoutParams(0, dp(46), 0.7f)
            setOnClickListener {
                if (!FoxVoiceService.isRunning) {
                    toggleService()
                } else {
                    startService(Intent(this@MainActivity, FoxVoiceService::class.java).setAction(FoxVoiceService.ACTION_LISTEN_NOW))
                }
            }
        }
        btnRow.addView(startStopBtn)
        btnRow.addView(listenBtn)
        root.addView(btnRow)

        // Live Console Log
        val logCard = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            background = cardBg()
            setPadding(dp(10), dp(8), dp(10), dp(8))
            layoutParams = LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT,
                0,
                1f
            ).apply { topMargin = dp(10) }
        }
        logCard.addView(sectionLabel("ACTIVITY LOG"))
        logScroll = ScrollView(this).apply {
            layoutParams = LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT,
                0,
                1f
            )
        }
        logView = TextView(this).apply {
            setTextColor(Color.parseColor("#CFDBE8"))
            textSize = 11f
            typeface = Typeface.MONOSPACE
            setLineSpacing(dp(2).toFloat(), 1f)
        }
        logScroll.addView(logView)
        logCard.addView(logScroll)
        root.addView(logCard)

        // Manual test input bar
        val inputRow = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            background = cardBg(stroke = cyan, fill = panel, radius = 8)
            setPadding(dp(10), dp(2), dp(4), dp(2))
            layoutParams = LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT,
                LinearLayout.LayoutParams.WRAP_CONTENT
            ).apply { topMargin = dp(10) }
        }
        cmdInput = EditText(this).apply {
            hint = "Test command (e.g. open whatsapp)"
            setHintTextColor(muted)
            setTextColor(textCol)
            background = null
            textSize = 13f
            typeface = Typeface.MONOSPACE
            setSingleLine(true)
            layoutParams = LinearLayout.LayoutParams(0, dp(42), 1f)
        }
        val execBtn = Button(this).apply {
            text = "EXEC"
            setTextColor(cyan)
            textSize = 11f
            typeface = Typeface.create(Typeface.MONOSPACE, Typeface.BOLD)
            background = cardBg(stroke = cyan, fill = Color.parseColor("#0C4257"), radius = 6)
            layoutParams = LinearLayout.LayoutParams(dp(64), dp(36))
            setOnClickListener {
                val cmd = cmdInput.text.toString().trim()
                if (cmd.isNotEmpty()) {
                    cmdInput.setText("")
                    appendLog("[YOU] $cmd")
                    val res = engine.execute(cmd)
                    appendLog("[${res.tag}] ${res.message}")
                }
            }
        }
        inputRow.addView(cmdInput)
        inputRow.addView(execBtn)
        root.addView(inputRow)

        return root
    }

    private fun sectionLabel(text: String): TextView = TextView(this).apply {
        this.text = text
        setTextColor(cyan)
        textSize = 10f
        typeface = Typeface.create(Typeface.MONOSPACE, Typeface.BOLD)
        setPadding(0, 0, 0, dp(6))
    }

    private fun permRow(parent: LinearLayout, label: String, onClick: () -> Unit): TextView {
        val row = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            setPadding(0, dp(3), 0, dp(3))
        }
        val badge = TextView(this).apply {
            text = "OFF"
            setTextColor(crimson)
            textSize = 10f
            typeface = Typeface.create(Typeface.MONOSPACE, Typeface.BOLD)
            layoutParams = LinearLayout.LayoutParams(dp(42), LinearLayout.LayoutParams.WRAP_CONTENT)
        }
        val name = TextView(this).apply {
            text = label
            setTextColor(textCol)
            textSize = 11f
            typeface = Typeface.MONOSPACE
            layoutParams = LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f)
        }
        val btn = Button(this).apply {
            text = "GRANT"
            setTextColor(cyan)
            textSize = 10f
            typeface = Typeface.create(Typeface.MONOSPACE, Typeface.BOLD)
            background = cardBg(stroke = border, fill = panelAlt, radius = 6)
            layoutParams = LinearLayout.LayoutParams(dp(72), dp(32))
            setOnClickListener { onClick() }
        }
        row.addView(badge)
        row.addView(name)
        row.addView(btn)
        parent.addView(row)
        return badge
    }

    private fun refreshState() {
        val hasMic = checkSelfPermission(Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED
        val hasOverlay = Settings.canDrawOverlays(this)
        val hasA11y = FoxAccessibilityService.isEnabled()

        permMicLbl.text = if (hasMic) "OK" else "OFF"
        permMicLbl.setTextColor(if (hasMic) emerald else crimson)
        permOverlayLbl.text = if (hasOverlay) "OK" else "OFF"
        permOverlayLbl.setTextColor(if (hasOverlay) emerald else crimson)
        permA11yLbl.text = if (hasA11y) "OK" else "OFF"
        permA11yLbl.setTextColor(if (hasA11y) emerald else crimson)

        if (FoxVoiceService.isRunning) {
            statusLbl.text = "ACTIVE · LISTENING FOR 'HEY FOX'"
            statusLbl.setTextColor(emerald)
            startStopBtn.text = "STOP FOX CORE"
            startStopBtn.setTextColor(crimson)
            startStopBtn.background = cardBg(stroke = crimson, fill = Color.parseColor("#47181F"), radius = 8)
        } else {
            statusLbl.text = "STANDBY · OFF"
            statusLbl.setTextColor(muted)
            startStopBtn.text = "START FOX CORE"
            startStopBtn.setTextColor(Color.parseColor("#04131C"))
            startStopBtn.background = cardBg(stroke = cyan, fill = cyan, radius = 8)
        }
    }

    private fun toggleService() {
        if (FoxVoiceService.isRunning) {
            startService(Intent(this, FoxVoiceService::class.java).setAction(FoxVoiceService.ACTION_STOP))
            statusLbl.postDelayed({ refreshState() }, 250)
            return
        }
        if (checkSelfPermission(Manifest.permission.RECORD_AUDIO) != PackageManager.PERMISSION_GRANTED) {
            toast("Grant Microphone permission first.")
            requestPermissions(arrayOf(Manifest.permission.RECORD_AUDIO), 101)
            return
        }
        val intent = Intent(this, FoxVoiceService::class.java).setAction(FoxVoiceService.ACTION_START)
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            startForegroundService(intent)
        } else {
            startService(intent)
        }
        statusLbl.postDelayed({ refreshState() }, 300)
    }

    private fun appendLog(line: String) {
        val ts = SimpleDateFormat("HH:mm:ss", Locale.getDefault()).format(Date())
        logView.append("$ts $line\n")
        logScroll.post { logScroll.fullScroll(ScrollView.FOCUS_DOWN) }
    }

    private fun toast(msg: String) {
        Toast.makeText(this, msg, Toast.LENGTH_SHORT).show()
    }
}
