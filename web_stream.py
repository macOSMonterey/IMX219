"""Serve the latest camera frame as an MJPEG stream over HTTP."""

from __future__ import annotations

import ipaddress
import json
import math
import socket
import threading
import time
from dataclasses import asdict, dataclass, replace
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit


MJPEG_BOUNDARY = "imx219frame"


@dataclass(frozen=True)
class CameraSettings:
    width: int
    height: int
    fps: float
    rotation: int
    flip: str
    jpeg_quality: int
    overlay: bool

    def as_dict(self) -> dict[str, int | float | str | bool]:
        return asdict(self)

    def camera_signature(self) -> tuple[int, int, float]:
        return self.width, self.height, self.fps


class SettingsStore:
    """Share validated streaming settings with the camera capture thread."""

    def __init__(self, initial: CameraSettings) -> None:
        self._lock = threading.Lock()
        self._settings = initial
        self._error: str | None = None

    def snapshot(self) -> CameraSettings:
        with self._lock:
            return self._settings

    def error(self) -> str | None:
        with self._lock:
            return self._error

    def update(self, values: object) -> CameraSettings:
        if not isinstance(values, dict):
            raise ValueError("请求内容必须是 JSON 对象")

        allowed = {
            "width",
            "height",
            "fps",
            "rotation",
            "flip",
            "jpeg_quality",
            "overlay",
        }
        unknown = set(values) - allowed
        if unknown:
            raise ValueError(f"不支持的设置项：{', '.join(sorted(unknown))}")

        with self._lock:
            current = self._settings
            updates: dict[str, object] = {}

            if "width" in values:
                updates["width"] = _bounded_int(
                    values["width"], "宽度", minimum=160, maximum=3280
                )
            if "height" in values:
                updates["height"] = _bounded_int(
                    values["height"], "高度", minimum=120, maximum=2464
                )
            if "fps" in values:
                raw_fps = values["fps"]
                if isinstance(raw_fps, bool) or not isinstance(
                    raw_fps, (int, float)
                ):
                    raise ValueError("帧率必须是数字")
                fps = float(raw_fps)
                if not math.isfinite(fps) or not 0 <= fps <= 120:
                    raise ValueError("帧率必须在 0 到 120 之间")
                updates["fps"] = fps
            if "rotation" in values:
                rotation = _bounded_int(values["rotation"], "旋转角度")
                if rotation not in (0, 90, 180, 270):
                    raise ValueError("旋转角度只能是 0、90、180 或 270")
                updates["rotation"] = rotation
            if "flip" in values:
                flip = values["flip"]
                if flip not in ("none", "horizontal", "vertical", "both"):
                    raise ValueError("不支持的镜像方式")
                updates["flip"] = flip
            if "jpeg_quality" in values:
                updates["jpeg_quality"] = _bounded_int(
                    values["jpeg_quality"], "JPEG 画质", minimum=1, maximum=100
                )
            if "overlay" in values:
                if not isinstance(values["overlay"], bool):
                    raise ValueError("叠加文字设置必须是布尔值")
                updates["overlay"] = values["overlay"]

            self._settings = replace(current, **updates)
            self._error = None
            return self._settings

    def mark_applied(self) -> None:
        with self._lock:
            self._error = None

    def report_camera_error(
        self, applied: CameraSettings, message: str
    ) -> CameraSettings:
        """Keep cosmetic changes but roll camera dimensions back."""

        with self._lock:
            self._settings = replace(
                self._settings,
                width=applied.width,
                height=applied.height,
                fps=applied.fps,
            )
            self._error = message
            return self._settings


def _bounded_int(
    value: object,
    label: str,
    minimum: int | None = None,
    maximum: int | None = None,
) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{label}必须是整数")
    if minimum is not None and value < minimum:
        raise ValueError(f"{label}不能小于 {minimum}")
    if maximum is not None and value > maximum:
        raise ValueError(f"{label}不能大于 {maximum}")
    return value


