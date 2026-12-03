<script setup lang="ts">
/**
 * Сканер QR камерой устройства: ищет ссылку-приглашение с экрана владельца («Подключить мой телефон»).
 * Декодер (jsQR) грузится только здесь — в остальном приложении его нет.
 */
import { onMounted, onUnmounted, ref } from "vue";

const emit = defineEmits<{ found: [text: string]; close: [] }>();
const video = ref<HTMLVideoElement | null>(null);
const error = ref("");
let stream: MediaStream | null = null;
let timer: ReturnType<typeof setTimeout> | undefined;
let stopped = false;

function stop() {
  stopped = true;
  clearTimeout(timer);
  stream?.getTracks().forEach((t) => t.stop());
  stream = null;
}

onMounted(async () => {
  try {
    if (!navigator.mediaDevices?.getUserMedia) throw new Error("камера на этом устройстве недоступна");
    const [{ default: jsQR }, media] = await Promise.all([
      import("jsqr"),
      navigator.mediaDevices.getUserMedia({ video: { facingMode: "environment" }, audio: false }),
    ]);
    stream = media;
    if (stopped || !video.value) return stop();
    video.value.srcObject = stream;
    await video.value.play();
    const canvas = document.createElement("canvas");
    const ctx = canvas.getContext("2d", { willReadFrequently: true });
    const tick = () => {
      if (stopped || !video.value || !ctx) return;
      const v = video.value;
      if (v.videoWidth) {
        // кадр уменьшаем до ~640 px по большей стороне: QR с экрана читается, а телефон не греется
        const k = Math.min(1, 640 / Math.max(v.videoWidth, v.videoHeight));
        canvas.width = Math.round(v.videoWidth * k);
        canvas.height = Math.round(v.videoHeight * k);
        ctx.drawImage(v, 0, 0, canvas.width, canvas.height);
        const img = ctx.getImageData(0, 0, canvas.width, canvas.height);
        const code = jsQR(img.data, img.width, img.height, { inversionAttempts: "dontInvert" });
        if (code?.data) {
          stop();
          emit("found", code.data);
          return;
        }
      }
      timer = setTimeout(tick, 150);
    };
    tick();
  } catch (e) {
    stop();
    const name = e instanceof DOMException ? e.name : "";
    error.value = name === "NotAllowedError"
      ? "Нет доступа к камере: разрешите его в настройках телефона (Приложения → Jarvis → Права)."
      : `Камера не открылась: ${e instanceof Error ? e.message : e}`;
  }
});
onUnmounted(stop);
</script>

<template>
  <div class="scanner">
    <video ref="video" muted playsinline aria-label="Камера: наведите на QR-код"></video>
    <div class="frame" aria-hidden="true"></div>
    <div class="small hint">Наведите камеру на QR-код на экране компьютера</div>
    <div v-if="error" class="err small" role="alert">{{ error }}</div>
    <button class="small" type="button" @click="stop(); emit('close')">Отмена</button>
  </div>
</template>

<style scoped>
.scanner { position: relative; display: flex; flex-direction: column; gap: 8px; }
video { width: 100%; aspect-ratio: 1; object-fit: cover; border-radius: 14px; background: #000; }
.frame { position: absolute; top: 15%; left: 15%; width: 70%; aspect-ratio: 1; border: 3px solid var(--accent); border-radius: 16px; pointer-events: none; }
.hint { color: var(--muted); text-align: center; }
.err { color: var(--danger); }
</style>
