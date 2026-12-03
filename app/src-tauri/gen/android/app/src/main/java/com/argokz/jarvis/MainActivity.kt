package com.argokz.jarvis

import android.Manifest
import android.content.pm.PackageManager
import android.os.Bundle
import android.view.WindowManager
import android.webkit.JavascriptInterface
import android.webkit.WebView
import androidx.activity.enableEdgeToEdge
import androidx.core.content.ContextCompat
import androidx.core.view.ViewCompat
import androidx.core.view.WindowInsetsCompat

class MainActivity : TauriActivity() {
  private val insets = Insets()

  override fun onCreate(savedInstanceState: Bundle?) {
    enableEdgeToEdge()
    super.onCreate(savedInstanceState)
    askPermissions()
  }

  /**
   * Окно рисуется под системными панелями (edge-to-edge), но WebView до ~v136 отдаёт странице в
   * env(safe-area-inset-*) только вырез камеры, а строку состояния и нижнюю панель — нет: на планшете без
   * выреза шапка уезжала под часы. Отдаём странице настоящие отступы сами: JarvisInsets.get() → «верх,право,низ,лево»
   * в CSS-пикселях и событие jarvis:insets, когда они меняются (поворот, разделённый экран).
   */
  override fun onWebViewCreate(webView: WebView) {
    // «Назад» на пульте или телефоне: сначала страница — закрыть открытое окно (камера, плеер, меню) или
    // вернуться в «Чат»; выходим из приложения, только если страница сказала «нечего закрывать».
    // Колбэк добавлен позже обёрточного — Android вызывает его первым.
    onBackPressedDispatcher.addCallback(this, object : androidx.activity.OnBackPressedCallback(true) {
      override fun handleOnBackPressed() {
        webView.evaluateJavascript("window.__jarvisBack ? String(window.__jarvisBack()) : 'false'") { res ->
          if (res?.contains("true") != true) {
            isEnabled = false
            onBackPressedDispatcher.onBackPressed()
            isEnabled = true
          }
        }
      }
    })
    webView.addJavascriptInterface(insets, "JarvisInsets")
    webView.addJavascriptInterface(Screen(this), "JarvisScreen")
    webView.addJavascriptInterface(Notify(this), "JarvisNotify")
    ViewCompat.setOnApplyWindowInsetsListener(webView) { view, all ->
      val bars = all.getInsets(WindowInsetsCompat.Type.systemBars() or WindowInsetsCompat.Type.displayCutout())
      // Клавиатура: в режиме edge-to-edge adjustResize не сжимает окно — сжимаем сами: WebView поднимается
      // над клавиатурой, и поле ввода внизу (чат) остаётся видно. Нижнюю панель клавиатура и так закрывает.
      val ime = all.getInsets(WindowInsetsCompat.Type.ime()).bottom
      (view.parent as? android.view.View)?.let { parent ->
        if (parent.paddingBottom != ime) parent.setPadding(0, 0, 0, ime)
      }
      val d = resources.displayMetrics.density
      val bottom = if (ime > 0) 0 else bars.bottom
      insets.set(bars.top / d, bars.right / d, bottom / d, bars.left / d)
      view.post { webView.evaluateJavascript("window.dispatchEvent(new Event('jarvis:insets'))", null) }
      all
    }
    ViewCompat.requestApplyInsets(webView)
  }

  /**
   * Всё, что приложению понадобится, — сразу при запуске, одним окном системы: микрофон (🎙, громкая связь)
   * и камера (сканер QR на экране входа). Уже выданное не спрашиваем; отказ не мешает работать остальному —
   * WebView спросит ещё раз, когда страница попросит микрофон или камеру.
   */
  private fun askPermissions() {
    // у телевизора камеры нет: QR там показывают, а не сканируют — камеру не спрашиваем
    val tv = (getSystemService(UI_MODE_SERVICE) as android.app.UiModeManager).currentModeType ==
      android.content.res.Configuration.UI_MODE_TYPE_TELEVISION
    val missing = NEEDED.filter {
      !(tv && it == Manifest.permission.CAMERA) &&
        ContextCompat.checkSelfPermission(this, it) != PackageManager.PERMISSION_GRANTED
    }
    if (missing.isNotEmpty()) requestPermissions(missing.toTypedArray(), REQUEST_CODE)
  }

  /** Только четыре числа наружу — ничего больше страница через этот мост не получает. */
  class Insets {
    @Volatile private var value = "0,0,0,0"

    fun set(top: Float, right: Float, bottom: Float, left: Float) {
      value = "$top,$right,$bottom,$left"
    }

    @JavascriptInterface
    fun get(): String = value
  }

  /** Пока камеру этого устройства смотрят или записывают — экран не гаснет (иначе WebView засыпает). */
  class Screen(private val activity: MainActivity) {
    /** Телевизор: страница включает управление пультом (стрелки между кнопками) и крупный фокус. */
    @JavascriptInterface
    fun isTv(): Boolean {
      val ui = activity.getSystemService(android.content.Context.UI_MODE_SERVICE) as android.app.UiModeManager
      return ui.currentModeType == android.content.res.Configuration.UI_MODE_TYPE_TELEVISION
    }

    /**
     * Цвет значков строки состояния и нижней панели — под тему приложения, а не телефона: в тёмной теме
     * приложения на светлом телефоне часы, батарея и уведомления были чёрными на тёмном фоне.
     */
    @JavascriptInterface
    fun setDarkBars(dark: Boolean) {
      activity.runOnUiThread {
        val bars = androidx.core.view.WindowCompat.getInsetsController(activity.window, activity.window.decorView)
        bars.isAppearanceLightStatusBars = !dark
        bars.isAppearanceLightNavigationBars = !dark
      }
    }

    @JavascriptInterface
    fun keepOn(on: Boolean) {
      activity.runOnUiThread {
        if (on) activity.window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        else activity.window.clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
      }
    }
  }

  /** Страница включает и выключает системные уведомления этого устройства (служба NotifyService). */
  class Notify(private val activity: MainActivity) {
    @JavascriptInterface
    fun start(server: String, token: String) {
      if (server.startsWith("http") && token.isNotEmpty()) NotifyService.start(activity, server, token)
    }

    @JavascriptInterface
    fun stop() = NotifyService.stop(activity)

    @JavascriptInterface
    fun enabled(): Boolean = NotifyService.configured(activity)
  }

  companion object {
    private const val REQUEST_CODE = 4210
    private val NEEDED = listOf(Manifest.permission.RECORD_AUDIO, Manifest.permission.CAMERA) +
      (if (android.os.Build.VERSION.SDK_INT >= 33) listOf(Manifest.permission.POST_NOTIFICATIONS) else emptyList())
  }
}
