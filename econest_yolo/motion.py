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
from .config import ButtonLedConfig, Config, UltrasonicConfig, load_config

log = logging.getLogger("econest_yolo.motion")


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

def ultrasonic_reader(cfg: UltrasonicConfig) -> Callable[[], float | None]:
    """Lee la distancia del Grove Ultrasonic Ranger mediante lgpio."""
    import lgpio

    chip = 0
    pin = cfg.pin

    handle = lgpio.gpiochip_open(chip)

    try:
        lgpio.gpio_claim_output(handle, pin, 0)
    except Exception:
        lgpio.gpiochip_close(handle)
        raise

    mode = "output"

    def read_distance() -> float | None:
        nonlocal mode

        # Preparar el pin como salida.
        if mode == "input":
            lgpio.gpio_free(handle, pin)
            lgpio.gpio_claim_output(handle, pin, 0)
            mode = "output"

        lgpio.gpio_write(handle, pin, 0)
        time.sleep(0.000002)

        lgpio.gpio_write(handle, pin, 1)
        time.sleep(0.000010)

        lgpio.gpio_write(handle, pin, 0)

        lgpio.gpio_free(handle, pin)
        lgpio.gpio_claim_input(handle, pin)
        mode = "input"

        timeout = 0.030
        deadline = time.monotonic() + timeout

        while lgpio.gpio_read(handle, pin) == 0:
            if time.monotonic() > deadline:
                return None

        pulse_start = time.monotonic()

        while lgpio.gpio_read(handle, pin) == 1:
            if time.monotonic() > deadline:
                return None

        pulse_end = time.monotonic()

        # Conversion
        distance = (pulse_end - pulse_start) * 17150

        if distance <= 0:
            return None

        return distance

    return read_distance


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
    read_distance: Callable[[], float | None],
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
        distance = read_distance()

        active = (
            distance is not None
            and distance < cfg.ultrasonic.threshold_cm
        )

        pressed = read_button()
        manual = pressed and not was_pressed
        was_pressed = pressed

        if manual or trigger.update(active, clock()):
            if manual:
                log.info("botón pulsado: sacando foto")
            else:
                log.info("objeto cercano (%.1f cm): sacando foto", distance)

            try:
                jpeg = capture()
            except CaptureError as e:
                log.error("no se pudo sacar la foto: %s", e)
            else:
                publish(jpeg)
                log.info(
                    "foto publicada (%d bytes) en %s",
                    len(jpeg),
                    cfg.mqtt.input_topic,
                )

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

    read_distance = ultrasonic_reader(cfg.ultrasonic)
    read_button = button_reader(cfg.button)

    log.info(
        "vigilando el sensor ultrasónico en GPIO %d (umbral: %.1f cm)",
        cfg.ultrasonic.pin,
        cfg.ultrasonic.threshold_cm,
    )
    if cfg.button.button_pin is not None:
        log.info("botón de foto manual en GPIO %d, LED en GPIO %s", cfg.button.button_pin, cfg.button.led_pin)
    try:
        loop(
            cfg,
            read_distance,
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
