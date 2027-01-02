package com.fox.assistant

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Intent
import android.graphics.Color
import android.graphics.PixelFormat
import android.graphics.Typeface
import android.graphics.drawable.GradientDrawable
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.IBinder
import android.os.Looper
import android.provider.Settings
import android.speech.RecognitionListener
import android.speech.RecognizerIntent
import android.speech.SpeechRecognizer
import android.speech.tts.TextToSpeech
import android.view.Gravity
import android.view.MotionEvent
import android.view.View
import android.view.WindowManager
import android.widget.ImageView
import android.widget.LinearLayout
import android.widget.TextView
import java.util.Locale
import kotlin.math.abs

/**
 * Foreground service running always-on "Hey Fox" wake-word recognition
 * paired with a minimalist, stealthy, draggable floating mic HUD pill.
 */
class FoxVoiceService : Service(), TextToSpeech.OnInitListener {

    companion object {
        const val ACTION_START = "com.fox.assistant.START"
        const val ACTION_STOP = "com.fox.assistant.STOP"
        const val ACTION_LISTEN_NOW = "com.fox.assistant.LISTEN_NOW"
        const val ACTION_LOG = "com.fox.assistant.LOG"
        const val EXTRA_LOG_LINE = "line"
        private const val CHANNEL_ID = "fox_voice_channel"
        private const val NOTIF_ID = 4201

        @Volatile
        var isRunning = false
            private set
    }

    private val handler = Handler(Looper.getMainLooper())
    private lateinit var engine: CommandEngine
    private var tts: TextToSpeech? = null
    private var ttsReady = false
    private var recognizer: SpeechRecognizer? = null
    private var windowManager: WindowManager? = null

    private var overlayView: LinearLayout? = null
    private var statusDot: View? = null
    private var statusLabel: TextView? = null
    private var overlayParams: WindowManager.LayoutParams? = null

    private var awaitingCommand = false
    private var isSpeaking = false
    private var destroyed = false
    private val collapseRunnable = Runnable { collapsePill() }

    override fun onCreate() {
        super.onCreate()
        isRunning = true
        engine = CommandEngine(this)
        tts = TextToSpeech(this, this)
        createNotificationChannel()
        startForeground(NOTIF_ID, buildNotification("STANDBY · SAY 'HEY FOX'"))
        if (Settings.canDrawOverlays(this)) {
            showMinimalOverlay()
        }
        setupRecognizer()
        startListeningCycle()
        emitLog("[SYS] Fox voice core armed.")
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        when (intent?.action) {
            ACTION_STOP -> {
                stopSelf()
                return START_NOT_STICKY
            }
            ACTION_LISTEN_NOW -> {
                awaitingCommand = true
                showPillStatus("LISTEN", "#00D4FF", autoCollapse = false)
                restartListening(delayMs = 100)
            }
        }
        return START_STICKY
    }

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onInit(status: Int) {
        if (status == TextToSpeech.SUCCESS) {
            tts?.language = Locale.US
            // Match PC Fox voice profile (calm, clear ~148 wpm, neutral-warm pitch)
            tts?.setSpeechRate(0.90f)
            tts?.setPitch(0.96f)
            // Prefer an installed US English female voice (mirrors PC en-us+f3)
            val voices = tts?.voices.orEmpty()
            val match = voices.firstOrNull { v ->
                v.locale.language == "en" &&
                    v.locale.country.equals("US", ignoreCase = true) &&
                    !v.isNetworkConnectionRequired &&
                    (v.name.contains("female", ignoreCase = true) ||
                        v.name.contains("sfg", ignoreCase = true) ||
                        v.name.contains("tpf", ignoreCase = true) ||
                        v.name.contains("f3", ignoreCase = true))
            } ?: voices.firstOrNull { v ->
                v.locale.language == "en" && !v.isNetworkConnectionRequired
            }
            if (match != null) {
                tts?.voice = match
            }
            ttsReady = true
        }
    }

    override fun onDestroy() {
        destroyed = true
        isRunning = false
        handler.removeCallbacksAndMessages(null)
        try {
            recognizer?.destroy()
        } catch (_: Exception) {
        }
        recognizer = null
        try {
            tts?.stop()
            tts?.shutdown()
        } catch (_: Exception) {
        }
        removeOverlay()
        emitLog("[SYS] Fox voice core stopped.")
        super.onDestroy()
    }

    // ── Minimalist Stealth Floating Mic Pill ────────────────────────────────

    private fun dp(value: Int): Int = (value * resources.displayMetrics.density).toInt()

    private fun showMinimalOverlay() {
        windowManager = getSystemService(WINDOW_SERVICE) as WindowManager

        val container = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            setPadding(dp(9), dp(7), dp(9), dp(7))
            background = GradientDrawable().apply {
                shape = GradientDrawable.RECTANGLE
                cornerRadius = dp(22).toFloat()
                setColor(Color.parseColor("#E6080C12"))
                setStroke(dp(1), Color.parseColor("#00D4FF"))
            }
            elevation = dp(8).toFloat()
        }

