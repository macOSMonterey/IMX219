#!/usr/bin/env python3
"""Display an IMX219 camera locally or as a LAN browser stream."""

from __future__ import annotations

import argparse
import sys
import threading
import time
from dataclasses import dataclass, field

try:
    import cv2
    from picamera2 import Picamera2
except ImportError as exc:
    print(
        f"缺少 Python 模块：{exc.name}\n"
        "请先安装 Picamera2 和 OpenCV，例如：\n"
        "  sudo apt update\n"
        "  sudo apt install -y python3-picamera2 python3-opencv\n"
        "然后使用 /usr/bin/python3 运行本程序。",
        file=sys.stderr,
    )
    raise SystemExit(1) from exc

from web_stream import (
    CameraSettings,
    CameraWebServer,
    LatestFrame,
    SettingsStore,
    get_lan_ipv4_addresses,
)


WINDOW_NAME = "IMX219 Camera"


@dataclass
class FpsCounter:
    """Calculate and smooth the measured display frame rate."""

    last_time: float = field(default_factory=time.monotonic)
    measured_fps: float = 0.0
    frame_count: int = 0

    def update(self) -> float:
        self.frame_count += 1
        now = time.monotonic()
        elapsed = now - self.last_time
        if elapsed >= 0.5:
            current_fps = self.frame_count / elapsed
            self.measured_fps = (
                current_fps
                if self.measured_fps == 0.0
                else self.measured_fps * 0.8 + current_fps * 0.2
            )
            self.last_time = now
            self.frame_count = 0
        return self.measured_fps


def positive_int(value: str) -> int:
    number = int(value)
    if number <= 0:
        raise argparse.ArgumentTypeError("必须是正整数")
    return number


def non_negative_float(value: str) -> float:
    number = float(value)
    if number < 0:
        raise argparse.ArgumentTypeError("不能是负数")
    return number


def jpeg_quality(value: str) -> int:
    number = int(value)
    if not 1 <= number <= 100:
        raise argparse.ArgumentTypeError("必须在 1 到 100 之间")
    return number


def port_number(value: str) -> int:
    number = int(value)
    if not 1 <= number <= 65535:
        raise argparse.ArgumentTypeError("必须在 1 到 65535 之间")
    return number


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="使用 Picamera2 实时显示 IMX219 摄像头画面"
    )
    parser.add_argument(
        "--width", type=positive_int, default=1280, help="画面宽度（默认：1280）"
    )
    parser.add_argument(
        "--height", type=positive_int, default=720, help="画面高度（默认：720）"
    )
    parser.add_argument(
        "--fps",
        type=non_negative_float,
        default=30.0,
        help="目标帧率，0 表示不限制（默认：30）",
    )
    parser.add_argument(
        "--camera",
        type=int,
        default=0,
        help="摄像头编号（默认：0）",
    )
    parser.add_argument(
        "--rotation",
        type=int,
        choices=(0, 90, 180, 270),
        default=0,
        help="顺时针旋转角度（默认：0）",
    )
    parser.add_argument(
        "--flip",
        choices=("none", "horizontal", "vertical", "both"),
        default="none",
        help="画面翻转方式（默认：none）",
    )
    parser.add_argument(
        "--fullscreen", action="store_true", help="以全屏方式显示"
    )
    parser.add_argument(
        "--no-overlay", action="store_true", help="不显示 FPS 和分辨率信息"
    )
    parser.add_argument(
        "--color-order",
        choices=("bgr", "rgb"),
        default="bgr",
        help="摄像头原始颜色顺序（默认：bgr，适配 OpenCV）",
    )
    parser.add_argument(
        "--web", action="store_true", help="开启局域网浏览器实时预览"
    )
    parser.add_argument(
        "--host",
        default="0.0.0.0",
        help="网页服务监听地址（默认：0.0.0.0，允许局域网访问）",
    )
    parser.add_argument(
        "--port",
        type=port_number,
        default=8000,
        help="网页服务端口（默认：8000）",
    )
    parser.add_argument(
        "--jpeg-quality",
        type=jpeg_quality,
        default=80,
        help="局域网 JPEG 画质，1-100（默认：80）",
    )
    parser.add_argument(
        "--no-window",
        action="store_true",
        help="不打开本地窗口，通常与 --web 一起用于 SSH/无桌面环境",
    )
    args = parser.parse_args()
    if args.no_window and not args.web:
        parser.error("--no-window 需要和 --web 一起使用")
    return args


def transform_frame(frame, rotation: int, flip: str):
    if rotation == 90:
        frame = cv2.rotate(frame, cv2.ROTATE_90_CLOCKWISE)
    elif rotation == 180:
        frame = cv2.rotate(frame, cv2.ROTATE_180)
    elif rotation == 270:
        frame = cv2.rotate(frame, cv2.ROTATE_90_COUNTERCLOCKWISE)

    flip_code = {
        "none": None,
        "horizontal": 1,
        "vertical": 0,
        "both": -1,
    }[flip]
    if flip_code is not None:
        frame = cv2.flip(frame, flip_code)
    return frame


def configure_camera(
    camera: Picamera2,
    settings: CameraSettings,
    capture_format: str,
    *,
    was_running: bool,
) -> None:
    if was_running:
        camera.stop()
    config = camera.create_preview_configuration(
        main={
            "size": (settings.width, settings.height),
            "format": capture_format,
        }
    )
    camera.configure(config)
    if settings.fps > 0:
        frame_duration_us = round(1_000_000 / settings.fps)
        camera.set_controls(
            {"FrameDurationLimits": (frame_duration_us, frame_duration_us)}
        )
    camera.start()


