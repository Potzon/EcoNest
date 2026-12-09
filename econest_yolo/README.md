# econest_yolo

Bird detection service for EcoNest. It receives photos over MQTT, processes them with YOLO (frozen weights), and, if it detects a bird, publishes the result (class, confidence, bounding box, and image) for Grafana to consume.

```
camera/sensor --(JPEG)--> econest/camera/image --> [econest_yolo] --(JSON)--> econest/detections --> Grafana
```

If there are no birds in the photo, nothing is published.

To store the detections and serve them to the dashboard, a second process (`uplink`) forwards each MQTT detection to the backend REST API over HTTPS. Grafana reads from the backend database, not from MQTT:

```
[econest_yolo] --> econest/detections --> [uplink] --(POST /detections + device token)--> backend --> PostgreSQL --> Grafana
                                                                  |
                                        (heartbeat cada ~60 s: POST /devices/me/status)
```

## Requirements

- Python 3.10+ (on a Raspberry Pi 5 running 64-bit Raspberry Pi OS)
- An MQTT broker (for example, Mosquitto) accessible from the Raspberry Pi
- YOLO11n weights pretrained on COCO (`yolo11n.pt`), without training or modification

## Installation

From the repository root:

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

On the Raspberry Pi (aarch64), `pip` installs the PyTorch wheels for ARM directly; inference runs on the CPU.

### YOLO11 weights (COCO)

The pretrained `yolo11n.pt` weights (the "nano" model, the lightest and most suitable for the available hardware) are published by Ultralytics. There are two ways to obtain them:

**Option A: automatic.** When running the service for the first time with `weights: yolo11n.pt`, Ultralytics downloads the weights to the current directory. An Internet connection is required the first time.

**Option B: manual**:

```bash
# From the repository root
wget https://github.com/ultralytics/assets/releases/download/v8.3.0/yolo11n.pt
```

The `.pt` files are listed in `.gitignore` and are not uploaded to the repository. If you store them elsewhere, specify the path in `model.weights`.

COCO has 80 classes; birds are class **14** (`bird`). The service filters for this class, so it ignores people, cars, etc. Pigeons are detected as `bird`.

## Configuration

Copy `config.example.yaml` to `config.yaml` (the real configuration file is listed in `.gitignore`):

```bash
cp config.example.yaml config.yaml
```

Tested `config.yaml` contents:

```yaml
mqtt:
  host: localhost
  port: 1883
  username: null
  password: null
  input_topic: econest/camera/image
  output_topic: econest/detections
model:
  weights: yolo11n.pt   # frozen COCO weights
  conf: 0.25
  classes: [14]         # COCO 14 = bird
  device: cpu
```

Adjust `mqtt.host` (and credentials, if applicable) to match the actual broker. Meaning of each key:

| Key | Default | Description |
|---|---|---|
| `mqtt.host` / `mqtt.port` | `localhost` / `1883` | MQTT broker |
| `mqtt.username` / `mqtt.password` | `null` | Credentials (optional) |
| `mqtt.input_topic` | `econest/camera/image` | Input topic (raw JPEG) |
| `mqtt.output_topic` | `econest/detections` | Output topic (JSON) |
| `model.weights` | `yolo11n.pt` | Path or name of the weights |
| `model.conf` | `0.25` | Confidence threshold |
| `backend.min_confidence` | `0.5` | Minimum confidence for a detection to be sent to the backend/Grafana (the screenshot is sent with bounding boxes drawn) |
| `model.classes` | `[14]` | Class IDs to detect (14 = `bird` in COCO) |
| `model.device` | `cpu` | Inference device |

To use custom weights trained on your dataset, change `model.weights` and `model.classes`; no code changes are required.

## Dataset
Example dataset: "https://universe.roboflow.com/wiings/pigeon-mg46t/dataset/1"

It is only used to test inference (not for training): with the frozen YOLOv11 COCO weights, `yolo11n.pt` detects a `bird` in all 74 validation images.

## Usage

Service:

```bash
python -m econest_yolo --config config.yaml
```

Local test with an image, without a broker:

```bash
python scripts/detect_file.py foto.jpg --config config.yaml
```

Test with the broker:

```bash
mosquitto_sub -t econest/detections
mosquitto_pub -t econest/camera/image -f foto.jpg
```

## Sending detections to the backend (uplink)

1. Register the device once (see `backend/README.md`) and keep the token it returns.
2. Fill in the `backend` section of `config.yaml` (`url`, `device_id`) and export the token. Do not write the token in the YAML:

```bash
export ECONEST_DEVICE_TOKEN=...
python -m econest_yolo.uplink --config config.yaml
```

The uplink adapts the message to the backend contract: `bbox_xyxy` becomes `bbox = [x, y, w, h]` and `image_b64` becomes `screenshot`. It does **not** send `count` or `location`: the backend derives them from the detections and from the registered device. If the backend is unreachable or answers 5xx/429, it retries with exponential backoff (up to 60 s) and keeps at most `backend.queue_size` pending detections in memory (they are lost if the process restarts). A 4xx answer (bad token, invalid payload) is logged and not retried. If `backend.url` is not set, nothing is sent and the service works as before.

The Raspberry Pi clock must be synchronised (NTP): the backend rejects timestamps more than 5 minutes in the future.

## Heartbeat (device status)

The uplink also starts a background heartbeat thread that POSTs the Pi's system metrics to `POST /devices/me/status` every `backend.heartbeat_interval` seconds (default 60 s; the backend considers a device `online` if its last heartbeat is under 180 s). Metrics sent: `cpu_temp_c`, `load_1m`, `mem_used_pct`, `disk_used_pct`, `uptime_s` — each one is optional and skipped if it cannot be read. They appear in `GET /devices` and `GET /devices/{id}/status`, ready to graph in Grafana.

To run the heartbeat as its own process (e.g. if you run the uplink elsewhere):

```bash
python -m econest_yolo.heartbeat --config config.yaml
```

## Message contract

**Input** (`mqtt.input_topic`): the payload is the JPEG itself, in bytes.

**Output** (`mqtt.output_topic`): JSON.

```json
{
  "timestamp": "2026-11-12T10:30:00+00:00",
  "image_width": 640,
  "image_height": 480,
  "detections": [
    {
      "class": "bird",
      "class_id": 14,
      "confidence": 0.87,
      "bbox_xyxy": [120.5, 80.0, 310.2, 260.7]
    }
  ],
  "image_b64": "<original JPEG in base64>"
}
```

- `bbox_xyxy`: `[x1, y1, x2, y2]` in pixels of the original image (top-left and bottom-right corners).
- `timestamp`: UTC, ISO 8601, when the image was processed.
- `image_b64`: the unannotated image; the bounding box is drawn by the consumer.

Input messages that are not valid images are discarded and recorded in the log.

## Structure

| File | Purpose |
|---|---|
| `config.py` | Loads configuration and default values |
| `detector.py` | `BirdDetector`: loads the model once and runs inference |
| `messages.py` | Builds the output JSON |
| `service.py` | MQTT client: subscription, inference, and publishing |
| `uplink.py` | Bridge MQTT -> backend REST (`POST /detections`) |
| `heartbeat.py` | System metrics -> `POST /devices/me/status` every ~60 s |
| `__main__.py` | Entry point (`python -m econest_yolo`) |

## Testing

```bash
pytest tests
```
