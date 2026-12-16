package com.aflahafi.kuttichathan

import android.Manifest
import android.annotation.SuppressLint
import android.content.Intent
import android.content.pm.PackageManager
import android.graphics.Color
import android.graphics.Typeface
import android.graphics.drawable.GradientDrawable
import android.net.Uri
import android.net.http.SslError
import android.os.Build
import android.os.Bundle
import android.speech.RecognitionListener
import android.speech.RecognizerIntent
import android.speech.SpeechRecognizer
import android.util.TypedValue
import android.view.Gravity
import android.view.View
import android.webkit.PermissionRequest
import android.webkit.SslErrorHandler
import android.webkit.ValueCallback
import android.webkit.WebChromeClient
import android.webkit.WebResourceRequest
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.Button
import android.widget.FrameLayout
import android.widget.ImageView
import android.widget.LinearLayout
import android.widget.TextView
import android.widget.Toast
import androidx.activity.OnBackPressedCallback
import androidx.activity.result.contract.ActivityResultContracts
import androidx.appcompat.app.AlertDialog
import androidx.appcompat.app.AppCompatActivity
import androidx.core.content.ContextCompat
import androidx.webkit.ScriptHandler
import androidx.webkit.WebViewCompat
import androidx.webkit.WebViewFeature
import com.google.mlkit.vision.barcode.common.Barcode
import com.google.mlkit.vision.codescanner.GmsBarcodeScannerOptions
import com.google.mlkit.vision.codescanner.GmsBarcodeScanning
import org.json.JSONObject
import java.net.HttpURLConnection
import java.net.URL
import java.security.MessageDigest
import javax.net.ssl.SSLException
import kotlin.concurrent.thread

/**
 * Kuttichathan phone app.
 *
 * Pairing: scan the QR from the laptop's Remote Control window. It carries the
 * laptop's LAN address, a one-time key and (if the laptop is on Tailscale) its
 * Tailscale address. Both addresses are saved; on every start the app uses
 * whichever one answers, so it works at home and away.
 *
 * The app only ever loads the laptop's own pages. Any other link opens in the
 * phone's browser instead. Voice uses Android's speech recogniser (Malayalam
 * by default, long-press for English) and types the result into the chat.
 */
class MainActivity : AppCompatActivity() {

    private val prefs by lazy { getSharedPreferences("chathan", MODE_PRIVATE) }
    private lateinit var root: FrameLayout
    private lateinit var web: WebView
    private lateinit var pairView: View
    private lateinit var micBtn: TextView
    private var tokenScript: ScriptHandler? = null
    private var fileCallback: ValueCallback<Array<Uri>>? = null
    private var recognizer: SpeechRecognizer? = null
    private var pendingMediaRequest: PermissionRequest? = null

    private val pickFiles = registerForActivityResult(
        ActivityResultContracts.StartActivityForResult()
    ) { res ->
        val uris = WebChromeClient.FileChooserParams.parseResult(res.resultCode, res.data)
        fileCallback?.onReceiveValue(uris)
        fileCallback = null
    }

    private val askMic = registerForActivityResult(ActivityResultContracts.RequestPermission()) { ok ->
        pendingMediaRequest?.let { req ->
            if (ok) req.grant(arrayOf(PermissionRequest.RESOURCE_AUDIO_CAPTURE)) else req.deny()
            pendingMediaRequest = null
        }
        if (!ok) toast("Mic permission വേണം (needed for voice)")
    }

    // ── lifecycle ────────────────────────────────────────────────────────────

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        root = FrameLayout(this).apply { setBackgroundColor(BG) }
        web = makeWebView()
        pairView = makePairView()
        micBtn = makeMicButton()
        root.addView(web, FrameLayout.LayoutParams(-1, -1))
        root.addView(pairView, FrameLayout.LayoutParams(-1, -1))
        root.addView(micBtn, FrameLayout.LayoutParams(dp(64), dp(64)).apply {
            gravity = Gravity.BOTTOM or Gravity.END
            setMargins(0, 0, dp(18), dp(96))
        })
        setContentView(root)

        onBackPressedDispatcher.addCallback(this, object : OnBackPressedCallback(true) {
            override fun handleOnBackPressed() {
                if (web.visibility == View.VISIBLE && web.canGoBack()) web.goBack()
                else if (isPaired()) showMenu()
                else finish()
            }
        })