def main() -> int:
    args = parse_args()
    camera = None
    window_created = False
    web_server = None
    web_running = False
    frame_source = None
    settings_store = None
    settings = CameraSettings(
        width=args.width,
        height=args.height,
        fps=float(args.fps),
        rotation=args.rotation,
        flip=args.flip,
        jpeg_quality=args.jpeg_quality,
        overlay=not args.no_overlay,
    )

    try:
        camera = Picamera2(camera_num=args.camera)
        # On this Picamera2/libcamera stack RGB888 maps directly to OpenCV's
        # expected channel order. Requesting BGR888 and converting both caused
        # an additional red/blue swap.
        capture_format = "RGB888" if args.color_order == "bgr" else "BGR888"
        configure_camera(
            camera,
            settings,
            capture_format,
            was_running=False,
        )
        use_window = not args.no_window
        if use_window:
            cv2.namedWindow(WINDOW_NAME, cv2.WINDOW_NORMAL)
            window_created = True
            if args.fullscreen:
                cv2.setWindowProperty(
                    WINDOW_NAME, cv2.WND_PROP_FULLSCREEN, cv2.WINDOW_FULLSCREEN
                )

        if args.web:
            frame_source = LatestFrame()
            settings_store = SettingsStore(settings)
            try:
                web_server = CameraWebServer(
                    (args.host, args.port), frame_source, settings_store
                )
            except OSError as exc:
                print(
                    f"局域网服务启动失败：{exc}\n"
                    f"请检查端口 {args.port} 是否已被占用。",
                    file=sys.stderr,
                )
                return 1

            web_thread = threading.Thread(
                target=web_server.serve_forever,
                name="imx219-web-server",
                daemon=True,
            )
            web_thread.start()
            web_running = True

            print("局域网网页预览已开启：")
            if args.host in ("0.0.0.0", ""):
                web_hosts = get_lan_ipv4_addresses() or ["<树莓派局域网IP>"]
            else:
                web_hosts = [args.host]
            for host in web_hosts:
                print(f"  http://{host}:{args.port}")
            print(f"  快照：http://{web_hosts[0]}:{args.port}/snapshot.jpg")

        fps_counter = FpsCounter()
        if use_window:
            print("IMX219 已启动：按 q 或 Esc 退出。")
        else:
            print("IMX219 已启动：本地窗口已关闭，按 Ctrl+C 退出。")

        while True:
            requested_settings = (
                settings_store.snapshot() if settings_store else settings
            )
            camera_was_reconfigured = False
            if (
                requested_settings.camera_signature()
                != settings.camera_signature()
            ):
                try:
                    configure_camera(
                        camera,
                        requested_settings,
                        capture_format,
                        was_running=True,
                    )
                except Exception as exc:
                    error = f"分辨率或帧率应用失败：{exc}"
                    try:
                        configure_camera(
                            camera,
                            settings,
                            capture_format,
                            was_running=True,
                        )
                    except Exception as rollback_exc:
                        error += f"；恢复原配置也失败：{rollback_exc}"
                    requested_settings = settings_store.report_camera_error(
                        settings, error
                    )
                else:
                    settings_store.mark_applied()
                camera_was_reconfigured = True
            settings = requested_settings

            frame = camera.capture_array()
            if args.color_order == "rgb":
                frame = cv2.cvtColor(frame, cv2.COLOR_RGB2BGR)
            frame = transform_frame(frame, settings.rotation, settings.flip)
            if camera_was_reconfigured:
                fps_counter = FpsCounter()
            measured_fps = fps_counter.update()

            if settings.overlay:
                height, width = frame.shape[:2]
                cv2.putText(
                    frame,
                    f"{width}x{height}  {measured_fps:5.1f} FPS",
                    (16, 36),
                    cv2.FONT_HERSHEY_SIMPLEX,
                    0.8,
                    (0, 255, 0),
                    2,
                    cv2.LINE_AA,
                )

            if frame_source is not None:
                encoded, jpeg = cv2.imencode(
                    ".jpg",
                    frame,
                    [cv2.IMWRITE_JPEG_QUALITY, settings.jpeg_quality],
                )
                if encoded:
                    frame_source.publish(jpeg.tobytes())

            if use_window:
                cv2.imshow(WINDOW_NAME, frame)
                key = cv2.waitKey(1) & 0xFF
                if key in (ord("q"), ord("Q"), 27):
                    break

                # 某些窗口管理器关闭窗口后 imshow 仍会继续运行，需要主动识别。
                if cv2.getWindowProperty(WINDOW_NAME, cv2.WND_PROP_VISIBLE) < 1:
                    break

    except KeyboardInterrupt:
        pass
    except RuntimeError as exc:
        print(
            f"摄像头启动失败：{exc}\n"
            "请检查排线、供电和使用 rpicam-hello --list-cameras 检查摄像头。",
            file=sys.stderr,
        )
        return 1
    except cv2.error as exc:
        print(
            f"OpenCV 运行失败：{exc}\n"
            "本地窗口需要在桌面会话中运行；纯 SSH 环境请使用 --web --no-window。",
            file=sys.stderr,
        )
        return 1
    finally:
        if web_server is not None:
            if web_running:
                web_server.shutdown()
            web_server.server_close()
        if camera is not None:
            camera.stop()
            camera.close()
        if window_created:
            cv2.destroyAllWindows()

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
