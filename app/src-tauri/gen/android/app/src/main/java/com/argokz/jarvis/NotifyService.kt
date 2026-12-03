package com.argokz.jarvis

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.os.Build
import android.os.IBinder
import androidx.core.app.NotificationCompat
import androidx.core.app.ServiceCompat
import org.json.JSONObject
import java.net.HttpURLConnection
import java.net.URL

/**
 * Системные уведомления Jarvis без Google: служба держит долгий опрос ядра (/notify/poll) и показывает
 * то, что ядро прислало, — камеры, будильники, подтверждения, напоминания. Работает и когда приложение
 * закрыто; Android требует при этом одно тихое постоянное уведомление «Jarvis на связи».
 * Адрес ядра и токен кладёт страница (JarvisNotify.start) — в личное хранилище приложения.
 */
class NotifyService : Service() {
  @Volatile private var running = false
  private var worker: Thread? = null

  override fun onBind(intent: Intent?): IBinder? = null

  override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
    channels(this)
    val open = PendingIntent.getActivity(this, 0, Intent(this, MainActivity::class.java),
      PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)
    val ongoing = NotificationCompat.Builder(this, CH_BG)
      .setSmallIcon(R.mipmap.ic_launcher_foreground)
      .setContentTitle("Jarvis на связи")
      .setContentText("Уведомления приходят, даже когда приложение закрыто")
      .setContentIntent(open)
      .setOngoing(true)
      .setPriority(NotificationCompat.PRIORITY_MIN)
      .build()
    val type = if (Build.VERSION.SDK_INT >= 34) ServiceInfo.FOREGROUND_SERVICE_TYPE_REMOTE_MESSAGING else 0
    ServiceCompat.startForeground(this, ONGOING_ID, ongoing, type)
    if (!running) {
      running = true
      worker = Thread({ loop() }, "jarvis-notify").also { it.start() }
    }
    return START_STICKY
  }

  override fun onDestroy() {
    running = false
    worker?.interrupt()
    super.onDestroy()
  }

  private fun loop() {
    val prefs = getSharedPreferences(PREFS, Context.MODE_PRIVATE)
    var since = -1L
    var backoff = 5_000L
    while (running) {
      val server = prefs.getString("server", "") ?: ""
      val token = prefs.getString("token", "") ?: ""
      if (server.isEmpty() || token.isEmpty()) {
        stopSelf()
        return
      }
      try {
        val conn = URL("${server.trimEnd('/')}/notify/poll?since=$since&wait=50").openConnection() as HttpURLConnection
        conn.setRequestProperty("Authorization", "Bearer $token")
        conn.connectTimeout = 15_000
        conn.readTimeout = 70_000
        val code = conn.responseCode
        if (code == 401 || code == 403) {         // доступ забрали — молчим, пока не войдут заново
          prefs.edit().remove("token").apply()
          stopSelf()
          return
        }
        if (code != 200) throw IllegalStateException("HTTP $code")
        val body = JSONObject(conn.inputStream.bufferedReader().use { it.readText() })
        val items = body.optJSONArray("items")
        if (items != null) {
          for (i in 0 until items.length()) show(items.getJSONObject(i))
        }
        since = body.optLong("last", since)
        backoff = 5_000L
      } catch (e: InterruptedException) {
        return
      } catch (e: Exception) {
        try {
          Thread.sleep(backoff)                    // нет связи (вне дома без Tailscale) — повтор, всё реже
        } catch (_: InterruptedException) {
          return
        }
        backoff = minOf(backoff * 2, 120_000L)
      }
    }
  }

  private fun show(item: JSONObject) {
    val kind = item.optString("kind", "info")
    val urgent = kind == "alarm" || kind == "confirm" || item.optInt("priority", 3) >= 5
    val open = PendingIntent.getActivity(this, item.optInt("id"), Intent(this, MainActivity::class.java),
      PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)
    val text = item.optString("text")
    val n: Notification = NotificationCompat.Builder(this, if (urgent) CH_URGENT else CH_MAIN)
      .setSmallIcon(R.mipmap.ic_launcher_foreground)
      .setContentTitle(item.optString("title", "Jarvis"))
      .setContentText(text)
      .setStyle(NotificationCompat.BigTextStyle().bigText(text))
      .setContentIntent(open)
      .setAutoCancel(true)
      .setCategory(if (kind == "alarm") NotificationCompat.CATEGORY_ALARM else NotificationCompat.CATEGORY_MESSAGE)
      .setPriority(if (urgent) NotificationCompat.PRIORITY_HIGH else NotificationCompat.PRIORITY_DEFAULT)
      .build()
    try {
      (getSystemService(NOTIFICATION_SERVICE) as NotificationManager).notify(1000 + item.optInt("id"), n)
    } catch (_: SecurityException) {
      // уведомления запрещены в настройках — показывать нечего
    }
  }

  companion object {
    const val PREFS = "jarvis_notify"
    private const val CH_BG = "jarvis_bg"
    private const val CH_MAIN = "jarvis_main"
    private const val CH_URGENT = "jarvis_urgent"
    private const val ONGOING_ID = 1

    fun channels(ctx: Context) {
      val nm = ctx.getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
      nm.createNotificationChannel(NotificationChannel(CH_BG, "Jarvis на связи", NotificationManager.IMPORTANCE_MIN))
      nm.createNotificationChannel(NotificationChannel(CH_MAIN, "Уведомления", NotificationManager.IMPORTANCE_DEFAULT))
      nm.createNotificationChannel(NotificationChannel(CH_URGENT, "Будильники и важное", NotificationManager.IMPORTANCE_HIGH))
    }

    fun start(ctx: Context, server: String, token: String) {
      ctx.getSharedPreferences(PREFS, Context.MODE_PRIVATE).edit()
        .putString("server", server).putString("token", token).apply()
      ctx.startForegroundService(Intent(ctx, NotifyService::class.java))
    }

    fun stop(ctx: Context) {
      ctx.getSharedPreferences(PREFS, Context.MODE_PRIVATE).edit().clear().apply()
      ctx.stopService(Intent(ctx, NotifyService::class.java))
    }

    fun configured(ctx: Context): Boolean {
      val p = ctx.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
      return !p.getString("server", "").isNullOrEmpty() && !p.getString("token", "").isNullOrEmpty()
    }
  }
}

/** После перезагрузки — снова на связи, если уведомления были включены. */
class BootReceiver : BroadcastReceiver() {
  override fun onReceive(ctx: Context, intent: Intent) {
    if (intent.action == Intent.ACTION_BOOT_COMPLETED && NotifyService.configured(ctx)) {
      ctx.startForegroundService(Intent(ctx, NotifyService::class.java))
    }
  }
}
