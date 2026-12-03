"""Proceso principal de la Raspberry Pi: sensor de movimiento -> foto -> MQTT.

Cuando el PIR (Grove, puerto D24) detecta movimiento, saca una foto con la
webcam y la publica en `mqtt.input_topic`. A partir de ahí sigue el camino
que ya existe:

    PIR --> [motion] --(JPEG)--> econest/camera/image --> [econest_yolo]
        --(JSON)--> econest/detections --> [uplink] --> backend

    python -m econest_yolo.motion --config config.yaml

Si el PIR sigue activo (algo se queda delante), saca otra foto cada
`motion.cooldown` segundos.

Botón con LED de Grove (puerto D22, sección `button` de la config):

- Al pulsar el botón se saca una foto a mano, sin esperar al PIR.
- El LED se enciende `button.led_seconds` cada vez que el detector publica
  una detección en `mqtt.output_topic` (hay un ave delante).
"""
import argparse
import logging
import time
from collections.abc import Callable

import paho.mqtt.client as mqtt

from .camera import CaptureError, capture_jpeg
from .config import ButtonLedConfig, Config, MotionConfig, load_config

log = logging.getLogger("econest_yolo.motion")


def gpio_reader(cfg: MotionConfig) -> Callable[[], bool]:
    """Devuelve una función que lee el PIR (True = movimiento)."""
    from gpiozero import DigitalInputDevice  # import tardío: no hace falta en CI

    # pull_up=None: el PIR de Grove tiene salida activa, no necesita resistencia.
    dev = DigitalInputDevice(cfg.pin, pull_up=None, active_state=cfg.active_high)
    return lambda: bool(dev.value)


def button_reader(cfg: ButtonLedConfig) -> Callable[[], bool]:
    """Devuelve una función que lee el botón (True = pulsado); siempre False si no hay botón."""
    if cfg.button_pin is None:
        return lambda: False
    from gpiozero import Button

    if cfg.button_active_high:
        btn = Button(cfg.button_pin, pull_up=None, active_state=True)
    else:
        btn = Button(cfg.button_pin, pull_up=True)
    return lambda: bool(btn.is_pressed)


def led_flasher(cfg: ButtonLedConfig) -> Callable[[], None]:
    """Devuelve una función que enciende el LED `led_seconds` (sin bloquear)."""
    if cfg.led_pin is None:
        return lambda: None
    from gpiozero import LED

    led = LED(cfg.led_pin)
    # blink con n=1 lo enciende y lo apaga solo en un hilo de gpiozero; si llega
    # otra detección mientras está encendido, vuelve a empezar la cuenta.
    return lambda: led.blink(on_time=cfg.led_seconds, off_time=0, n=1, background=True)


class MotionTrigger:
    """Decide cuándo sacar foto: en cuanto hay movimiento y, mientras siga
    habiéndolo, como mucho una vez cada `cooldown` segundos."""

    def __init__(self, cooldown: float):
        self.cooldown = cooldown
        self.last_shot: float | None = None

    def update(self, active: bool, now: float) -> bool:
        if not active:
            return False
        if self.last_shot is not None and now - self.last_shot < self.cooldown:
            return False
        self.last_shot = now
        return True


def loop(
    cfg: Config,
    read_motion: Callable[[], bool],
    capture: Callable[[], bytes],
    publish: Callable[[bytes], None],
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
    stop: Callable[[], bool] = lambda: False,
    read_button: Callable[[], bool] = lambda: False,
) -> None:
    trigger = MotionTrigger(cfg.motion.cooldown)
    was_pressed = False
    while not stop():
        active = read_motion()
        pressed = read_button()
        manual = pressed and not was_pressed  # solo al pulsar, no mientras se mantiene
        was_pressed = pressed
        if manual or trigger.update(active, clock()):
            log.info("botón pulsado: sacando foto" if manual else "movimiento detectado: sacando foto")
            try:
                jpeg = capture()
            except CaptureError as e:
                log.error("no se pudo sacar la foto: %s", e)
            else:
                publish(jpeg)
                log.info("foto publicada (%d bytes) en %s", len(jpeg), cfg.mqtt.input_topic)
        sleep(cfg.motion.poll_interval)


def run(cfg: Config) -> None:
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
    if cfg.mqtt.username:
        client.username_pw_set(cfg.mqtt.username, cfg.mqtt.password)
    flash_led = led_flasher(cfg.button)

    def on_connect(c, userdata, flags, reason_code, properties):
        log.info("conectado a MQTT (%s)", reason_code)
        if cfg.button.led_pin is not None:
            c.subscribe(cfg.mqtt.output_topic)  # detecciones del YOLO -> LED

    def on_message(c, userdata, msg):
        log.info("ave detectada: LED encendido %.0f s", cfg.button.led_seconds)
        flash_led()

    client.on_connect = on_connect
    client.on_message = on_message
    client.connect(cfg.mqtt.host, cfg.mqtt.port)
    client.loop_start()  # hilo de red: reconecta solo si el broker se reinicia

    read_motion = gpio_reader(cfg.motion)
    read_button = button_reader(cfg.button)
    log.info("vigilando el PIR en GPIO %d", cfg.motion.pin)
    if cfg.button.button_pin is not None:
        log.info("botón de foto manual en GPIO %d, LED en GPIO %s", cfg.button.button_pin, cfg.button.led_pin)
    try:
        loop(
            cfg,
            read_motion,
            capture=lambda: capture_jpeg(cfg.camera),
            publish=lambda jpeg: client.publish(cfg.mqtt.input_topic, jpeg, qos=1),
            read_button=read_button,
        )
    except KeyboardInterrupt:
        pass
    finally:
        client.loop_stop()
        client.disconnect()


if __name__ == "__main__":
    p = argparse.ArgumentParser(description="EcoNest: PIR -> foto -> MQTT")
    p.add_argument("--config", help="ruta a config.yaml")
    args = p.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    run(load_config(args.config))
