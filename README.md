# IMX219 Python 实时预览

这个项目使用 Raspberry Pi 的 Picamera2 采集 IMX219 画面，支持：

- 双击桌面图标启动的 Tkinter 桌面 App
- 在树莓派本地通过 OpenCV 窗口实时显示
- 在同一局域网的电脑、平板或手机上通过浏览器查看实时画面
- 通过 SSH 以无桌面模式启动局域网视频流

默认分辨率为 1280x720，目标帧率为 30 FPS。局域网模式使用 Python
标准库提供 MJPEG 视频流，不需要安装 Flask。

## 环境要求

- Raspberry Pi 4 / 5，安装 64 位 Raspberry Pi OS Bookworm 或更新版本
- IMX219 摄像头模块及正确的 15 针或 22 针排线
- 局域网模式需要树莓派和查看设备连接到同一网络
- 本地窗口模式需要显示器或可用的桌面会话

## 安装依赖

```bash
sudo apt update
sudo apt install -y python3-tk python3-picamera2 python3-opencv python3-pil.imagetk
```

建议直接用系统 Python 运行，因为 Raspberry Pi OS 的 Picamera2 由 apt 包提供：

```bash
/usr/bin/python3 camera_preview.py
```

如果必须使用虚拟环境，需要让虚拟环境继承系统包：

```bash
/usr/bin/python3 -m venv --system-site-packages .venv
source .venv/bin/activate
python camera_preview.py
```

## 桌面 App 一键启动

项目提供两个原生 Linux ELF 可执行文件，必须按设备架构选择：

```bash
# x86_64 电脑
./IMX219-Camera-x86_64

# ARM64 树莓派
./IMX219-Camera-aarch64
```

`aarch64` 版本不能运行在 x86_64 电脑，`x86_64` 版本也不能运行在树莓派。
双击桌面的 **IMX219 Camera** 图标或对应的可执行文件即可启动。应用会自动：

- 连接 IMX219 摄像头并显示实时画面
- 启动局域网网页预览服务
- 提供分辨率、帧率、旋转、镜像、JPEG 画质设置
- 提供全屏、拍照、打开网页和停止/启动按钮

两个文件都是原生 ELF 启动程序，应用代码已嵌入文件。Tkinter、Picamera2 和
OpenCV 属于系统运行库，仍需通过上面的 `apt` 命令安装。

## 本地窗口显示

直接运行：

```bash
python3 camera_preview.py
```

按 `q` 或 `Esc` 退出。

## 局域网浏览器显示

同时打开本地窗口和网页预览：

```bash
python3 camera_preview.py --web
```

程序启动后会打印局域网地址，例如：

```text
局域网网页预览已开启：
  http://192.168.1.23:8000
```

在与树莓派处于同一局域网的电脑、平板或手机上打开这个地址即可查看实时画面。
画面右下角提供类似网页播放器的悬浮控制按钮。点击“全屏”后会隐藏标题栏和
页面内容，仅以黑色背景显示摄像头画面；按 `Esc` 或右下角的“退出全屏”按钮退出。
网页同时提供最新快照：

```text
http://192.168.1.23:8000/snapshot.jpg
```

### 网页设置

画面右下角的设置按钮可以实时调整：

- 分辨率：640x480、1280x720、1920x1080、2592x1944、3280x2464
- 帧率：不限制、5-60 FPS
- 顺时针旋转和水平/垂直镜像
- 局域网 JPEG 压缩画质
- 是否在画面上显示分辨率和实时 FPS

修改后点击“应用设置”。分辨率和帧率变化会短暂重启摄像头配置；如果设备不支持
所选组合，程序会自动恢复原配置，并在设置面板中显示错误。

网页设置只对当前运行进程有效，重新启动程序后会恢复命令行参数的默认值。

### iPhone / iPad Safari 适配

网页会自动识别 iPhone、iPad 和 iPadOS 桌面模式，并启用 Safari 兼容模式：

- Safari 对持续的 MJPEG `<img>` 支持不稳定，因此自动改用 JPEG 快照流。
- 快照模式会根据网络和手机解码速度自动控制刷新频率。
- 全屏使用 Safari 可用的网页视口模式；旧版 iOS 无法隐藏 Safari 地址栏时，
  画面仍会填满当前可见视口。
