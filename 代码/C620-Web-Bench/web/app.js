"use strict";

const byId = (id) => document.getElementById(id);
const channel = byId("channel");
const motor = byId("motor");
const duration = byId("duration");
const mode = byId("mode");
const targetRpm = byId("target-rpm");
let runOwner = "";
const raw = byId("raw");
const chart = byId("chart");
const context = chart.getContext("2d");
const connect = byId("connect");
const demo = byId("demo");
const send = byId("send");
const zero = byId("zero");
let status = null;
let pending = false;
let actionError = "";
let revision = 0;

for (let id = 2; id <= 16; id++) {
  const name = "PCAN_USBBUS" + id;
  channel.add(new Option(name, name));
}
for (let id = 2; id <= 8; id++) {
  motor.add(new Option(id, id));
}

const hex = (value, size) => value.toString(16).toUpperCase().padStart(size, "0");
const hexId = (value) => "0x" + hex(value, 3);

function preview() {
  const motorId = Number(motor.value);
  const setpoint = raw.valueAsNumber;
  byId("tx-id").textContent = hexId(motorId <= 4 ? 0x200 : 0x1ff);
  if (!Number.isInteger(setpoint) || Math.abs(setpoint) > 1600) {
    byId("amps").textContent = "输入范围 ±1600";
    byId("tx-bytes").textContent = "—";
    return;
  }
  const bytes = new Uint8Array(8);
  new DataView(bytes.buffer).setInt16(((motorId - 1) % 4) * 2, setpoint, false);
  const sign = setpoint > 0 ? (mode.value === "speed" ? "±" : "+") : "";
  byId("amps").textContent = "约 " + sign + (setpoint * 20 / 16384).toFixed(2) + " A";
  byId("tx-bytes").textContent = Array.from(bytes, (byte) => hex(byte, 2)).join(" ");
}

function drawChart() {
  const { width, height } = chart.getBoundingClientRect();
  const scale = window.devicePixelRatio || 1;
  const pixelWidth = Math.round(width * scale);
  const pixelHeight = Math.round(height * scale);
  if (chart.width !== pixelWidth || chart.height !== pixelHeight) {
    chart.width = pixelWidth;
    chart.height = pixelHeight;
  }
  context.setTransform(scale, 0, 0, scale, 0, 0);
  context.clearRect(0, 0, width, height);
  const history = (status?.history || []).filter((point) => point[1] === Number(motor.value));
  const left = 46, top = 13, right = width - 12, bottom = height - 24;
  const largest = Math.max(0, ...history.map((point) => Math.max(Math.abs(point[2]), Math.abs(point[3]))));
  const limit = Math.max(200, Math.ceil(largest / 200) * 200);
  const x = (time) => left + (right - left) * (1 + time / 8000);
  const y = (value) => top + (bottom - top) * (1 - value / limit) / 2;
  context.font = "11px Consolas, monospace";
  context.fillStyle = "#506780";
  context.lineWidth = 1;

  context.textAlign = "right";
  for (const value of [limit, 0, -limit]) {
    const pos = y(value);
    context.strokeStyle = value ? "#e2eaf1" : "#c4d5e5";
    context.beginPath();
    context.moveTo(left, pos);
    context.lineTo(right, pos);
    context.stroke();
    context.fillText(String(value), left - 7, pos + 4);
  }
  context.textAlign = "center";
  for (const time of [-8000, -6000, -4000, -2000, 0]) {
    const pos = x(time);
    context.strokeStyle = "#e2eaf1";
    context.beginPath();
    context.moveTo(pos, top);
    context.lineTo(pos, bottom);
    context.stroke();
    context.fillText(time === 0 ? "0 s" : time / 1000 + " s", pos, height - 6);
  }

  for (const [column, color, dash] of [[2, "#7558a6", [5, 4]], [3, "#007e96", []]]) {
    context.strokeStyle = color;
    context.lineWidth = 2;
    context.setLineDash(dash);
    context.beginPath();
    let previous = -Infinity;
    for (const point of history) {
      const [time] = point;
      if (time - previous > 100) {
        context.moveTo(x(time), y(point[column]));
      } else {
        context.lineTo(x(time), y(point[column]));
      }
      previous = time;
    }
    context.stroke();
  }
  context.setLineDash([]);
  byId("chart-empty").hidden = history.length > 0;
}

