"""Single-motor C620 bench over PCAN, with a local simulation."""
from collections import deque
from dataclasses import dataclass, field
import re
import struct
from threading import Event, Lock, Thread
from time import perf_counter as monotonic
from time import sleep

import can

BITRATE = 1_000_000
SEND_INTERVAL = 0.010
FEEDBACK_TIMEOUT = 0.100
MAX_CURRENT = 1600
MAX_RPM = 3000
MAX_TEMP = 60
DURATIONS = (100, 200, 300)
MAX_TARGET_RPM = 1000
BROWSER_TIMEOUT = 2.0
SPEED_KP = 0.6
SPEED_KI = 0.8
COMMAND = struct.Struct(">4h")
FEEDBACK = struct.Struct(">HhhBx")


class BenchError(Exception):
    pass


def command_frame(motor, raw):
    slots = [0] * 4
    slots[(motor - 1) % 4] = raw
    return can.Message(
        arbitration_id=0x200 if motor <= 4 else 0x1FF,
        is_extended_id=False,
        data=COMMAND.pack(*slots),
    )


class DemoBus:
    def __init__(self):
        self.target = 0
        self.current = 0.0
        self.rpm = 0.0
        self.angle = 2480.0
        self.next_sample = monotonic()

    def recv(self, timeout):
        now = monotonic()
        if now < self.next_sample:
            return None
        self.next_sample = now + 0.005
        self.current += (self.target * 0.92 - self.current) * 0.29
        self.rpm += (self.current * 1.1 - self.rpm) * 0.052
        self.angle = (self.angle + self.rpm * 8192 / 12000) % 8192
        return can.Message(
            arbitration_id=0x201, is_extended_id=False,
            data=FEEDBACK.pack(int(self.angle), round(self.rpm), round(self.current), 27),
        )

    def send(self, frame):
        if frame.arbitration_id == 0x200:
            self.target = COMMAND.unpack(frame.data)[0]

    def shutdown(self):
        pass


@dataclass
class Feedback:
    frame: can.Message
    angle: int
    rpm: int
    current: int
    temp: int
    last_seen: float
    arrivals: deque = field(default_factory=deque)

    def record(self, now):
        while self.arrivals and self.arrivals[0] <= now - 1:
            self.arrivals.popleft()
        return {
            "id": self.frame.arbitration_id - 0x200,
            "canId": self.frame.arbitration_id,
            "angle": self.angle,
            "rpm": self.rpm,
            "current": self.current,
            "temp": self.temp,
            "hz": len(self.arrivals),
            "ageMs": round((now - self.last_seen) * 1000),
            "data": self.frame.data.hex(" ").upper(),
        }


@dataclass
class Motion:
    motor: int
    raw: int
    ends: float
    next_send: float
    frames: int = 0
    peak_rpm: int = 0
    peak_current: int = 0
    target_rpm: int = 0
    owner: str = ""
    keepalive_until: float = 0.0
    integral: float = 0.0
    last_control: float = 0.0

    def current_command(self, rpm, now):
        if not self.target_rpm:
            return self.raw
        error = self.target_rpm - rpm
        elapsed = min(now - self.last_control, 0.05)
        self.last_control = now
        limit = self.raw
        proposed = self.integral + SPEED_KI * error * elapsed
        self.integral = max(-limit, min(limit, proposed))
        requested = SPEED_KP * error + self.integral
        return round(max(-limit, min(limit, requested)))