        if (isPaired()) connect(null) else showPair()
    }

    override fun onDestroy() {
        recognizer?.destroy()
        web.destroy()
        super.onDestroy()
    }

    // ── pairing ──────────────────────────────────────────────────────────────

    private fun isPaired() = !prefs.getString("lan", null).isNullOrEmpty() ||
        !prefs.getString("ts", null).isNullOrEmpty()

    private fun showPair() {
        pairView.visibility = View.VISIBLE
        web.visibility = View.GONE
        micBtn.visibility = View.GONE
    }

    private fun scanQr() {
        val opts = GmsBarcodeScannerOptions.Builder()
            .setBarcodeFormats(Barcode.FORMAT_QR_CODE).build()
        GmsBarcodeScanning.getClient(this, opts).startScan()
            .addOnSuccessListener { code -> onQr(code.rawValue ?: "") }
            .addOnFailureListener { e -> toast("Scan failed: ${e.message}") }
    }

    private fun onQr(text: String) {
        val uri = Uri.parse(text.trim())
        val key = uri.getQueryParameter("key")
        val host = uri.host
        if (uri.path?.endsWith("/auto-login") != true || key.isNullOrEmpty() || host.isNullOrEmpty()) {
            toast("ഇത് Kuttichathan pairing QR അല്ല (not a pairing QR)")
            return
        }
        val scheme = uri.scheme ?: "http"
        val port = if (uri.port > 0) uri.port else if (scheme == "https") 443 else 80
        val ts = uri.getQueryParameter("ts")
        prefs.edit()
            .putString("lan", "$scheme://$host:$port")
            .putString("ts", if (ts.isNullOrEmpty()) "" else "$scheme://$ts:$port")
            .remove("device_token")
            .apply()
        connect("/auto-login?key=" + Uri.encode(key))
    }

    private fun showMenu() {
        AlertDialog.Builder(this)
            .setTitle("Kuttichathan")
            .setItems(arrayOf("🔄  Reload", "🔗  Pair again (scan new QR)", "🚪  Exit")) { _, which ->
                when (which) {
                    0 -> connect(null)
                    1 -> { prefs.edit().clear().apply(); showPair() }
                    else -> finish()
                }
            }.show()
    }

    // ── connecting ───────────────────────────────────────────────────────────

    /** Find which saved address answers (LAN first, then Tailscale) and open it. */
    private fun connect(path: String?) {
        val candidates = listOfNotNull(
            prefs.getString("lan", null)?.takeIf { it.isNotEmpty() },
            prefs.getString("ts", null)?.takeIf { it.isNotEmpty() },
        )
        pairView.visibility = View.GONE
        web.visibility = View.VISIBLE
        micBtn.visibility = View.VISIBLE
        web.loadDataWithBaseURL(null, statusHtml("ചാത്തനെ വിളിക്കുന്നു…<br><small>Connecting to your laptop</small>"),
            "text/html", "utf-8", null)
        thread {
            val base = candidates.firstOrNull { reachable(it) }
            runOnUiThread {
                if (base == null) {
                    web.loadDataWithBaseURL(null, statusHtml(
                        "Laptop കിട്ടുന്നില്ല 😴<br><small>Is Kuttichathan running on the laptop? " +
                            "Away from home, Tailscale must be ON on both devices.<br><br>" +
                            "Press back for the menu.</small>"), "text/html", "utf-8", null)
                } else {
                    installTokenScript(candidates)
                    web.loadUrl(base + (path ?: "/login"))
                }
            }
        }
    }

    private fun reachable(base: String): Boolean = try {
        val c = URL("$base/login").openConnection() as HttpURLConnection
        c.connectTimeout = 2500
        c.readTimeout = 2500
        c.instanceFollowRedirects = false
        val code = c.responseCode
        c.disconnect()
        code in 200..399
    } catch (_: SSLException) {
        true                    // self-signed HTTPS: it answered; the WebView checks the cert
    } catch (_: Exception) {
        false
    }

    /**
     * The dashboard remembers a paired phone through a device token in the
     * page's localStorage, which is per address. This puts the same token on
     * both the LAN and the Tailscale address, so switching networks does not
     * mean pairing again. Only those two origins ever receive it.
     */
    private fun installTokenScript(bases: List<String>) {
        tokenScript?.remove()
        tokenScript = null
        val tok = prefs.getString("device_token", null) ?: return
        if (!WebViewFeature.isFeatureSupported(WebViewFeature.DOCUMENT_START_SCRIPT)) return
        val js = "try{if(!localStorage.getItem('jarvis_device_token'))" +
            "localStorage.setItem('jarvis_device_token'," + JSONObject.quote(tok) + ")}catch(e){}"
        tokenScript = WebViewCompat.addDocumentStartJavaScript(web, js, bases.toSet())
    }

    private fun captureToken() {
        web.evaluateJavascript("localStorage.getItem('jarvis_device_token')") { v ->
            val t = v?.trim('"')
            if (!t.isNullOrEmpty() && t != "null" && t != prefs.getString("device_token", null)) {
                prefs.edit().putString("device_token", t).apply()
            }
        }
    }

    private fun allowedHosts(): Set<String> = listOfNotNull(
        prefs.getString("lan", null), prefs.getString("ts", null)
    ).mapNotNull { Uri.parse(it).host }.toSet()

    // ── WebView ──────────────────────────────────────────────────────────────

    @SuppressLint("SetJavaScriptEnabled")
    private fun makeWebView(): WebView = WebView(this).apply {
        setBackgroundColor(BG)
        settings.javaScriptEnabled = true
        settings.domStorageEnabled = true
        settings.mediaPlaybackRequiresUserGesture = false
        settings.allowFileAccess = false
        settings.allowContentAccess = false

        webViewClient = object : WebViewClient() {
            override fun shouldOverrideUrlLoading(view: WebView, req: WebResourceRequest): Boolean {
                val host = req.url.host ?: return true
                if (host in allowedHosts()) return false
                startActivity(Intent(Intent.ACTION_VIEW, req.url))   // other sites: phone browser
                return true
            }

            override fun onPageFinished(view: WebView, url: String) {
                if (Uri.parse(url).host in allowedHosts()) captureToken()
            }

            override fun onReceivedSslError(view: WebView, handler: SslErrorHandler, error: SslError) {
                // Trust on first use: the laptop's self-signed certificate is
                // remembered the first time; a different one later is refused.
                val host = Uri.parse(error.url).host
                val fp = if (Build.VERSION.SDK_INT >= 29) error.certificate.x509Certificate?.encoded?.let {
                    MessageDigest.getInstance("SHA-256").digest(it).joinToString("") { b -> "%02x".format(b) }
                } else null
                if (host == null || host !in allowedHosts() || fp == null) { handler.cancel(); return }
                val saved = prefs.getString("fp_$host", null)
                if (saved == null) { prefs.edit().putString("fp_$host", fp).apply(); handler.proceed() }
                else if (saved == fp) handler.proceed()
                else { handler.cancel(); toast("Laptop certificate changed — pair again") }
            }
        }

        webChromeClient = object : WebChromeClient() {
            override fun onPermissionRequest(request: PermissionRequest) {
                val host = request.origin.host
                if (host !in allowedHosts() ||
                    !request.resources.contains(PermissionRequest.RESOURCE_AUDIO_CAPTURE)) {
                    request.deny(); return
                }
                if (hasMic()) request.grant(arrayOf(PermissionRequest.RESOURCE_AUDIO_CAPTURE))
                else { pendingMediaRequest = request; askMic.launch(Manifest.permission.RECORD_AUDIO) }
            }

            override fun onShowFileChooser(
                view: WebView, cb: ValueCallback<Array<Uri>>, params: FileChooserParams
            ): Boolean {
                fileCallback?.onReceiveValue(null)
                fileCallback = cb
                return try { pickFiles.launch(params.createIntent()); true }
                catch (_: Exception) { fileCallback = null; false }
            }
        }
    }

    // ── native voice ─────────────────────────────────────────────────────────

    private fun hasMic() = ContextCompat.checkSelfPermission(this, Manifest.permission.RECORD_AUDIO) ==
        PackageManager.PERMISSION_GRANTED

    private fun listen(lang: String) {
        if (!hasMic()) { askMic.launch(Manifest.permission.RECORD_AUDIO); return }
        if (!SpeechRecognizer.isRecognitionAvailable(this)) { toast("Speech recognition not available"); return }
        val r = recognizer ?: SpeechRecognizer.createSpeechRecognizer(this).also { recognizer = it }
        r.setRecognitionListener(object : RecognitionListener {
            override fun onReadyForSpeech(p: Bundle?) { setMicActive(true) }
            override fun onResults(b: Bundle) {
                setMicActive(false)
                val text = b.getStringArrayList(SpeechRecognizer.RESULTS_RECOGNITION)?.firstOrNull()
                if (!text.isNullOrBlank()) sendText(text)
            }
            override fun onError(e: Int) {
                setMicActive(false)
                if (e != SpeechRecognizer.ERROR_NO_MATCH) toast("Mic error ($e)")
            }
            override fun onBeginningOfSpeech() {}
            override fun onRmsChanged(v: Float) { micBtn.scaleX = 1f + (v.coerceIn(0f, 10f) / 40f); micBtn.scaleY = micBtn.scaleX }
            override fun onBufferReceived(b: ByteArray?) {}
            override fun onEndOfSpeech() {}
            override fun onPartialResults(b: Bundle?) {}
            override fun onEvent(t: Int, b: Bundle?) {}
        })
        r.startListening(Intent(RecognizerIntent.ACTION_RECOGNIZE_SPEECH).apply {
            putExtra(RecognizerIntent.EXTRA_LANGUAGE_MODEL, RecognizerIntent.LANGUAGE_MODEL_FREE_FORM)
            putExtra(RecognizerIntent.EXTRA_LANGUAGE, lang)
        })
        toast(if (lang.startsWith("ml")) "പറഞ്ഞോളൂ… (Malayalam)" else "Speak… (English)")
    }

    /** Put the words in the dashboard's chat box and press its Send. */
    private fun sendText(text: String) {
        val js = "(function(t){var i=document.getElementById('inp');if(!i)return 'no-input';" +
            "i.value=t;if(typeof doSend==='function'){doSend();return 'ok'}return 'no-send'})(" +
            JSONObject.quote(text) + ")"
        web.evaluateJavascript(js) { r -> if (r?.contains("ok") != true) toast("Not connected yet") }
    }

    private fun setMicActive(on: Boolean) {
        (micBtn.background as? GradientDrawable)?.setColor(if (on) PINK else GOLD)
        if (!on) { micBtn.scaleX = 1f; micBtn.scaleY = 1f }
    }

    // ── views ────────────────────────────────────────────────────────────────

    private fun makeMicButton(): TextView = TextView(this).apply {
        text = "🎤"
        setTextSize(TypedValue.COMPLEX_UNIT_SP, 26f)
        gravity = Gravity.CENTER
        background = GradientDrawable().apply { shape = GradientDrawable.OVAL; setColor(GOLD) }
        elevation = dp(8).toFloat()
        contentDescription = "Talk to Kuttichathan"
        setOnClickListener { bounce(it); listen("ml-IN") }
        setOnLongClickListener { bounce(it); listen("en-IN"); true }
        visibility = View.GONE
    }

    private fun makePairView(): View = LinearLayout(this).apply {
        orientation = LinearLayout.VERTICAL
        gravity = Gravity.CENTER
        setPadding(dp(32), dp(32), dp(32), dp(32))
        setBackgroundColor(BG)

        val face = ImageView(context).apply { setImageResource(R.drawable.ic_chathan) }
        addView(face, LinearLayout.LayoutParams(dp(180), dp(180)))
        face.animate().translationY(-dp(10).toFloat()).setDuration(900).withEndAction(object : Runnable {
            var up = false
            override fun run() {
                face.animate().translationY(if (up) -dp(10).toFloat() else 0f).setDuration(900).withEndAction(this).start()
                up = !up
            }
        }).start()

        addView(TextView(context).apply {
            text = "Kuttichathan"
            setTextColor(GOLD)
            setTextSize(TypedValue.COMPLEX_UNIT_SP, 30f)
            typeface = Typeface.DEFAULT_BOLD
            gravity = Gravity.CENTER
        })
        addView(TextView(context).apply {
            text = "ലാപ്ടോപ്പുമായി connect ചെയ്യാം\nOn the laptop: Remote Control → scan the QR"
            setTextColor(TEXT)
            setTextSize(TypedValue.COMPLEX_UNIT_SP, 15f)
            gravity = Gravity.CENTER
            setPadding(0, dp(10), 0, dp(26))
        })
        addView(Button(context).apply {
            text = "📷  QR scan ചെയ്യുക"
            isAllCaps = false
            setTextColor(BG)
            setTextSize(TypedValue.COMPLEX_UNIT_SP, 17f)
            typeface = Typeface.DEFAULT_BOLD
            background = GradientDrawable().apply { cornerRadius = dp(28).toFloat(); setColor(GOLD) }
            setPadding(dp(28), 0, dp(28), 0)
            setOnClickListener { bounce(it); scanQr() }
        }, LinearLayout.LayoutParams(-2, dp(56)))
    }

    private fun bounce(v: View) {
        v.animate().scaleX(0.88f).scaleY(0.88f).setDuration(70).withEndAction {
            v.animate().scaleX(1f).scaleY(1f).setDuration(380)
                .setInterpolator(android.view.animation.OvershootInterpolator(3f)).start()
        }.start()
    }

    private fun statusHtml(msg: String) = """
        <html><body style="background:#140B2B;color:#EFE7FF;font-family:sans-serif;
        display:flex;align-items:center;justify-content:center;height:90vh;text-align:center;font-size:20px">
        <div>$msg</div></body></html>""".trimIndent()

    private fun toast(s: String) = Toast.makeText(this, s, Toast.LENGTH_SHORT).show()
    private fun dp(v: Int) = (v * resources.displayMetrics.density).toInt()

    companion object {
        private val BG = Color.parseColor("#140B2B")
        private val GOLD = Color.parseColor("#FFC94A")
        private val PINK = Color.parseColor("#FF7EB6")
        private val TEXT = Color.parseColor("#EFE7FF")
    }
}