function render() {
  const active = status?.activeIds || [];
  const connected = Boolean(status?.channel);
  const simulated = status?.channel === "demo";
  const motorId = Number(motor.value);
  const sample = (status?.feedback || []).find((item) => item.id === motorId && active.includes(motorId));
  const pulsing = Boolean(status?.pulsing);
  const zeroing = Boolean(status?.zeroing);
  const runningSpeed = Boolean(status?.targetRpm);
  const speedMode = mode.value === "speed";
  const locked = pending || pulsing || zeroing;
  byId("speed-field").hidden = !speedMode;
  byId("speed-hint").hidden = !speedMode;
  byId("pulse-width").hidden = speedMode;
  byId("preview").hidden = speedMode;
  byId("raw-label").textContent = speedMode ? "电流限幅" : "电流设定";
  raw.min = speedMode ? 1 : -1600;
  send.textContent = speedMode ? "开始持续转动" : "发送脉冲";
  const ready = Boolean(status?.ready && active[0] === motorId);
  byId("connection").dataset.state = simulated ? "demo" : connected ? "real" : "";
  byId("connection-label").textContent = simulated ? "模拟模式" : connected ? "实机通道" : "未连接";
  byId("link-hint").textContent = simulated ? "模拟反馈不经过 USB-CAN。"
    : connected ? status.channel + " · " + (active.length ? "电调 ID " + active.join("、") : "等待 C620 报文")
    : "装好驱动后连接 XCAN，或使用模拟模式。";
  channel.disabled = connected || pending;
  connect.disabled = pending || simulated;
  connect.textContent = connected && !simulated ? "断开 XCAN" : "连接 XCAN";
  demo.disabled = pending || (connected && !simulated);
  demo.textContent = simulated ? "退出模拟" : "模拟模式";
  for (const element of [motor, mode, raw]) element.disabled = locked;
  duration.disabled = locked || speedMode;
  targetRpm.disabled = locked || !speedMode;

  byId("feedback-id").dataset.state = sample ? "live" : "";
  byId("feedback-id").textContent = sample ? hexId(sample.canId) + " · ID " + sample.id : "等待报文";
  byId("rpm").textContent = sample?.rpm ?? "—";
  byId("current").textContent = sample?.current ?? "—";
  byId("angle").textContent = sample ? (sample.angle * 360 / 8192).toFixed(1) : "—";
  byId("temp").textContent = sample?.temp ?? "—";
  byId("rx-text").lastElementChild.textContent = sample ? hexId(sample.canId) + "  " + sample.data : "—";
  byId("rate").textContent = (sample?.hz ?? "—") + " 帧/s";

  byId("readiness").dataset.state = ready && !pulsing && !zeroing ? "live" : "";
  byId("readiness").textContent = runningSpeed ? "持续运行中" : pulsing ? "发送中" : zeroing ? "归零中" : ready ? "可以发送"
    : !connected ? "待连接" : active.length > 1 ? "检测到多台电调"
    : !active.length ? "等待反馈" : !sample ? "请选择反馈 ID" : "等待转子停稳";
  const setpoint = raw.valueAsNumber;
  const rpm = targetRpm.valueAsNumber;
  send.disabled = pending || pulsing || zeroing || !ready || !Number.isInteger(setpoint)
    || !setpoint || Math.abs(setpoint) > 1600
    || (speedMode && (setpoint < 1 || !Number.isInteger(rpm) || !rpm || Math.abs(rpm) > 1000));
  zero.disabled = pending || !connected || zeroing;
  const result = status?.result;
  const resultText = runningSpeed ? "目标转子转速 " + status.targetRpm + " rpm"
    : pulsing ? "正在发送电流脉冲…"
    : result ? result.reason + " · " + result.frames + " 帧 · 峰值 " + result.peakRpm
      + " rpm / " + result.peakCurrent + " 电流原始值"
    : speedMode ? "" : "脉冲结束后自动归零。";
  if (byId("result").textContent !== resultText) byId("result").textContent = resultText;
  const tx = status?.lastTx;
  byId("last-tx").textContent = tx ? "TX " + hexId(tx.id) + "  " + tx.data : "";
  const message = actionError || status?.error || "";
  const error = byId("error");
  if (error.textContent !== message) error.textContent = message;
  error.hidden = !message;
  preview();
  drawChart();
}

