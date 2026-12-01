from dataclasses import dataclass
import numpy as np
from .config import ModelConfig

def decode_jpeg(data: bytes) -> np.ndarray:
    """Convierte los bytes de una imagen (JPEG/PNG) en un frame BGR para YOLO."""
    import cv2  # import tardío: no hace falta para construir mensajes ni en CI

    frame = cv2.imdecode(np.frombuffer(data, dtype=np.uint8), cv2.IMREAD_COLOR) if data else None
    if frame is None:
        raise ValueError("imagen inválida")
    return frame


@dataclass
class Detection:
    class_name: str
    class_id: int
    confidence: float
    bbox_xyxy: list[float]


class BirdDetector:
    def __init__(self, cfg: ModelConfig):
        from ultralytics import YOLO  # import tardío: arranque/tests más ligeros

        self.cfg = cfg
        self.model = YOLO(cfg.weights)

    def detect(self, frame: np.ndarray) -> tuple[list[Detection], int, int]:
        if not isinstance(frame, np.ndarray) or frame.size == 0:
            raise ValueError("frame inválido")

        h, w = frame.shape[:2]

        res = self.model.predict(
            frame,
            conf=self.cfg.conf,
            classes=self.cfg.classes,
            device=self.cfg.device,
            verbose=False,
        )[0]
        dets = []
        for b in res.boxes:
            cid = int(b.cls)
            dets.append(
                Detection(
                    class_name=res.names[cid],
                    class_id=cid,
                    confidence=round(float(b.conf), 4),
                    bbox_xyxy=[round(float(v), 1) for v in b.xyxy[0].tolist()],
                )
            )
        return dets, w, h