- 控制按钮会避开刘海、底部手势区域和屏幕圆角安全区域。

如果需要在电脑上测试 iOS 快照模式，可以打开：

```text
http://192.168.1.23:8000/?mode=snapshot
```

### SSH 或无桌面模式

通过 SSH 运行时，不打开本地 OpenCV 窗口：

```bash
python3 camera_preview.py --web --no-window
```

按 `Ctrl+C` 停止。纯 SSH 环境必须加 `--no-window`，否则 OpenCV 无法打开
本地窗口。

如果不确定树莓派 IP，可在树莓派上运行：

```bash
hostname -I
```

### 调整局域网视频参数

```bash
# 使用 8080 端口和 70 的 JPEG 画质
python3 camera_preview.py --web --no-window --port 8080 --jpeg-quality 70

# 降低带宽占用：720p、15 FPS、画质 65
python3 camera_preview.py --web --no-window \
  --width 1280 --height 720 --fps 15 --jpeg-quality 65

# 只允许本机访问，不开放到局域网
python3 camera_preview.py --web --host 127.0.0.1
```

## 其他常用示例

```bash
# 1920x1080、15 FPS
python3 camera_preview.py --width 1920 --height 1080 --fps 15

# 水平镜像，适合自拍预览
python3 camera_preview.py --flip horizontal

# 兼容模式：如果默认颜色仍有异常，可尝试
python3 camera_preview.py --color-order rgb

# 画面顺时针旋转 90 度并全屏
python3 camera_preview.py --rotation 90 --fullscreen

# 关闭 FPS/分辨率文字
python3 camera_preview.py --no-overlay
```

查看全部参数：

```bash
python3 camera_preview.py --help
```

## 局域网访问排查

1. 确认查看设备和树莓派在同一网段；部分访客 Wi-Fi 会隔离设备。
2. 在树莓派上用 `hostname -I` 或 `ip addr` 确认实际 IP。
3. 在树莓派上测试服务是否启动：

   ```bash
   curl http://127.0.0.1:8000/
   ```

4. 检查端口是否被其他程序占用：

   ```bash
   ss -ltnp | grep 8000
   ```

5. 如果启用了 UFW 等防火墙，需要允许所用端口：

   ```bash
   sudo ufw allow 8000/tcp
   ```

6. 视频卡顿时，降低 `--width`、`--height`、`--fps` 或
   `--jpeg-quality`。MJPEG 会持续占用局域网带宽。

网页预览没有登录验证，只应在可信局域网内使用。不要直接把 8000 端口暴露到
公网。

## 摄像头检查

先确认系统能识别 IMX219：

```bash
rpicam-hello --list-cameras
```

较新的 Raspberry Pi OS 会自动启用摄像头。旧系统可运行 `sudo raspi-config`，
在 **Interface Options** 中启用 Camera/I2C，并确认
`/boot/firmware/config.txt` 中存在：

```ini
camera_auto_detect=1
```

如果提示找不到摄像头，重点检查：

1. 排线是否插紧、金手指方向和 CSI 接口是否正确。
2. 树莓派 5 需要使用对应的窄排线和 Camera 接口。
3. 供电是否充足，摄像头排线是否损坏。
4. 关闭其他正在占用摄像头的程序，例如 `rpicam-hello` 视频流。

## 代码说明

- `Picamera2.create_preview_configuration()` 创建适合实时预览的相机配置。
- `capture_array()` 默认获取的帧可直接交给 OpenCV 显示和编码，不再重复转换。
- 使用 `--color-order rgb` 时会通过备用格式和一次颜色转换适配不同的相机版本。
- `cv2.imshow()` 显示画面，`cv2.waitKey(1)` 处理键盘输入。
- `web_stream.py` 使用 Python 标准库启动 HTTP 服务。
- OpenCV 将画面压缩为 JPEG，`LatestFrame` 以线程安全方式保存最新一帧。
- 浏览器通过 `/stream.mjpg` 接收 MJPEG 流，通过 `/snapshot.jpg` 获取快照。
- 设置面板通过 `/api/settings` 读取和修改运行参数，服务端会校验所有输入。
- 程序退出或出现异常时会停止摄像头并关闭窗口，释放 CSI 设备。