function update(next) {
  if (!next.targetRpm) runOwner = "";
  if (next.targetRpm) mode.value = "speed";
  const previousActive = status?.activeIds || [];
  status = next;
  if (next.activeIds.length === 1 && (previousActive.length !== 1
      || previousActive[0] !== next.activeIds[0])) {
    motor.value = next.activeIds[0];
  }
}

async function request(action, data) {
  if (pending) return;
  pending = true;
  revision++;
  actionError = "";
  render();
  try {
    const response = await fetch("/api/" + action, {
      method: "POST",
      signal: AbortSignal.timeout(2500),
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(data),
    });
    const result = await response.json();
    if (!response.ok) throw new Error(result.error);
    update(result);
  } catch (error) {
    actionError = error.message;
    if (action === "speed") runOwner = "";
  } finally {
    pending = false;
    render();
  }
}

async function poll() {
  const currentRevision = revision;
  if (!pending) {
    try {
      const response = await fetch("/api/status", { signal: AbortSignal.timeout(1500) });
      if (!response.ok) throw new Error();
      const next = await response.json();
      if (currentRevision === revision) {
        update(next);
        if (actionError === "本地服务连接中断。请检查服务是否仍在运行。") actionError = "";
        render();
      }
    } catch {
      if (currentRevision === revision) {
        status = null;
        actionError = "本地服务连接中断。请检查服务是否仍在运行。";
        render();
      }
    }
  }
  setTimeout(poll, 180);
}

connect.addEventListener("click", () => status?.channel
  ? request("disconnect", {}) : request("connect", { channel: channel.value }));
demo.addEventListener("click", () => status?.channel
  ? request("disconnect", {}) : request("connect", { channel: "demo" }));
zero.addEventListener("click", () => request("zero", { id: Number(motor.value) }));
byId("motion-form").addEventListener("submit", (event) => {
  event.preventDefault();
  if (send.disabled) return;
  const command = { id: Number(motor.value), raw: raw.valueAsNumber };
  if (mode.value === "speed") {
    runOwner = crypto.randomUUID();
    request("speed", { ...command, rpm: targetRpm.valueAsNumber, owner: runOwner });
  } else {
    request("pulse", { ...command, duration: Number(duration.value) });
  }
});
motor.addEventListener("change", render);
mode.addEventListener("change", () => {
  if (mode.value === "speed" && raw.valueAsNumber < 0) raw.value = Math.abs(raw.valueAsNumber);
  render();
});
targetRpm.addEventListener("input", render);
let keepalivePending = false;
setInterval(async () => {
  if (!runOwner || !status?.targetRpm || keepalivePending) return;
  keepalivePending = true;
  try {
    await fetch("/api/keepalive", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ owner: runOwner }),
      signal: AbortSignal.timeout(600),
    });
  } catch {
    // The server stops the run if this page cannot renew it.
  } finally {
    keepalivePending = false;
  }
}, 300);
raw.addEventListener("input", render);
new ResizeObserver(drawChart).observe(chart);
render();
poll();
