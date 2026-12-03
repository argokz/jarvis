"""Кто в кадре: люди, животные, машины — локально, на процессоре этого ПК (YOLOX из opencv_zoo через OpenCV DNN).

Модель — data/models/object_detection_yolox_2022nov.onnx (COCO, 80 классов). Кадр ≈ 0.1 с; смотрим только
кадры событий движения и срабатывания датчика присутствия, а не весь поток. Узнать, кто именно (Мама, кот Лаки),
— отдельно, по фото (people.py).
"""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger(__name__)

MODEL_NAME = "object_detection_yolox_2022nov.onnx"
SIZE = 640
SCORE = 0.45
NMS = 0.45
COCO = ("person", "bicycle", "car", "motorcycle", "airplane", "bus", "train", "truck", "boat", "traffic light",
        "fire hydrant", "stop sign", "parking meter", "bench", "bird", "cat", "dog", "horse", "sheep", "cow",
        "elephant", "bear", "zebra", "giraffe", "backpack", "umbrella", "handbag", "tie", "suitcase", "frisbee",
        "skis", "snowboard", "sports ball", "kite", "baseball bat", "baseball glove", "skateboard", "surfboard",
        "tennis racket", "bottle", "wine glass", "cup", "fork", "knife", "spoon", "bowl", "banana", "apple",
        "sandwich", "orange", "broccoli", "carrot", "hot dog", "pizza", "donut", "cake", "chair", "couch",
        "potted plant", "bed", "dining table", "toilet", "tv", "laptop", "mouse", "remote", "keyboard", "cell phone",
        "microwave", "oven", "toaster", "sink", "refrigerator", "book", "clock", "vase", "scissors", "teddy bear",
        "hair drier", "toothbrush")
# что важно для дома и как это назвать
WATCH = {"person": "человек", "cat": "кошка", "dog": "собака", "bird": "птица", "car": "машина",
         "truck": "грузовик", "bicycle": "велосипед", "motorcycle": "мотоцикл", "bus": "автобус"}
LIVING = {"person", "cat", "dog"}


@dataclass
class Found:
    kind: str           # person | cat | dog | …
    label: str          # по-русски
    score: float
    box: tuple[int, int, int, int]   # x, y, w, h в пикселях кадра


class Vision:
    def __init__(self, models_dir: Path):
        self.path = models_dir / MODEL_NAME
        self._net = None
        self._lock = asyncio.Lock()

    @property
    def available(self) -> bool:
        if not self.path.exists():
            return False
        try:
            import cv2  # noqa: F401
        except ImportError:
            return False
        return True

    def _load(self):
        if self._net is None:
            import cv2
            self._net = cv2.dnn.readNet(str(self.path))
        return self._net

    def detect_sync(self, jpeg: bytes) -> list[Found]:
        import cv2
        import numpy as np
        img = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)
        if img is None:
            return []
        h, w = img.shape[:2]
        r = min(SIZE / h, SIZE / w)
        pad = np.full((SIZE, SIZE, 3), 114, np.uint8)
        pad[:int(h * r), :int(w * r)] = cv2.resize(img, (int(w * r), int(h * r)), interpolation=cv2.INTER_LINEAR)
        blob = np.ascontiguousarray(pad.transpose(2, 0, 1)[None], dtype=np.float32)
        net = self._load()
        net.setInput(blob)
        out = net.forward()[0]                       # (8400, 85): cx, cy, w, h, obj, 80 классов
        grids, strides = [], []
        for s in (8, 16, 32):
            n = SIZE // s
            yv, xv = np.meshgrid(np.arange(n), np.arange(n), indexing="ij")
            grids.append(np.stack((xv, yv), 2).reshape(-1, 2))
            strides.append(np.full((n * n, 1), s))
        grid, stride = np.concatenate(grids), np.concatenate(strides)
        xy = (out[:, :2] + grid) * stride
        wh = np.exp(out[:, 2:4]) * stride
        scores = out[:, 4:5] * out[:, 5:]
        cls = scores.argmax(1)
        conf = scores[np.arange(len(cls)), cls]
        keep = conf > SCORE
        if not keep.any():
            return []
        xy, wh, cls, conf = xy[keep], wh[keep], cls[keep], conf[keep]
        boxes = [[float((x - bw / 2) / r), float((y - bh / 2) / r), float(bw / r), float(bh / r)]
                 for (x, y), (bw, bh) in zip(xy, wh)]
        idx = cv2.dnn.NMSBoxesBatched(boxes, conf.tolist(), cls.tolist(), SCORE, NMS) if boxes else []
        found = []
        for i in (idx.flatten() if hasattr(idx, "flatten") else idx):
            kind = COCO[int(cls[i])]
            if kind not in WATCH:
                continue
            x, y, bw, bh = boxes[i]
            box = (max(0, int(x)), max(0, int(y)), int(min(bw, w - max(0, x))), int(min(bh, h - max(0, y))))
            found.append(Found(kind, WATCH[kind], round(float(conf[i]), 2), box))
        return sorted(found, key=lambda f: -f.score)

    async def detect(self, jpeg: bytes) -> list[Found]:
        async with self._lock:                        # одна сеть на всех: по очереди
            return await asyncio.to_thread(self.detect_sync, jpeg)


def summary(found: list[Found]) -> list[str]:
    """[человек, человек, кошка] → ["2 человека", "кошка"]."""
    counts: dict[str, int] = {}
    for f in found:
        counts[f.label] = counts.get(f.label, 0) + 1
    out = []
    for label, n in counts.items():
        if n == 1:
            out.append(label)
        elif label == "человек":
            out.append(f"{n} человека" if n < 5 else f"{n} человек")
        else:
            out.append(f"{label} ×{n}")
    return out


def crop(jpeg: bytes, box: tuple[int, int, int, int], margin: float = 0.15, side: int = 384) -> bytes:
    """Вырезать найденного с полями и уменьшить — для узнавания по фото."""
    import cv2
    import numpy as np
    img = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)
    x, y, w, h = box
    mx, my = int(w * margin), int(h * margin)
    x0, y0 = max(0, x - mx), max(0, y - my)
    part = img[y0:y + h + my, x0:x + w + mx]
    k = side / max(part.shape[:2])
    if k < 1:
        part = cv2.resize(part, (int(part.shape[1] * k), int(part.shape[0] * k)))
    ok, buf = cv2.imencode(".jpg", part, [cv2.IMWRITE_JPEG_QUALITY, 85])
    return buf.tobytes() if ok else jpeg