class Bench:
    def __init__(self):
        self.lock = Lock()
        self.bus = None
        self.channel = None
        self.feedback = {}
        self.pulse = None
        self.zero = None
        self.last_tx = None
        self.result = None
        self.error = None
        self.history = deque(maxlen=800)
        self.last_point = 0.0
        self.stopping = Event()
        self.worker = Thread(target=self.run, name="C620 CAN", daemon=True)
        self.worker.start()

    def connect(self, channel):
        if not isinstance(channel, str) or not re.fullmatch(
            r"demo|PCAN_USBBUS(?:[1-9]|1[0-6])", channel
        ):
            raise BenchError("请选择 PCAN USB 通道或模拟模式。")
        with self.lock:
            if self.bus:
                raise BenchError("请先断开当前通道。")
            try:
                self.bus = DemoBus() if channel == "demo" else can.Bus(
                    interface="pcan", channel=channel, bitrate=BITRATE,
                    state=can.BusState.ACTIVE, ignore_config=True,
                )
            except Exception as exc:
                raise BenchError(
                    f"无法打开 {channel}。检查驱动、USB 和通道号，也可关闭 PCAN-View 后重试。"
                    f"（{exc}）"
                ) from exc
            self.channel = channel
            self.feedback.clear()
            self.history.clear()
            self.last_point = 0.0
            self.last_tx = self.result = self.error = None

    def disconnect(self):
        with self.lock:
            if not self.bus:
                return
            should_zero = self.pulse is not None or self.zero is not None
            zero_failed = False
            try:
                if self.pulse:
                    self.finish_pulse("已断开通道")
                while self.zero:
                    sleep(SEND_INTERVAL)
                    self.send_zero(monotonic())
                zero_failed = should_zero and self.error is not None
            finally:
                try:
                    self.bus.shutdown()
                finally:
                    self.bus = self.channel = None
                    self.feedback.clear()
                    self.history.clear()
                    self.last_tx = self.result = None
            if zero_failed:
                raise BenchError(self.error)

    def live_feedback(self, now):
        return {
            motor: sample for motor, sample in self.feedback.items()
            if now - sample.last_seen < FEEDBACK_TIMEOUT
        }

    def start_pulse(self, motor, raw, duration):
        if type(duration) is not int or duration not in DURATIONS:
            raise BenchError("脉冲宽度可选 100、200 或 300 ms。")
        self.start_motion(motor, raw, duration / 1000)

    def start_speed(self, motor, raw, target_rpm, owner):
        if type(raw) is not int or not 1 <= raw <= MAX_CURRENT:
            raise BenchError(f"电流限幅需为 1 至 {MAX_CURRENT}。")
        if type(target_rpm) is not int or not 0 < abs(target_rpm) <= MAX_TARGET_RPM:
            raise BenchError(f"目标转子转速需为 ±1 至 ±{MAX_TARGET_RPM} rpm。")
        if not isinstance(owner, str) or not re.fullmatch(r"[0-9a-f-]{36}", owner):
            raise BenchError("浏览器会话无效，请刷新页面。")
        self.start_motion(motor, raw, float("inf"), target_rpm, owner)

    def keepalive(self, owner):
        with self.lock:
            motion = self.pulse
            now = monotonic()
            if motion and motion.target_rpm and motion.owner == owner and now < motion.keepalive_until:
                motion.keepalive_until = now + BROWSER_TIMEOUT

    def start_motion(self, motor, raw, seconds, target_rpm=0, owner=""):
        if type(motor) is not int or not 1 <= motor <= 8:
            raise BenchError("电调 ID 需为 1 至 8。")
        if type(raw) is not int or not 0 < abs(raw) <= MAX_CURRENT:
            raise BenchError(f"电流原始值需为 ±1 至 ±{MAX_CURRENT}。归零请用归零按钮。")
        with self.lock:
            if not self.bus:
                raise BenchError("请先连接通道。")
            if self.pulse or self.zero:
                raise BenchError("当前运行或归零正在执行。")
            now = monotonic()
            live = self.live_feedback(now)
            if list(live) != [motor] or len(live[motor].arrivals) < 3:
                raise BenchError("请确认台架只有一台 C620，且所选 ID 正在稳定反馈。")
            sample = live[motor]
            if abs(sample.rpm) > 30 or sample.temp >= MAX_TEMP:
                raise BenchError("请等转子停稳且电机温度低于 60 °C。")
            self.error = self.result = None
            self.pulse = Motion(
                motor, raw, now + seconds, now, target_rpm=target_rpm, owner=owner,
                keepalive_until=now + BROWSER_TIMEOUT, last_control=now,
            )

    def stop(self, motor):
        if type(motor) is not int or not 1 <= motor <= 8:
            raise BenchError("电调 ID 需为 1 至 8。")
        with self.lock:
            if not self.bus:
                raise BenchError("请先连接通道。")
            if self.pulse:
                self.finish_pulse("已手动归零")
            elif not self.zero:
                self.error = None
                self.zero = (motor, 5, monotonic())
            self.send_zero(monotonic())

    def transmit(self, motor, raw):
        frame = command_frame(motor, raw)
        self.bus.send(frame)
        self.last_tx = {
            "id": frame.arbitration_id, "data": frame.data.hex(" ").upper(),
            "raw": raw, "motor": motor,
        }

    def finish_pulse(self, reason):
        pulse = self.pulse
        self.pulse = None
        self.result = {
            "reason": reason, "frames": pulse.frames,
            "peakRpm": pulse.peak_rpm, "peakCurrent": pulse.peak_current,
        }
        self.zero = (pulse.motor, 5, monotonic())

    def send_zero(self, now):
        motor, remaining, due = self.zero
        if now < due:
            return
        try:
            self.transmit(motor, 0)
        except (can.CanError, OSError) as exc:
            self.error = f"零电流帧发送失败，请立即切断电调电源。{exc}"
        remaining -= 1
        self.zero = (motor, remaining, monotonic() + SEND_INTERVAL) if remaining else None

    def receive(self, now):
        for _ in range(64):
            frame = self.bus.recv(0)
            if frame is None:
                return
            if (not 0x201 <= frame.arbitration_id <= 0x208 or len(frame.data) != 8
                    or frame.is_extended_id or frame.is_fd
                    or frame.is_error_frame or frame.is_remote_frame):
                continue
            angle, rpm, current, temp = FEEDBACK.unpack(frame.data)
            if angle >= 8192:
                continue
            motor = frame.arbitration_id - 0x200
            sample = self.feedback.get(motor)
            if sample is None:
                sample = self.feedback[motor] = Feedback(frame, angle, rpm, current, temp, now)
            sample.frame, sample.last_seen = frame, now
            sample.angle, sample.rpm, sample.current, sample.temp = angle, rpm, current, temp
            sample.arrivals.append(now)
            pulse = self.pulse
            if pulse and motor == pulse.motor:
                pulse.peak_rpm = max(pulse.peak_rpm, abs(rpm))
                pulse.peak_current = max(pulse.peak_current, abs(current))
                if abs(rpm) >= MAX_RPM or temp >= MAX_TEMP:
                    self.finish_pulse("达到转速或温度限值，已归零")

    def tick(self, now):
        if self.zero:
            self.send_zero(now)
        try:
            self.receive(now)
        except (can.CanError, OSError) as exc:
            if not self.error:
                self.error = f"CAN 接收失败。{exc}"
            if self.pulse:
                self.finish_pulse("CAN 接收失败")
            return
        pulse = self.pulse
        if pulse:
            live = self.live_feedback(now)
            if list(live) != [pulse.motor]:
                self.finish_pulse("反馈中断或出现其他电调 ID")
            elif pulse.target_rpm and now >= pulse.keepalive_until:
                self.finish_pulse("网页连接中断，已归零")
            elif now >= pulse.ends:
                self.finish_pulse("脉冲完成")
            elif now >= pulse.next_send:
                try:
                    current = pulse.current_command(live[pulse.motor].rpm, now)
                    self.transmit(pulse.motor, current)
                    pulse.frames += 1
                    pulse.next_send = max(pulse.next_send + SEND_INTERVAL, now + 0.002)
                except (can.CanError, OSError) as exc:
                    self.error = f"电流帧发送失败。{exc}"
                    self.finish_pulse("CAN 发送失败")
        if self.zero:
            self.send_zero(monotonic())
        if now - self.last_point >= SEND_INTERVAL:
            self.last_point = now
            for motor, sample in self.live_feedback(now).items():
                target = self.last_tx["raw"] if self.last_tx and self.last_tx["motor"] == motor else 0
                self.history.append((now, motor, target, sample.current, sample.rpm))

    def run(self):
        while not self.stopping.is_set():
            with self.lock:
                if self.bus:
                    self.tick(monotonic())
                connected = self.bus is not None
            if connected:
                # time.sleep uses the high-resolution Windows timer in Python 3.11+.
                sleep(0.002)
            else:
                self.stopping.wait(0.020)

    def status(self):
        with self.lock:
            now = monotonic()
            live = self.live_feedback(now)
            sample = next(iter(live.values())) if len(live) == 1 else None
            while self.history and self.history[0][0] < now - 8:
                self.history.popleft()
            return {
                "channel": self.channel,
                "feedback": [sample.record(now) for _, sample in sorted(self.feedback.items())],
                "activeIds": sorted(live),
                "ready": bool(sample and len(sample.arrivals) >= 3
                              and abs(sample.rpm) <= 30 and sample.temp < MAX_TEMP),
                "pulsing": self.pulse is not None,
                "targetRpm": self.pulse.target_rpm if self.pulse else 0,
                "zeroing": self.zero is not None,
                "lastTx": self.last_tx,
                "result": self.result,
                "error": self.error,
                "history": [
                    [round((when - now) * 1000), motor, target, current, rpm]
                    for when, motor, target, current, rpm in self.history
                ],
            }

    def close(self):
        self.stopping.set()
        self.worker.join()
        self.disconnect()
