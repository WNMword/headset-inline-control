#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""安装/卸载「耳机线控」开机自启动（用户登录时启动，常驻托盘）。"""

import argparse
import os
import subprocess
import sys

BASE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(BASE, "headset_control.py")
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
VALUE_NAME = "HeadsetInlineControl"
TASK_NAME = "HeadsetInlineControl"


def pythonw():
    here = os.path.dirname(sys.executable)
    for name in ("pythonw.exe", "python.exe"):
        p = os.path.join(here, name)
        if os.path.exists(p):
            return p
    return sys.executable


def command():
    return '"%s" "%s"' % (pythonw(), SCRIPT)


def install_run():
    import winreg
    cmd = command()
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
        winreg.SetValueEx(k, VALUE_NAME, 0, winreg.REG_SZ, cmd)
    print("已写入注册表自启动（当前用户，登录时运行，无需管理员）")
    print("  位置: HKCU\\%s" % RUN_KEY)
    print("  名称: %s" % VALUE_NAME)
    print("  命令: %s" % cmd)


def uninstall_run():
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0,
                            winreg.KEY_SET_VALUE) as k:
            winreg.DeleteValue(k, VALUE_NAME)
        print("已删除注册表自启动项。")
    except FileNotFoundError:
        print("注册表里没有自启动项，无需删除。")


def status_run():
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            val, _ = winreg.QueryValueEx(k, VALUE_NAME)
        print("注册表自启动: 已安装")
        print("  %s" % val)
        if not os.path.exists(SCRIPT):
            print("  警告: 脚本路径不存在，自启动会失败。")
    except FileNotFoundError:
        print("注册表自启动: 未安装")


def install_task():
    cmd = command()
    args = ["schtasks", "/Create", "/TN", TASK_NAME, "/TR", cmd,
            "/SC", "ONLOGON", "/RL", "HIGHEST", "/DELAY", "0000:10", "/F"]
    r = subprocess.run(args, capture_output=True, text=True, encoding="utf-8",
                       errors="replace")
    print(r.stdout.strip() or r.stderr.strip())
    if r.returncode != 0:
        print("计划任务创建失败（需要管理员权限）。可改用默认的注册表方式：")
        print("  python install_autostart.py --install")
    return r.returncode


def uninstall_task():
    r = subprocess.run(["schtasks", "/Delete", "/TN", TASK_NAME, "/F"],
                       capture_output=True, text=True, encoding="utf-8",
                       errors="replace")
    print(r.stdout.strip() or r.stderr.strip())
    return r.returncode


def start_now():
    exe = pythonw()
    subprocess.Popen([exe, SCRIPT], cwd=BASE,
                     creationflags=getattr(subprocess, "DETACHED_PROCESS", 0x00000008))
    print("已后台启动服务（托盘会出现耳机图标）。")


def stop_now():
    exe = os.path.join(os.path.dirname(pythonw()), "python.exe")
    if not os.path.exists(exe):
        exe = pythonw()
    subprocess.run([exe, SCRIPT, "--stop"], cwd=BASE)


def main():
    ap = argparse.ArgumentParser(description="耳机线控自启动安装器")
    ap.add_argument("--install", action="store_true", help="写入注册表自启动（默认）")
    ap.add_argument("--uninstall", action="store_true", help="删除注册表自启动")
    ap.add_argument("--status", action="store_true", help="查看自启动状态")
    ap.add_argument("--task", action="store_true", help="改用计划任务（登录延迟10秒，需管理员）")
    ap.add_argument("--untask", action="store_true", help="删除计划任务")
    ap.add_argument("--start", action="store_true", help="立即后台启动服务")
    ap.add_argument("--stop", action="store_true", help="停止正在运行的服务")
    args = ap.parse_args()

    if not os.path.exists(SCRIPT):
        print("找不到 %s" % SCRIPT)
        return 1

    if args.uninstall:
        uninstall_run()
    elif args.untask:
        uninstall_task()
    elif args.task:
        install_task()
    elif args.status:
        status_run()
    elif args.start:
        start_now()
    elif args.stop:
        stop_now()
    else:
        install_run()
    return 0


if __name__ == "__main__":
    sys.exit(main())