INDEX_PAGE = """<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta
    name="viewport"
    content="width=device-width, initial-scale=1, viewport-fit=cover"
  >
  <meta name="theme-color" content="#0b0f14">
  <meta name="apple-mobile-web-app-capable" content="yes">
  <meta name="apple-mobile-web-app-status-bar-style" content="black-translucent">
  <title>IMX219 实时画面</title>
  <style>
    :root { color-scheme: dark; }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      min-height: 100vh;
      display: grid;
      place-items: center;
      background: #0b0f14;
      color: #dce5ee;
      font-family: system-ui, sans-serif;
      -webkit-text-size-adjust: 100%;
      overscroll-behavior: none;
    }
    main {
      width: min(100vw, 1400px);
      padding: 20px;
    }
    header {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 16px;
      margin-bottom: 12px;
    }
    h1 { margin: 0; font-size: clamp(1.1rem, 3vw, 1.6rem); }
    .status { color: #61d095; font-size: 0.9rem; white-space: nowrap; }
    button {
      padding: 8px 16px;
      color: #eef6ff;
      background: #1a2634;
      border: 1px solid #3a4d61;
      border-radius: 8px;
      font: inherit;
      font-size: 0.9rem;
      cursor: pointer;
      touch-action: manipulation;
      -webkit-tap-highlight-color: transparent;
    }
    button:hover { background: #25374a; border-color: #5d7891; }
    button:focus-visible { outline: 2px solid #61d095; outline-offset: 2px; }
    .video-frame {
      position: relative;
      width: 100%;
      background: #000;
      border: 1px solid #263343;
      border-radius: 10px;
      overflow: hidden;
      box-shadow: 0 16px 48px rgba(0, 0, 0, 0.35);
    }
    .video-frame img {
      display: block;
      width: 100%;
      max-height: calc(100vh - 110px);
      object-fit: contain;
      user-select: none;
      -webkit-user-drag: none;
      -webkit-touch-callout: none;
    }
    .video-controls {
      position: absolute;
      right: 12px;
      bottom: 12px;
      z-index: 2;
      display: flex;
      align-items: center;
      gap: 8px;
      padding: 7px;
      border: 1px solid rgba(255, 255, 255, 0.16);
      border-radius: 999px;
      background: rgba(9, 14, 19, 0.56);
      box-shadow: 0 5px 20px rgba(0, 0, 0, 0.3);
      -webkit-backdrop-filter: blur(10px);
      backdrop-filter: blur(10px);
      opacity: 0;
      transform: translateY(7px);
      pointer-events: none;
      transition: opacity 150ms ease, transform 150ms ease;
    }
    .video-frame:hover .video-controls,
    .video-frame:focus-within .video-controls,
    .video-frame.is-native-fullscreen .video-controls,
    .video-frame.is-pseudo-fullscreen .video-controls {
      opacity: 1;
      transform: translateY(0);
    }
    .control-button {
      display: grid;
      place-items: center;
      width: 42px;
      height: 42px;
      padding: 0;
      color: #fff;
      background: rgba(255, 255, 255, 0.08);
      border: 1px solid rgba(255, 255, 255, 0.18);
      border-radius: 50%;
      pointer-events: auto;
      transition: background 130ms ease, transform 130ms ease;
    }
    .control-button:hover {
      background: rgba(255, 255, 255, 0.19);
      border-color: rgba(255, 255, 255, 0.3);
      transform: scale(1.06);
    }
    .control-button svg {
      width: 21px;
      height: 21px;
      fill: none;
      stroke: currentColor;
      stroke-width: 2;
      stroke-linecap: round;
      stroke-linejoin: round;
    }
    .action-exit { display: none; }
    .video-frame.is-native-fullscreen .action-settings,
    .video-frame.is-pseudo-fullscreen .action-settings,
    .video-frame.is-native-fullscreen #fullscreen-button,
    .video-frame.is-pseudo-fullscreen #fullscreen-button { display: none; }
    .video-frame.is-native-fullscreen .action-exit,
    .video-frame.is-pseudo-fullscreen .action-exit { display: grid; }
    .settings-backdrop {
      position: fixed;
      inset: 0;
      z-index: 20;
      visibility: hidden;
      opacity: 0;
      background: rgba(0, 0, 0, 0.58);
      transition: opacity 160ms ease, visibility 160ms ease;
    }
    .settings-backdrop.open {
      visibility: visible;
      opacity: 1;
    }
    .settings-panel {
      position: fixed;
      top: 0;
      right: 0;
      z-index: 21;
      width: min(410px, calc(100vw - 24px));
      height: 100vh;
      height: 100dvh;
      padding:
        calc(22px + env(safe-area-inset-top))
        calc(22px + env(safe-area-inset-right))
        calc(22px + env(safe-area-inset-bottom))
        calc(22px + env(safe-area-inset-left));
      overflow-y: auto;
      background: #111923;
      border-left: 1px solid #2b3a4b;
      box-shadow: -20px 0 60px rgba(0, 0, 0, 0.4);
      transform: translateX(105%);
      visibility: hidden;
      transition: transform 180ms ease, visibility 180ms ease;
    }
    .settings-panel.open {
      transform: translateX(0);
      visibility: visible;
    }
    .settings-heading {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 16px;
      margin-bottom: 22px;
    }
    .settings-heading h2 { margin: 0; font-size: 1.25rem; }
    .settings-close { padding: 6px 11px; font-size: 1.1rem; }
    .settings-form { display: grid; gap: 17px; }
    .settings-field { display: grid; gap: 7px; }
    .settings-field > span, .settings-field > label {
      color: #b7c6d6;
      font-size: 0.9rem;
    }
    .settings-grid {
      display: grid;
      grid-template-columns: 1fr 1fr;
      gap: 12px;
    }
    select, input[type="range"] {
      width: 100%;
      color: #eef6ff;
      background: #172230;
      border: 1px solid #34475b;
      border-radius: 8px;
      font: inherit;
    }
    select { padding: 10px 12px; }
    select:focus, input[type="range"]:focus-visible {
      outline: 2px solid #61d095;
      outline-offset: 1px;
    }
    input[type="range"] { padding: 4px; accent-color: #61d095; }
    .quality-heading {
      display: flex;
      align-items: center;
      justify-content: space-between;
    }
    .quality-heading output { color: #61d095; font-variant-numeric: tabular-nums; }
    .checkbox-field {
      display: flex;
      align-items: center;
      gap: 10px;
      color: #dce5ee;
      cursor: pointer;
    }
    .checkbox-field input {
      width: 18px;
      height: 18px;
      accent-color: #61d095;
    }
    .apply-button {
      margin-top: 4px;
      padding: 11px 16px;
      color: #07120c;
      background: #61d095;
      border-color: #61d095;
      font-weight: 700;
    }
    .apply-button:hover { background: #78deaa; border-color: #78deaa; }
    .apply-button:disabled { opacity: 0.55; cursor: wait; }
    .settings-status {
      min-height: 1.4em;
      margin: 0;
      color: #9fb0c2;
      font-size: 0.88rem;
      line-height: 1.4;
    }
    .settings-status.error { color: #ff9999; }
    .settings-status.success { color: #61d095; }
    .video-frame.is-native-fullscreen,
    .video-frame.is-pseudo-fullscreen {
      width: 100vw;
      height: 100vh;
      height: 100dvh;
      border: 0;
      border-radius: 0;
      box-shadow: none;
      background: #000;
    }
    .video-frame.is-pseudo-fullscreen {
      position: fixed;
      inset: 0;
      z-index: 1000;
    }
    .video-frame.is-native-fullscreen img,
    .video-frame.is-pseudo-fullscreen img {
      width: 100%;
      height: 100%;
      max-height: none;
      object-fit: contain;
    }
    .video-frame.is-native-fullscreen .video-controls,
    .video-frame.is-pseudo-fullscreen .video-controls {
      right: calc(12px + env(safe-area-inset-right));
      bottom: calc(12px + env(safe-area-inset-bottom));
    }
    body.pseudo-fullscreen { overflow: hidden; }
    @media (hover: none) {
      .video-controls { opacity: 1; transform: translateY(0); }
    }
  </style>
</head>
<body>
  <main>
    <header>
      <h1>IMX219 实时画面</h1>
      <span class="status">局域网实时流</span>
    </header>
    <div class="video-frame" id="video-frame">
      <img
        id="stream-image"
        src="/snapshot.jpg"
        alt="IMX219 摄像头实时画面"
      >
      <div class="video-controls">
        <button
          class="control-button action-settings"
          id="settings-button"
          type="button"
          aria-label="打开预览设置"
          aria-controls="settings-panel"
          aria-expanded="false"
          title="设置"
        >
          <svg viewBox="0 0 24 24" aria-hidden="true">
            <path d="M4 6h16M4 12h16M4 18h16"></path>
            <circle cx="9" cy="6" r="2"></circle>
            <circle cx="15" cy="12" r="2"></circle>
            <circle cx="8" cy="18" r="2"></circle>
          </svg>
        </button>
        <button
          class="control-button"
          id="fullscreen-button"
          type="button"
          aria-label="进入全屏"
          aria-pressed="false"
          title="全屏"
        >
          <svg viewBox="0 0 24 24" aria-hidden="true">
            <path d="M8 3H3v5M16 3h5v5M8 21H3v-5M16 21h5v-5"></path>
          </svg>
        </button>
        <button
          class="control-button action-exit"
          id="exit-fullscreen-button"
          type="button"
          aria-label="退出全屏"
          title="退出全屏"
        >
          <svg viewBox="0 0 24 24" aria-hidden="true">
            <path d="M8 3v5H3M16 3v5h5M8 21v-5H3M16 21v-5h5"></path>
          </svg>
        </button>
      </div>
    </div>
  </main>
  <div class="settings-backdrop" id="settings-backdrop"></div>
  <aside
    class="settings-panel"
    id="settings-panel"
    aria-label="摄像头预览设置"
    aria-hidden="true"
  >
    <div class="settings-heading">
      <h2>预览设置</h2>
      <button
        class="settings-close"
        id="settings-close"
        type="button"
        aria-label="关闭设置"
      >
        ×
      </button>
    </div>
    <form class="settings-form" id="settings-form">
      <label class="settings-field">
        <span>分辨率</span>
        <select id="setting-resolution">
          <option value="640x480">640 × 480</option>
          <option value="1280x720">1280 × 720</option>
          <option value="1920x1080">1920 × 1080</option>
          <option value="2592x1944">2592 × 1944</option>
          <option value="3280x2464">3280 × 2464</option>
        </select>
      </label>
      <div class="settings-grid">
        <label class="settings-field">
          <span>帧率</span>
          <select id="setting-fps">
            <option value="0">不限制</option>
            <option value="5">5 FPS</option>
            <option value="10">10 FPS</option>
            <option value="15">15 FPS</option>
            <option value="20">20 FPS</option>
            <option value="24">24 FPS</option>
            <option value="30">30 FPS</option>
            <option value="60">60 FPS</option>
          </select>
        </label>
        <label class="settings-field">
          <span>旋转</span>
          <select id="setting-rotation">
            <option value="0">不旋转</option>
            <option value="90">顺时针 90°</option>
            <option value="180">旋转 180°</option>
            <option value="270">逆时针 90°</option>
          </select>
        </label>
      </div>
      <label class="settings-field">
        <span>镜像</span>
        <select id="setting-flip">
          <option value="none">不镜像</option>
          <option value="horizontal">水平镜像</option>
          <option value="vertical">垂直镜像</option>
          <option value="both">水平 + 垂直</option>
        </select>
      </label>
      <label class="settings-field">
        <span class="quality-heading">
          <span>JPEG 画质</span>
          <output id="quality-output" for="setting-quality">80</output>
        </span>
        <input
          id="setting-quality"
          type="range"
          min="1"
          max="100"
          step="1"
          value="80"
        >
      </label>
      <label class="checkbox-field">
        <input id="setting-overlay" type="checkbox">
        <span>显示分辨率和实时 FPS</span>
      </label>
      <button class="apply-button" id="apply-settings" type="submit">
        应用设置
      </button>
      <p class="settings-status" id="settings-status" role="status"></p>
    </form>
  </aside>
  <script>
    const videoFrame = document.querySelector("#video-frame");
    const streamImage = document.querySelector("#stream-image");
    const streamStatus = document.querySelector(".status");
    const enterButton = document.querySelector("#fullscreen-button");
    const exitButton = document.querySelector("#exit-fullscreen-button");
    const settingsButton = document.querySelector("#settings-button");
    const settingsPanel = document.querySelector("#settings-panel");
    const settingsBackdrop = document.querySelector("#settings-backdrop");
    const settingsClose = document.querySelector("#settings-close");
    const settingsForm = document.querySelector("#settings-form");
    const settingsStatus = document.querySelector("#settings-status");
    const resolutionInput = document.querySelector("#setting-resolution");
    const fpsInput = document.querySelector("#setting-fps");
    const rotationInput = document.querySelector("#setting-rotation");
    const flipInput = document.querySelector("#setting-flip");
    const qualityInput = document.querySelector("#setting-quality");
    const qualityOutput = document.querySelector("#quality-output");
    const overlayInput = document.querySelector("#setting-overlay");
    const applyButton = document.querySelector("#apply-settings");
    const isIOS =
      /iPad|iPhone|iPod/.test(navigator.userAgent) ||
      (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
    const forceSnapshotMode =
      new URLSearchParams(window.location.search).get("mode") === "snapshot";
    const useSnapshotMode = isIOS || forceSnapshotMode;
    let pseudoFullscreen = false;
    let settingsOpen = false;

    function currentFullscreenElement() {
      return (
        document.fullscreenElement ||
        document.webkitCurrentFullScreenElement ||
        document.webkitFullscreenElement ||
        null
      );
    }

    function updateFullscreenButton() {
      const nativeFullscreen = currentFullscreenElement() === videoFrame;
      const active = nativeFullscreen || pseudoFullscreen;
      videoFrame.classList.toggle("is-native-fullscreen", nativeFullscreen);
      enterButton.setAttribute("aria-pressed", String(active));
    }

    function setPseudoFullscreen(active) {
      pseudoFullscreen = active;
      videoFrame.classList.toggle("is-pseudo-fullscreen", active);
      document.body.classList.toggle("pseudo-fullscreen", active);
      updateFullscreenButton();
    }

    async function enterFullscreen() {
      const requestFullscreen =
        videoFrame.requestFullscreen ||
        videoFrame.webkitRequestFullscreen ||
        videoFrame.webkitRequestFullScreen;
      if (requestFullscreen) {
        try {
          await requestFullscreen.call(videoFrame);
          return;
        } catch (error) {
          console.warn("原生全屏不可用，使用网页全屏模式", error);
        }
      }
      setPseudoFullscreen(true);
    }

    async function exitFullscreen() {
      const exitNativeFullscreen =
        document.exitFullscreen ||
        document.webkitExitFullscreen ||
        document.webkitCancelFullScreen;
      if (currentFullscreenElement() && exitNativeFullscreen) {
        await exitNativeFullscreen.call(document);
      }
      if (pseudoFullscreen) {
        setPseudoFullscreen(false);
      }
    }

    function wait(milliseconds) {
      return new Promise((resolve) => setTimeout(resolve, milliseconds));
    }

    async function startSnapshotMode() {
      let previousUrl = null;
      streamStatus.textContent = "iOS 兼容模式";
      while (true) {
        if (document.hidden) {
          await wait(600);
          continue;
        }
        try {
          const response = await fetch(
            `/snapshot.jpg?t=${Date.now()}`,
            { cache: "no-store" }
          );
          if (!response.ok) {
            throw new Error(`快照请求失败（HTTP ${response.status}）`);
          }
          const blob = await response.blob();
          const nextUrl = URL.createObjectURL(blob);
          await new Promise((resolve, reject) => {
            streamImage.onload = resolve;
            streamImage.onerror = () => reject(new Error("画面解码失败"));
            streamImage.src = nextUrl;
          });
          streamImage.onload = null;
          streamImage.onerror = null;
          if (previousUrl) {
            URL.revokeObjectURL(previousUrl);
          }
          previousUrl = nextUrl;
          await wait(120);
        } catch (error) {
          console.warn(error);
          streamStatus.textContent = "正在等待摄像头画面";
          await wait(1000);
        }
      }
    }

    function setSettingsStatus(message, type = "") {
      settingsStatus.textContent = message;
      settingsStatus.className = "settings-status";
      if (type) {
        settingsStatus.classList.add(type);
      }
    }

    function ensureOption(select, value, label) {
      const exists = Array.from(select.options).some(
        (option) => option.value === value
      );
      if (!exists) {
        const option = document.createElement("option");
        option.value = value;
        option.textContent = label;
        select.append(option);
      }
    }

    function populateSettings(settings) {
      const resolution = `${settings.width}x${settings.height}`;
      ensureOption(
        resolutionInput,
        resolution,
        `${settings.width} × ${settings.height}（当前）`
      );
      resolutionInput.value = resolution;

      const fps = String(settings.fps);
      ensureOption(fpsInput, fps, `${fps} FPS（当前）`);
      fpsInput.value = fps;
      rotationInput.value = String(settings.rotation);
      flipInput.value = settings.flip;
      qualityInput.value = String(settings.jpeg_quality);
      qualityOutput.value = String(settings.jpeg_quality);
      overlayInput.checked = settings.overlay;
    }

    async function fetchSettings() {
      const response = await fetch("/api/settings", { cache: "no-store" });
      const data = await response.json().catch(() => ({}));
      if (!response.ok) {
        throw new Error(data.error || `读取设置失败（HTTP ${response.status}）`);
      }
      populateSettings(data.settings);
      return data;
    }

    function openSettings() {
      settingsOpen = true;
      settingsPanel.classList.add("open");
      settingsBackdrop.classList.add("open");
      settingsPanel.setAttribute("aria-hidden", "false");
      settingsButton.setAttribute("aria-expanded", "true");
      setSettingsStatus("正在读取设置…");
      fetchSettings()
        .then((data) => {
          if (data.error) {
            setSettingsStatus(data.error, "error");
          } else {
            setSettingsStatus("");
          }
        })
        .catch((error) => setSettingsStatus(error.message, "error"));
      settingsClose.focus();
    }

    function closeSettings() {
      settingsOpen = false;
      settingsPanel.classList.remove("open");
      settingsBackdrop.classList.remove("open");
      settingsPanel.setAttribute("aria-hidden", "true");
      settingsButton.setAttribute("aria-expanded", "false");
      settingsButton.focus();
    }

    enterButton.addEventListener("click", async () => {
      if (currentFullscreenElement() === videoFrame || pseudoFullscreen) {
        await exitFullscreen();
      } else {
        await enterFullscreen();
      }
    });
    exitButton.addEventListener("click", exitFullscreen);
    settingsButton.addEventListener("click", openSettings);
    settingsClose.addEventListener("click", closeSettings);
    settingsBackdrop.addEventListener("click", closeSettings);
    qualityInput.addEventListener("input", () => {
      qualityOutput.value = qualityInput.value;
    });

    settingsForm.addEventListener("submit", async (event) => {
      event.preventDefault();
      const [width, height] = resolutionInput.value.split("x").map(Number);
      const payload = {
        width,
        height,
        fps: Number(fpsInput.value),
        rotation: Number(rotationInput.value),
        flip: flipInput.value,
        jpeg_quality: Number(qualityInput.value),
        overlay: overlayInput.checked,
      };

      applyButton.disabled = true;
      setSettingsStatus("正在应用设置…");
      try {
        const response = await fetch("/api/settings", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload),
        });
        const result = await response.json().catch(() => ({}));
        if (!response.ok) {
          throw new Error(result.error || `应用失败（HTTP ${response.status}）`);
        }
        populateSettings(result.settings);
        setSettingsStatus("正在切换摄像头配置…");

        await new Promise((resolve) => setTimeout(resolve, 700));
        const check = await fetchSettings();
        if (check.error) {
          throw new Error(check.error);
        }
        setSettingsStatus("设置已应用", "success");
      } catch (error) {
        setSettingsStatus(error.message, "error");
      } finally {
        applyButton.disabled = false;
      }
    });

    document.addEventListener("fullscreenchange", updateFullscreenButton);
    document.addEventListener("webkitfullscreenchange", updateFullscreenButton);
    document.addEventListener("keydown", (event) => {
      if (event.key !== "Escape") {
        return;
      }
      if (settingsOpen) {
        closeSettings();
      } else if (pseudoFullscreen) {
        setPseudoFullscreen(false);
      }
    });

    if (useSnapshotMode) {
      startSnapshotMode();
    } else {
      streamImage.src = "/stream.mjpg";
    }
  </script>
</body>
</html>
""".encode("utf-8")


