"""当前用户的 Windows 图片候选应用。默认程序选择始终留给系统。"""

import ctypes
import os
import sys
from pathlib import Path

from .widget import IMAGE_SUFFIXES

TITLE = "昌瑞看图"
APP_ID = "ChangRui.Toolbox.Viewer"
PROG_ID = "ChangRui.Toolbox.Image"
CAP = r"Software\ChangRui\Toolbox\Capabilities"
CLASSES = r"Software\Classes"


def registration(executable: Path, script: Path | None = None) -> list[tuple[str, str, str]]:
    """返回 HKCU 内的值，脚本模式不接管通用 Python 解释器的注册。"""
    command = f'"{executable}" '
    if script:
        command += f'"{script}" '
    command += '"%1"'
    icon = script.parent / "icon" / "icon.ico" if script else executable
    icon_value = f'"{icon}",0'
    prog = rf"{CLASSES}\{PROG_ID}"
    entries = [
        (prog, "", "昌瑞图片"),
        (prog + r"\DefaultIcon", "", icon_value),
        (prog + r"\shell\open\command", "", command),
        (prog + r"\Application", "ApplicationName", TITLE),
        (prog + r"\Application", "ApplicationIcon", icon_value),
        (CAP, "ApplicationName", TITLE),
        (CAP, "ApplicationIcon", icon_value),
        (CAP, "ApplicationDescription", "打开图片、连续翻图、查看像素坐标和两点测距"),
        (r"Software\RegisteredApplications", APP_ID, CAP),
    ]
    if not script:
        app = rf"{CLASSES}\Applications\{executable.name}"
        entries.extend(
            [
                (app, "FriendlyAppName", TITLE),
                (app + r"\shell\open\command", "", command),
                (app + r"\DefaultIcon", "", icon_value),
            ]
        )
    for ext in IMAGE_SUFFIXES:
        entries.extend(
            [(rf"{CLASSES}\{ext}\OpenWithProgids", PROG_ID, ""), (CAP + r"\FileAssociations", ext, PROG_ID)]
        )
        if not script:
            entries.append((app + r"\SupportedTypes", ext, ""))
    return entries


def register_viewer() -> None:
    import winreg

    exe = Path(sys.executable)
    script = None
    if not getattr(sys, "frozen", False):
        script = Path(__file__).resolve().parents[2] / "main.py"
        if exe.with_name("pythonw.exe").is_file():
            exe = exe.with_name("pythonw.exe")
    for path, name, value in registration(exe, script):
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, path, 0, winreg.KEY_SET_VALUE) as key:
            winreg.SetValueEx(key, name, 0, winreg.REG_SZ, value)
    ctypes.windll.shell32.SHChangeNotify(0x08000000, 0, None, None)


def choose_default(parent) -> None:
    from PySide6.QtWidgets import QMessageBox

    if sys.platform != "win32":
        QMessageBox.information(parent, TITLE, "此功能适用于 Windows。")
        return
    question = QMessageBox(parent)
    question.setWindowTitle("设为看图应用")
    question.setText("将昌瑞看图加入 Windows「打开方式」？")
    question.setInformativeText(
        "支持 JPG、JPEG、PNG、BMP、TIF、TIFF 和 WebP。\n\n"
        "只为当前用户添加候选项，现有默认应用不变。注册后可到系统设置选择默认格式，"
        "或右键图片选择「打开方式 → 昌瑞看图 → 始终」。\n\n"
        "请将程序保留在当前位置。移动后可重新注册。"
    )
    add = question.addButton("添加并打开设置", QMessageBox.ButtonRole.AcceptRole)
    only = question.addButton("只添加候选", QMessageBox.ButtonRole.ActionRole)
    question.addButton(QMessageBox.StandardButton.Cancel)
    question.exec()
    if question.clickedButton() not in (add, only):
        return
    try:
        register_viewer()
        parent.notice_label.setText("已添加到 Windows 打开方式 · 昌瑞看图")
        if question.clickedButton() == add:
            os.startfile("ms-settings:defaultapps?registeredAppUser=" + APP_ID)
    except OSError as exc:
        QMessageBox.warning(parent, TITLE, f"Windows 设置未完成\n{exc}")
