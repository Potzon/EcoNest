import subprocess

from econest_yolo import camera
from econest_yolo.camera import CaptureError, capture_jpeg
from econest_yolo.config import CameraConfig, Config, MotionConfig
from econest_yolo.motion import MotionTrigger, loop

JPEG = b"\xff\xd8\xff" + b"0" * 10


def test_trigger_fires_on_motion_and_respects_cooldown():
    t = MotionTrigger(cooldown=5)
    assert t.update(False, 0) is False
    assert t.update(True, 1) is True  # empieza el movimiento
    assert t.update(True, 2) is False  # dentro del cooldown
    assert t.update(True, 6) is True  # sigue habiendo movimiento: otra foto
    assert t.update(False, 7) is False
    assert t.update(True, 8) is False  # nuevo movimiento, pero aún en cooldown
    assert t.update(True, 11) is True


def test_loop_captures_and_publishes_once_per_motion():
    cfg = Config(motion=MotionConfig(cooldown=5, poll_interval=1))
    distances = iter([None, 10.0, 10.0, None, None])  # None = nada cerca; 10 cm < umbral
    now = iter(range(100))
    published: list[bytes] = []
    pending = [5]  # número de iteraciones

    def stop():
        pending[0] -= 1
        return pending[0] < 0

    loop(cfg, lambda: next(distances), lambda: JPEG, published.append,
         clock=lambda: next(now), sleep=lambda s: None, stop=stop)  # fmt: skip
    assert published == [JPEG]


def test_loop_survives_camera_errors():
    cfg = Config(motion=MotionConfig(cooldown=0, poll_interval=0))
    published: list[bytes] = []
    calls = iter([CaptureError("sin cámara"), JPEG])

    def capture():
        r = next(calls)
        if isinstance(r, Exception):
            raise r
        return r

    pending = [2]

    def stop():
        pending[0] -= 1
        return pending[0] < 0

    loop(cfg, lambda: 10.0, capture, published.append, sleep=lambda s: None, stop=stop)
    assert published == [JPEG]


def test_capture_rejects_non_jpeg(monkeypatch):
    def fake_run(cmd, **kw):
        assert cmd[0] == "ffmpeg" and "/dev/video0" in cmd
        return subprocess.CompletedProcess(cmd, 1, stdout=b"", stderr=b"No such device")

    monkeypatch.setattr(camera.subprocess, "run", fake_run)
    try:
        capture_jpeg(CameraConfig(v4l2convert=None))
    except CaptureError as e:
        assert "No such device" in str(e)
    else:
        raise AssertionError("debería fallar")


def test_capture_returns_jpeg(monkeypatch):
    monkeypatch.setattr(
        camera.subprocess, "run", lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, stdout=JPEG, stderr=b"")
    )
    assert capture_jpeg(CameraConfig(v4l2convert=None)) == JPEG


def _stop_after(n):
    pending = [n]

    def stop():
        pending[0] -= 1
        return pending[0] < 0

    return stop


def test_button_takes_one_photo_per_press_without_motion():
    cfg = Config(motion=MotionConfig(cooldown=5, poll_interval=0))
    buttons = iter([False, True, True, True, False, True])  # dos pulsaciones (la 1ª mantenida)
    published: list[bytes] = []
    loop(cfg, lambda: None, lambda: JPEG, published.append, clock=lambda: 0,
         sleep=lambda s: None, stop=_stop_after(6), read_button=lambda: next(buttons))  # fmt: skip
    assert published == [JPEG, JPEG]


def test_button_config_loads_and_can_be_disabled(tmp_path):
    from econest_yolo.config import load_config

    assert load_config().button.led_pin == 22 and load_config().button.button_pin == 23
    f = tmp_path / "c.yaml"
    f.write_text("button:\n  led_pin: null\n  button_pin: 5\n  led_seconds: 1.5\n")
    b = load_config(str(f)).button
    assert (b.led_pin, b.button_pin, b.led_seconds) == (None, 5, 1.5)


def test_gpio_button_and_led_with_mock_pins():
    gpiozero = __import__("pytest").importorskip("gpiozero")
    from gpiozero.pins.mock import MockFactory

    from econest_yolo.config import ButtonLedConfig
    from econest_yolo.motion import button_reader, led_flasher

    gpiozero.Device.pin_factory = MockFactory()
    try:
        cfg = ButtonLedConfig(led_seconds=0.05)
        pressed = button_reader(cfg)
        btn_pin = gpiozero.Device.pin_factory.pin(23)
        assert pressed() is False
        btn_pin.drive_low()  # el botón de Grove tira la línea a 0 al pulsarlo
        assert pressed() is True

        flash = led_flasher(cfg)
        led_pin = gpiozero.Device.pin_factory.pin(22)
        flash()
        __import__("time").sleep(0.01)
        assert led_pin.state is True
        __import__("time").sleep(0.15)
        assert led_pin.state is False  # se apaga solo
    finally:
        gpiozero.Device.pin_factory.reset()
        gpiozero.Device.pin_factory = None


def test_disabled_button_and_led_need_no_gpio():
    from econest_yolo.config import ButtonLedConfig
    from econest_yolo.motion import button_reader, led_flasher

    cfg = ButtonLedConfig(led_pin=None, button_pin=None)
    assert button_reader(cfg)() is False
    assert led_flasher(cfg)() is None