class LatestFrame:
    """Thread-safe holder for the most recent JPEG frame."""

    def __init__(self) -> None:
        self._condition = threading.Condition()
        self._jpeg: bytes | None = None
        self._sequence = 0

    def publish(self, jpeg: bytes) -> None:
        with self._condition:
            self._jpeg = jpeg
            self._sequence += 1
            self._condition.notify_all()

    def wait_for_new(
        self, after_sequence: int, timeout: float
    ) -> tuple[int, bytes] | None:
        """Wait for a frame newer than after_sequence and return it."""

        deadline = time.monotonic() + timeout
        with self._condition:
            while self._sequence <= after_sequence:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return None
                self._condition.wait(remaining)
            if self._jpeg is None:
                return None
            return self._sequence, self._jpeg


def _make_handler(frame_source: LatestFrame, settings_store: SettingsStore):
    class StreamHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def _send_bytes(
            self, status: HTTPStatus, content_type: str, body: bytes
        ) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(body)
            self.close_connection = True

        def _send_json(self, status: HTTPStatus, payload: object) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self._send_bytes(
                status, "application/json; charset=utf-8", body
            )

        def _send_stream(self) -> None:
            self.send_response(HTTPStatus.OK)
            self.send_header(
                "Content-Type",
                f"multipart/x-mixed-replace; boundary={MJPEG_BOUNDARY}",
            )
            self.send_header(
                "Cache-Control", "no-store, no-cache, must-revalidate, max-age=0"
            )
            self.send_header("Pragma", "no-cache")
            self.send_header("Connection", "close")
            self.end_headers()
            self.close_connection = True

            last_sequence = 0
            try:
                while True:
                    result = frame_source.wait_for_new(last_sequence, timeout=5.0)
                    if result is None:
                        continue
                    last_sequence, jpeg = result
                    part_header = (
                        f"--{MJPEG_BOUNDARY}\r\n"
                        "Content-Type: image/jpeg\r\n"
                        f"Content-Length: {len(jpeg)}\r\n\r\n"
                    ).encode("ascii")
                    self.wfile.write(part_header)
                    self.wfile.write(jpeg)
                    self.wfile.write(b"\r\n")
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, OSError):
                # The browser closed the image connection or the server stopped.
                pass

        def do_GET(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler API
            path = urlsplit(self.path).path
            if path == "/":
                self._send_bytes(
                    HTTPStatus.OK, "text/html; charset=utf-8", INDEX_PAGE
                )
            elif path == "/stream.mjpg":
                self._send_stream()
            elif path == "/snapshot.jpg":
                result = frame_source.wait_for_new(0, timeout=2.0)
                if result is None:
                    self._send_bytes(
                        HTTPStatus.SERVICE_UNAVAILABLE,
                        "text/plain; charset=utf-8",
                        "摄像头暂未产生画面\n".encode("utf-8"),
                    )
                    return
                self._send_bytes(HTTPStatus.OK, "image/jpeg", result[1])
            elif path == "/api/settings":
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "settings": settings_store.snapshot().as_dict(),
                        "error": settings_store.error(),
                    },
                )
            elif path == "/favicon.ico":
                self.send_response(HTTPStatus.NO_CONTENT)
                self.send_header("Content-Length", "0")
                self.end_headers()
                self.close_connection = True
            else:
                self._send_bytes(
                    HTTPStatus.NOT_FOUND,
                    "text/plain; charset=utf-8",
                    "页面不存在\n".encode("utf-8"),
                )

        def do_POST(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler API
            path = urlsplit(self.path).path
            if path != "/api/settings":
                self._send_json(
                    HTTPStatus.NOT_FOUND, {"ok": False, "error": "接口不存在"}
                )
                return
            if self.headers.get_content_type() != "application/json":
                self._send_json(
                    HTTPStatus.UNSUPPORTED_MEDIA_TYPE,
                    {"ok": False, "error": "Content-Type 必须是 application/json"},
                )
                return

            try:
                content_length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                content_length = 0
            if not 0 < content_length <= 16_384:
                self._send_json(
                    HTTPStatus.BAD_REQUEST,
                    {"ok": False, "error": "请求内容长度无效"},
                )
                return

            try:
                payload = json.loads(self.rfile.read(content_length))
                settings = settings_store.update(payload)
            except (UnicodeDecodeError, json.JSONDecodeError):
                self._send_json(
                    HTTPStatus.BAD_REQUEST,
                    {"ok": False, "error": "JSON 格式无效"},
                )
                return
            except ValueError as exc:
                self._send_json(
                    HTTPStatus.BAD_REQUEST,
                    {"ok": False, "error": str(exc)},
                )
                return

            self._send_json(
                HTTPStatus.OK,
                {"ok": True, "settings": settings.as_dict()},
            )

        def log_message(self, format: str, *args) -> None:
            # Avoid logging one line for every browser and snapshot request.
            return

    return StreamHandler


class CameraWebServer(ThreadingHTTPServer):
    """HTTP server whose handler reads from a LatestFrame instance."""

    daemon_threads = True
    allow_reuse_address = True

    def __init__(
        self,
        server_address: tuple[str, int],
        frame_source: LatestFrame,
        settings_store: SettingsStore,
    ) -> None:
        super().__init__(
            server_address, _make_handler(frame_source, settings_store)
        )


def get_lan_ipv4_addresses() -> list[str]:
    """Return likely non-loopback IPv4 addresses for this machine."""

    addresses: set[ipaddress.IPv4Address] = set()
    hostnames = {socket.gethostname(), socket.getfqdn()}
    for hostname in hostnames:
        try:
            _, _, resolved = socket.gethostbyname_ex(hostname)
        except OSError:
            continue
        for address in resolved:
            try:
                parsed = ipaddress.IPv4Address(address)
            except ValueError:
                continue
            if not parsed.is_loopback:
                addresses.add(parsed)

    # UDP connect only asks the local routing table for an outbound IP.
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(("192.0.2.1", 9))
            address = ipaddress.IPv4Address(sock.getsockname()[0])
            if not address.is_loopback:
                addresses.add(address)
    except OSError:
        pass

    return [str(address) for address in sorted(addresses, key=lambda item: item.packed)]
