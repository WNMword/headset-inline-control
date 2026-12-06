# 耳机线控（Headset Inline Control）

把有线耳机的**一线控单键**变成 Windows 全局的播放/暂停、上一曲、下一曲——靠"连点几次"区分动作，
不需要线控本身支持多功能，也不需要装任何第三方依赖（纯 `ctypes` 调 Win32）。

- 单击 = 播放/暂停，双击 = 下一曲，三击 = 上一曲（次数与动作都可改配置）
- 双通道采集：低级键盘钩子（`WH_KEYBOARD_LL` 抓媒体键）+ HID 原始输入（Consumer Page `0x0C`），
  覆盖"线控只发一个键"和"线控发标准 HID 消费类页"两种硬件
- `appcommand` 派发：只给指定播放器窗口发 `WM_APPCOMMAND`，**不抢全局媒体键**，
  不会误伤别的软件；找不到播放器窗口自动回退注入媒体键
- 托盘常驻 + 右键菜单（暂停捕获 / 打开配置 / 打开日志 / 重载配置 / 退出）
- 互斥体防多开，登录自启（注册表 Run 或计划任务），GBK/UTF-8 无关系，日志轮转

## 环境要求

- Windows 10/11（x64）
- Python 3.8+，**零第三方依赖**（只用标准库 `ctypes`）

## 快速上手

```bat
:: 1) 先看线控到底上报了什么键（只打印事件，不做任何动作）
python headset_control.py --monitor

:: 2) 前台跑起来，试试单击/双击/三击
python headset_control.py

:: 3) 装开机（登录）自启 + 立即后台启动
python install_autostart.py --install
python install_autostart.py --start
```

不想敲命令就直接双击：

| 双击这个 | 作用 |
|---|---|
| `安装自启动.bat` | 写入登录自启动 + 立即后台启动，并打印状态 |
| `线控诊断.bat` | 先停常驻服务，前台进 `--monitor` 打印真实按键事件，`Ctrl+C` 结束后自动恢复常驻 |

## 命令行参数

| 参数 | 说明 |
|---|---|
| `--monitor` | 只监听并打印线控/媒体键事件，不派发任何动作（诊断用） |
| `--list-devices` | 列出系统里的 HID 线控设备（确认线控走的是哪条通道） |
| `--test ACTION` | 手工发送一次动作：`next` / `prev` / `play_pause` / `stop` / `mute` / `vol_up` / `vol_down` |
| `--selftest N` | 注入 N 次"播放/暂停"键，用来验证多击手势识别是否正确 |
| `--stop` | 停止正在运行的常驻服务 |
| `--status` | 查看服务是否在运行 |
| `--no-tray` | 不创建托盘图标 |
| `--verbose` | 输出更详细的日志 |

## 配置

首次运行会在脚本目录自动生成 `config.json`（下面是 `config.example.json` 的内容，改完在托盘菜单点
"重新载入配置"，或重启服务生效）：

```json
{
  "click_window_ms": 320,
  "dedup_ms": 60,
  "gestures": { "1": "play_pause", "2": "next", "3": "prev" },
  "capture_keyboard": true,
  "capture_hid": true,
  "hid_system_acts": false,
  "dispatch": "appcommand",
  "player_process": "Spotify.exe",
  "hotkeys": {
    "next": "ctrl+alt+right",
    "prev": "ctrl+alt+left",
    "play_pause": "ctrl+alt+p",
    "stop": "ctrl+alt+s"
  },
  "tray": true,
  "log_events": true
}
```

| 键 | 含义 |
|---|---|
| `click_window_ms` | 多击判定窗口（毫秒）。连点间隔大于它就算两次独立手势；线控反应慢可调大 |
| `dedup_ms` | 同一事件的去重间隔。键盘钩子和 HID 双通道会重复上报同一次按键，靠它压掉 |
| `gestures` | 连点次数 → 动作。动作可选 `play_pause` / `next` / `prev` / `stop` / `mute` / `vol_up` / `vol_down` / `none` |
| `capture_keyboard` | 装低级键盘钩子捕获媒体键（大多数线控走这条） |
| `capture_hid` | 注册 HID Consumer Page 原始输入（有些线控只走 HID） |
| `hid_system_acts` | 收到 HID 原始按键后是否**同时放行给系统**处理。`false` = 只由本程序决定动作，避免一次按键被响应两遍 |
| `dispatch` | 派发方式：`appcommand` / `media` / `hotkey`，见下表 |
| `player_process` | `appcommand` 模式定位的播放器进程名（如 `Spotify.exe`、`CloudMusic.exe`、`NetEaseMusic.exe`） |
| `hotkeys` | `hotkey` 模式下每个动作对应的组合键 |
| `tray` | 是否创建托盘图标 |
| `log_events` | 是否把每次手势写进 `logs\headset.log` |

### 三种派发方式

| `dispatch` | 做法 | 适用 |
|---|---|---|
| `appcommand` | 向 `player_process` 的窗口 `SendMessageTimeout(WM_APPCOMMAND)`。播放/暂停会先查真实播放状态再发明确的 `play`/`pause`（Spotify 对 toggle 命令会处理两次） | 只想控制某一个指定播放器，不干扰其他软件。**默认** |
| `media` | `SendInput` 注入 `VK_MEDIA_*` 虚拟键，等同于按下键盘媒体键 | 想控制"系统当前活动播放器"，通用性最好 |
| `hotkey` | 注入 `hotkeys` 里配置的自定义组合键 | 播放器只认自己的热键（如某些国产客户端） |

`appcommand` 找不到播放器窗口时会自动回退成 `media`，并在日志里记一行 warning。

## 自启动

```bat
python install_autostart.py --install     :: 注册表 HKCU\...\Run，登录即启动（不需要管理员）
python install_autostart.py --task        :: 改用计划任务，登录后延迟 10 秒启动（需管理员）
python install_autostart.py --status      :: 查看当前自启方式
python install_autostart.py --start       :: 立即后台启动（pythonw，无窗口）
python install_autostart.py --stop        :: 停止常驻服务
python install_autostart.py --uninstall   :: 删除注册表自启
python install_autostart.py --untask      :: 删除计划任务
```

## 排查

- **按了没反应**：先跑 `线控诊断.bat`，看它有没有打印出"线控点击 / 媒体键"事件。
  完全没有事件 = 线控走的是本程序没监听的那条通道，用 `--list-devices` 找到设备后把
  `capture_hid` / `capture_keyboard` 都打开再试。
- **一次点击切了两首歌**：双通道重复上报。把 `dedup_ms` 调大（如 `120`），或把
  `hid_system_acts` 设为 `false`。
- **三击被识别成一次单击 + 一次双击**：`click_window_ms` 调大（如 `450`）。
- **想恢复系统原生媒体键行为**：`--stop` 停服务，再把 `安装自启动.bat` 里的自启删掉
  （`python install_autostart.py --uninstall`）。
- 日志在 `logs\headset.log`（自动轮转），托盘菜单里可直接"打开日志"。

## 文件说明

```
headset-inline-control/
├─ headset_control.py      主程序：钩子/HID 采集、多击手势、三种派发、托盘、单实例
├─ install_autostart.py    安装/卸载登录自启（注册表 Run 或计划任务）、启停服务
├─ config.example.json     配置样例（首次运行自动生成 config.json）
├─ 安装自启动.bat           一键安装自启并启动
├─ 线控诊断.bat             一键前台诊断按键（结束自动恢复常驻）
├─ headset.ico             托盘图标
└─ .gitignore              config.json 与 logs/ 不入库
```

## License

MIT