        val dot = View(this).apply {
            layoutParams = LinearLayout.LayoutParams(dp(7), dp(7)).apply {
                marginEnd = dp(6)
            }
            background = GradientDrawable().apply {
                shape = GradientDrawable.OVAL
                setColor(Color.parseColor("#00E676"))
            }
        }

        val mic = ImageView(this).apply {
            setImageResource(R.drawable.ic_mic)
            layoutParams = LinearLayout.LayoutParams(dp(18), dp(18))
        }

        val label = TextView(this).apply {
            visibility = View.GONE
            setTextColor(Color.parseColor("#E6EEF6"))
            textSize = 11f
            typeface = Typeface.MONOSPACE
            maxLines = 1
            layoutParams = LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.WRAP_CONTENT,
                LinearLayout.LayoutParams.WRAP_CONTENT
            ).apply {
                marginStart = dp(7)
            }
        }

        container.addView(dot)
        container.addView(mic)
        container.addView(label)

        val type = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            WindowManager.LayoutParams.TYPE_APPLICATION_OVERLAY
        } else {
            @Suppress("DEPRECATION")
            WindowManager.LayoutParams.TYPE_PHONE
        }

        val params = WindowManager.LayoutParams(
            WindowManager.LayoutParams.WRAP_CONTENT,
            WindowManager.LayoutParams.WRAP_CONTENT,
            type,
            WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE or WindowManager.LayoutParams.FLAG_LAYOUT_NO_LIMITS,
            PixelFormat.TRANSLUCENT
        ).apply {
            gravity = Gravity.TOP or Gravity.END
            x = dp(12)
            y = dp(120)
        }

        // Draggable pill + single-tap to trigger immediate listening
        var initX = 0
        var initY = 0
        var touchX = 0f
        var touchY = 0f
        var moved = false

        container.setOnTouchListener { _, event ->
            when (event.action) {
                MotionEvent.ACTION_DOWN -> {
                    initX = params.x
                    initY = params.y
                    touchX = event.rawX
                    touchY = event.rawY
                    moved = false
                    true
                }
                MotionEvent.ACTION_MOVE -> {
                    val dx = touchX - event.rawX
                    val dy = event.rawY - touchY
                    if (abs(dx) > dp(4) || abs(dy) > dp(4)) moved = true
                    params.x = (initX + dx.toInt()).coerceAtLeast(0)
                    params.y = (initY + dy.toInt()).coerceAtLeast(dp(24))
                    try {
                        windowManager?.updateViewLayout(container, params)
                    } catch (_: Exception) {
                    }
                    true
                }
                MotionEvent.ACTION_UP -> {
                    if (!moved) {
                        awaitingCommand = true
                        showPillStatus("LISTEN", "#00D4FF", autoCollapse = false)
                        restartListening(delayMs = 80)
                    }
                    true
                }
                else -> false
            }
        }

        overlayView = container
        statusDot = dot
        statusLabel = label
        overlayParams = params
        try {
            windowManager?.addView(container, params)
        } catch (_: Exception) {
            overlayView = null
        }
    }

    private fun showPillStatus(text: String, hexColor: String, autoCollapse: Boolean = true) {
        handler.post {
            val c = Color.parseColor(hexColor)
            (statusDot?.background as? GradientDrawable)?.setColor(c)
            (overlayView?.background as? GradientDrawable)?.setStroke(dp(1), c)
            val short = if (text.length > 28) text.take(25) + "..." else text
            statusLabel?.text = short
            statusLabel?.visibility = View.VISIBLE
            handler.removeCallbacks(collapseRunnable)
            if (autoCollapse) {
                handler.postDelayed(collapseRunnable, 2800)
            }
        }
    }

    private fun collapsePill() {
        statusLabel?.visibility = View.GONE
        (statusDot?.background as? GradientDrawable)?.setColor(Color.parseColor("#00E676"))
        (overlayView?.background as? GradientDrawable)?.setStroke(dp(1), Color.parseColor("#1E2D40"))
    }

    private fun removeOverlay() {
        try {
            overlayView?.let { windowManager?.removeView(it) }
        } catch (_: Exception) {
        }
        overlayView = null
    }

    // ── Continuous Wake-Word & Speech Recognition Loop ──────────────────────

    private fun setupRecognizer() {
        if (!SpeechRecognizer.isRecognitionAvailable(this)) {
            emitLog("[ERR] Android SpeechRecognizer unavailable.")
            return
        }
        recognizer = SpeechRecognizer.createSpeechRecognizer(this).apply {
            setRecognitionListener(object : RecognitionListener {
                override fun onReadyForSpeech(params: Bundle?) {}
                override fun onBeginningOfSpeech() {}
                override fun onRmsChanged(rmsdB: Float) {}
                override fun onBufferReceived(buffer: ByteArray?) {}
                override fun onEndOfSpeech() {}
                override fun onPartialResults(partialResults: Bundle?) {}
                override fun onEvent(eventType: Int, params: Bundle?) {}

                override fun onError(error: Int) {
                    if (destroyed) return
                    val delay = when (error) {
                        SpeechRecognizer.ERROR_RECOGNIZER_BUSY -> 1200L
                        SpeechRecognizer.ERROR_INSUFFICIENT_PERMISSIONS -> 4000L
                        else -> 550L
                    }
                    restartListening(delay)
                }

                override fun onResults(results: Bundle?) {
                    if (destroyed) return
                    val list = results?.getStringArrayList(SpeechRecognizer.RESULTS_RECOGNITION)
                    val utterance = list?.firstOrNull()?.trim().orEmpty()
                    if (utterance.isNotEmpty()) {
                        handleUtterance(utterance)
                    }
                    restartListening(delayMs = if (isSpeaking) 1400L else 450L)
                }
            })
        }
    }

    private fun handleUtterance(utterance: String) {
        if (awaitingCommand) {
            awaitingCommand = false
            runCommand(utterance)
            return
        }
        val (woke, remainder) = engine.extractWakeCommand(utterance)
        if (!woke) return

        if (remainder.isNotEmpty()) {
            emitLog("[WAKE] > $remainder")
            runCommand(remainder)
        } else {
            awaitingCommand = true
            emitLog("[WAKE] Activated.")
            showPillStatus("AWAKE", "#00D4FF", autoCollapse = false)
            speak("Listening.")
        }
    }

    private fun runCommand(text: String) {
        emitLog("[YOU] $text")
        showPillStatus("EXEC", "#FFB300", autoCollapse = false)
        val result = engine.execute(text)
        val color = if (result.ok) "#00E676" else "#FF4D5A"
        showPillStatus("[${result.tag}] ${result.message}", color, autoCollapse = true)
        emitLog("[${result.tag}] ${result.message}")
        speak(result.message)
    }

    private fun speak(text: String) {
        if (!ttsReady) return
        isSpeaking = true
        val short = text.lineSequence().firstOrNull()?.take(160).orEmpty()
        tts?.speak(short, TextToSpeech.QUEUE_FLUSH, null, "fox-utterance")
        handler.postDelayed({ isSpeaking = false }, (short.split(" ").size * 380L).coerceIn(900L, 6000L))
    }

    private fun startListeningCycle() {
        handler.post {
            if (destroyed || isSpeaking) {
                restartListening(700L)
                return@post
            }
            val intent = Intent(RecognizerIntent.ACTION_RECOGNIZE_SPEECH).apply {
                putExtra(RecognizerIntent.EXTRA_LANGUAGE_MODEL, RecognizerIntent.LANGUAGE_MODEL_FREE_FORM)
                putExtra(RecognizerIntent.EXTRA_LANGUAGE, "en-US")
                putExtra(RecognizerIntent.EXTRA_MAX_RESULTS, 1)
                putExtra(RecognizerIntent.EXTRA_CALLING_PACKAGE, packageName)
            }
            try {
                recognizer?.startListening(intent)
            } catch (_: Exception) {
                restartListening(1200L)
            }
        }
    }

    private fun restartListening(delayMs: Long) {
        handler.removeCallbacksAndMessages("listen")
        handler.postDelayed({
            if (!destroyed) {
                try {
                    recognizer?.cancel()
                } catch (_: Exception) {
                }
                startListeningCycle()
            }
        }, delayMs)
    }

    // ── Foreground Notification & Broadcast Log ─────────────────────────────

    private fun createNotificationChannel() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            val ch = NotificationChannel(CHANNEL_ID, "Fox Voice Core", NotificationManager.IMPORTANCE_LOW).apply {
                description = "Background wake-word listener for Fox"
                setShowBadge(false)
            }
            val nm = getSystemService(NotificationManager::class.java)
            nm.createNotificationChannel(ch)
        }
    }

    private fun buildNotification(status: String): Notification {
        val openIntent = PendingIntent.getActivity(
            this, 0, Intent(this, MainActivity::class.java),
            PendingIntent.FLAG_IMMUTABLE
        )
        val listenIntent = PendingIntent.getService(
            this, 1, Intent(this, FoxVoiceService::class.java).setAction(ACTION_LISTEN_NOW),
            PendingIntent.FLAG_IMMUTABLE
        )
        val builder = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            Notification.Builder(this, CHANNEL_ID)
        } else {
            @Suppress("DEPRECATION")
            Notification.Builder(this)
        }
        return builder
            .setSmallIcon(R.drawable.ic_mic)
            .setContentTitle("FOX // CORE")
            .setContentText(status)
            .setOngoing(true)
            .setContentIntent(openIntent)
            .addAction(Notification.Action.Builder(null, "LISTEN", listenIntent).build())
            .build()
    }

    private fun emitLog(line: String) {
        sendBroadcast(Intent(ACTION_LOG).putExtra(EXTRA_LOG_LINE, line).setPackage(packageName))
    }
}
