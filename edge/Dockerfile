# Imagen única para los servicios del borde (motion, detector y uplink).
# Se construye desde la raíz del repo: ver docker-compose.yml (context: ..).
FROM python:3.12-slim-bookworm

# ffmpeg: captura de la webcam. libv4l-0: v4l2convert.so para la QuickCam (LD_PRELOAD).
# libgl1/libglib2.0-0: los necesita opencv-python (dependencia de ultralytics).
RUN apt-get update && apt-get install -y --no-install-recommends \
        ffmpeg gcc libc6-dev make python3-dev libv4l-0 libgl1 libglib2.0-0 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# PyTorch solo CPU: evita bajar CUDA (varios GB) y en la Pi la inferencia va por CPU.
RUN pip install --no-cache-dir torch torchvision --index-url https://download.pytorch.org/whl/cpu

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt gpiozero lgpio

COPY econest_yolo ./econest_yolo

# Pesos de YOLO y ajustes de Ultralytics en un volumen: no se descargan en cada recreación.
ENV YOLO_CONFIG_DIR=/data/ultralytics PYTHONUNBUFFERED=1
VOLUME /data
WORKDIR /data
ENV PYTHONPATH=/app

CMD ["python", "-m", "econest_yolo", "--config", "/app/config.yaml"]
