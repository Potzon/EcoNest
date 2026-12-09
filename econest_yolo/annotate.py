"""Dibuja los bounding boxes sobre la captura que se envía al backend."""
import base64
import logging

import cv2
import numpy as np

log = logging.getLogger("econest_yolo.annotate")

COLOR = (0, 200, 0)  # BGR


def draw_boxes(image_b64: str, detections: list[dict], quality: int = 85) -> str:
    """Devuelve la imagen (base64 JPEG) con un rectángulo y `clase conf` por detección.

    `detections` usa el formato del mensaje MQTT (`bbox_xyxy`, `class`, `confidence`).
    Si la imagen no se puede decodificar, devuelve la original.
    """
    try:
        buf = np.frombuffer(base64.b64decode(image_b64), np.uint8)
        img = cv2.imdecode(buf, cv2.IMREAD_COLOR)
        if img is None:
            raise ValueError("imagen no decodificable")
        for d in detections:
            x1, y1, x2, y2 = (int(round(v)) for v in d["bbox_xyxy"])
            cv2.rectangle(img, (x1, y1), (x2, y2), COLOR, 2)
            label = f'{d["class"]} {d["confidence"]:.2f}'
            (tw, th), base = cv2.getTextSize(label, cv2.FONT_HERSHEY_SIMPLEX, 0.5, 1)
            ty = max(y1, th + base + 2)
            cv2.rectangle(img, (x1, ty - th - base - 2), (x1 + tw + 4, ty), COLOR, -1)
            cv2.putText(img, label, (x1 + 2, ty - base - 1), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 0, 0), 1, cv2.LINE_AA)
        ok, enc = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, quality])
        if not ok:
            raise ValueError("no se pudo codificar JPEG")
        return base64.b64encode(enc.tobytes()).decode()
    except Exception as e:  # noqa: BLE001 - nunca perder la detección por el dibujo
        log.warning("no se pudieron dibujar los boxes (%s); se envía la captura original", e)
        return image_b64
