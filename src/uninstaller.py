# -*- coding: utf-8 -*-
# ============================================================
#  视频缓存抓取 / Video Cache Grabber
#  License: Non-Commercial License (see LICENSE)
#  Author 作者 : Glum Ghost (666906)
#  GitHub      : https://github.com/666906
#  Email       : 1909572420@qq.com
# ============================================================
"""独立卸载程序入口（供 PyInstaller 打包为 卸载软件.exe）。

双击后：
  1. 弹出中文/English 确认框，说明将停止服务、移除本软件安全证书、删除软件目录；
  2. 询问是否同时删除配置/记录/缓存（默认保留；绝不删除已保存的视频）；
  3. 如发现历史遗留的 mitmproxy 根证书，单独询问是否一并移除；
  4. 复制自身到 %TEMP% 后退出，由临时副本完成清理并自动删除临时目录。

支持 --silent / --target / --data-dir / --delete-data / --cleanup-legacy-certs /
--result-file 等参数供自动化验证；普通用户不需要传任何参数。
--data-dir 仅作为候选数据目录：只有通过强数据标记、白名单与工作目录保护校验后才会被清理。
证书清理失败时会中止删除软件/数据目录并提示以管理员身份重试。
"""
from __future__ import annotations

import ctypes
import json
import os
import shutil
import subprocess
import sys
import tempfile

import uninstall_core as uc

MB_OK = 0x00000000
MB_YESNOCANCEL = 0x00000003
MB_YESNO = 0x00000004
MB_ICONERROR = 0x00000010
MB_ICONQUESTION = 0x00000020
MB_ICONWARNING = 0x00000030
MB_ICONINFORMATION = 0x00000040
MB_DEFBUTTON1 = 0x00000000
MB_DEFBUTTON2 = 0x00000100
MB_DEFBUTTON3 = 0x00000200
MB_TOPMOST = 0x00040000
IDOK = 1
IDCANCEL = 2
IDYES = 6
IDNO = 7

TITLE_ZH = "卸载缓存视频抓取软件"
TITLE_EN = "Uninstall Video Cache Grabber"


def _parse_args(argv):
    opts = {
        "apply": False,
        "silent": False,
        "delete_data": False,
        "cleanup_legacy_certs": False,
        "target": "",
        "data_dir": "",
        "temp_dir": "",
        "start_cwd": "",
        "wait_pid": 0,
        "result_file": "",
    }
    i = 0
    args = list(argv or [])
    while i < len(args):
        a = args[i]
        if a == "--apply":
            opts["apply"] = True
        elif a == "--silent":
            opts["silent"] = True
        elif a == "--delete-data":
            opts["delete_data"] = True
        elif a == "--cleanup-legacy-certs":
            opts["cleanup_legacy_certs"] = True
        elif a in ("--target", "--data-dir", "--temp-dir", "--wait-pid", "--result-file", "--start-cwd"):
            if i + 1 >= len(args):
                break
            i += 1
            val = args[i]
            if a == "--target":
                opts["target"] = val
            elif a == "--data-dir":
                opts["data_dir"] = val
            elif a == "--temp-dir":
                opts["temp_dir"] = val
            elif a == "--wait-pid":
                try:
                    opts["wait_pid"] = int(val)
                except Exception:
                    opts["wait_pid"] = 0
            elif a == "--result-file":
                opts["result_file"] = val
            elif a == "--start-cwd":
                opts["start_cwd"] = val
        i += 1
    return opts


def _detect_lang(data_dir):
    """优先读取软件设置里的界面语言，其次跟随 Windows 显示语言。"""
    try:
        cfg_path = os.path.join(data_dir, "config.json")
        with open(cfg_path, "r", encoding="utf-8") as f:
            cfg = json.load(f)
        if isinstance(cfg, dict):
            v = str(cfg.get("language") or "").strip().lower()
            if v in ("en", "en-us", "en-gb", "english"):
                return "en"
            if v in ("zh", "zh-cn", "zh-hans", "chinese"):
                return "zh"
    except Exception:
        pass
    if os.name == "nt":
        try:
            lang_id = int(ctypes.windll.kernel32.GetUserDefaultUILanguage()) & 0x3FF
            return "zh" if lang_id == 0x04 else "en"
        except Exception:
            pass
    return "zh"


def _msg(text, flags=MB_OK, lang="zh"):
    title = TITLE_EN if lang == "en" else TITLE_ZH
    if os.name != "nt":
        print(text)
        return IDOK
    try:
        return int(ctypes.windll.user32.MessageBoxW(None, text, title, flags | MB_TOPMOST))
    except Exception:
        return IDOK


def _write_json(path, data):
    if not path:
        return False
    try:
        parent = os.path.dirname(os.path.abspath(path))
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        return True
    except Exception:
        return False


def _confirm_dialogs(opts, target, data_dir, lang):
    """弹出确认框；返回 (proceed, delete_data, cleanup_legacy)。"""
    silent = bool(opts["silent"])
    if silent:
        return True, bool(opts["delete_data"]), bool(opts["cleanup_legacy_certs"])

    if lang == "en":
        text = (
            "Uninstall Video Cache Grabber?\n\n"
            "This will:\n"
            "• Stop the running app and background capture service, restoring normal networking\n"
            "• Remove this app's trusted root certificate (mitmproxy CA)\n"
            "• Delete the app folder\n\n"
            "Your saved video files will NOT be deleted."
        )
    else:
        text = (
            "确定要卸载「缓存视频抓取软件」吗？\n\n"
            "将执行：\n"
            "• 停止正在运行的软件和后台保存服务，恢复正常联网\n"
            "• 移除本软件安装的 Windows 受信任根证书（mitmproxy CA 证书）\n"
            "• 删除软件所在目录\n\n"
            "你已保存的视频文件不会被删除。"
        )
    if _msg(text, MB_YESNO | MB_ICONWARNING | MB_DEFBUTTON2, lang) != IDYES:
        return False, False, False

    if lang == "en":
        data_text = (
            "Also delete the app's settings, download history, sign-in data and cache?\n\n"
            "Yes — delete the local app data as well.\n"
            "No — keep settings and history for a future reinstall.\n"
            "Cancel — abort uninstalling.\n\n"
            "Saved video files are never deleted either way."
        )
    else:
        data_text = (
            "是否同时删除本软件的配置、下载记录、登录态和缓存？\n\n"
            "「是」：一并删除上述本地数据。\n"
            "「否」：保留配置和记录，方便以后重新安装。\n"
            "「取消」：放弃卸载。\n\n"
            "无论选择哪项，都不会删除你已保存的视频文件。"
        )
    r = _msg(data_text, MB_YESNOCANCEL | MB_ICONQUESTION | MB_DEFBUTTON2, lang)
    if r == IDCANCEL:
        return False, False, False
    delete_data = (r == IDYES)

    legacy = []
    try:
        _thumb, legacy = uc.detect_legacy_certificates(data_dir)
    except Exception:
        legacy = []
    cleanup_legacy = bool(opts["cleanup_legacy_certs"])
    if legacy:
        n = len(legacy)
        if lang == "en":
            legacy_text = (
                f"Found {n} legacy mitmproxy root certificate(s) in Windows Trusted Root store, "
                "possibly left by older versions or regenerated certificates.\n\n"
                "Remove these legacy mitmproxy certificate(s) as well?"
            )
        else:
            legacy_text = (
                f"检测到 {n} 个历史遗留的 mitmproxy 根证书，可能是旧版本或重新生成证书时留下的。\n\n"
                "是否把这些历史 mitmproxy 证书也一并移除？"
            )
        cleanup_legacy = (_msg(legacy_text, MB_YESNO | MB_ICONQUESTION | MB_DEFBUTTON1, lang) == IDYES)
    return True, delete_data, cleanup_legacy


def _build_result_text(result, lang):
    removed = []
    for r in result.get("removed_thumbprints") or []:
        t = str(r.get("thumbprint") or "").upper()
        if t and t not in removed:
            removed.append(t)
    current = str(result.get("current_thumbprint") or "").upper()
    cur_removed = bool(current and current in removed)
    legacy_removed = len([t for t in removed if t != current])
    errors = list(result.get("errors") or [])
    warnings = [str(w) for w in (result.get("warnings") or []) if str(w).strip()]
    if lang == "en":
        lines = ["Uninstall complete." if result.get("ok") else "Uninstall finished with warnings/errors."]
        lines.append("")
        if removed:
            if cur_removed and legacy_removed:
                lines.append(f"• Removed {len(removed)} trusted root certificate(s) (including {legacy_removed} legacy one(s))")
            else:
                lines.append(f"• Removed {len(removed)} trusted root certificate(s)")
        elif not result.get("cert_failures"):
            lines.append("• No certificate needed removal (not installed or already clean)")
        if result.get("processes_before") or result.get("processes_stopped"):
            lines.append("• Stopped the app and background processes")
            nr = result.get("network_restore") or {}
            if nr.get("ok") and not nr.get("skipped"):
                lines.append("• Restored normal networking")
        if result.get("app_dir_removed"):
            lines.append("• Deleted the app folder")
        if result.get("delete_data"):
            if result.get("data_dir_removed"):
                lines.append("• Deleted settings, history and cache")
        else:
            lines.append("• Kept settings and download history")
        if errors:
            lines.append("")
            lines.append("Issues:")
            for e in errors[:3]:
                lines.append("• " + str(e))
            if len(errors) > 3:
                lines.append(f"• …and {len(errors) - 3} more; see vcg_uninstaller_last.json in %TEMP%")
        else:
            lines.append("")
            lines.append("Saved video files were NOT deleted.")
        if warnings:
            lines.append("")
            lines.append("Notes:")
            for w in warnings[:3]:
                lines.append("• " + w)
            if len(warnings) > 3:
                lines.append(f"• …and {len(warnings) - 3} more; see vcg_uninstaller_last.json in %TEMP%")
        return "\n".join(lines)

    lines = ["卸载完成。" if result.get("ok") else "卸载已完成，但存在以下问题："]
    lines.append("")
    if removed:
        if cur_removed and legacy_removed:
            lines.append(f"• 已移除 Windows 受信任根证书 {len(removed)} 个（含历史遗留 {legacy_removed} 个）")
        else:
            lines.append(f"• 已移除 Windows 受信任根证书 {len(removed)} 个")
    elif not result.get("cert_failures"):
        lines.append("• 未发现需要移除的证书（可能尚未安装或已清理）")
    if result.get("processes_before") or result.get("processes_stopped"):
        lines.append("• 已停止本软件与后台进程")
        nr = result.get("network_restore") or {}
        if nr.get("ok") and not nr.get("skipped"):
            lines.append("• 已恢复普通联网")
    if result.get("app_dir_removed"):
        lines.append("• 已删除软件目录")
    if result.get("delete_data"):
        if result.get("data_dir_removed"):
            lines.append("• 已删除配置、下载记录与缓存")
    else:
        lines.append("• 已保留配置与下载记录")
    if errors:
        lines.append("")
        lines.append("需要处理：")
        for e in errors[:3]:
            lines.append("• " + str(e))
        if len(errors) > 3:
            lines.append(f"• 其余 {len(errors) - 3} 项见 %TEMP%\\vcg_uninstaller_last.json")
    else:
        lines.append("")
        lines.append("你已保存的视频文件未被删除。")
    if warnings:
        lines.append("")
        lines.append("提示：")
        for w in warnings[:3]:
            lines.append("• " + w)
        if len(warnings) > 3:
            lines.append(f"• 其余 {len(warnings) - 3} 项见 %TEMP%\\vcg_uninstaller_last.json")
    return "\n".join(lines)


def _show_result(result, lang):
    text = _build_result_text(result, lang)
    flags = MB_OK | (MB_ICONINFORMATION if result.get("ok") else MB_ICONWARNING)
    _msg(text, flags, lang)


def _apply_mode(opts):
    silent = bool(opts["silent"])
    target = os.path.abspath(opts.get("target") or uc.installed_app_dir())
    data_dir = os.path.abspath(opts.get("data_dir") or uc.default_data_dir())
    lang = _detect_lang(data_dir)
    temp_dir = opts.get("temp_dir") or ""
    wait_pid = int(opts.get("wait_pid") or 0)

    # 切出目标目录，避免当前工作目录占用导致无法删除
    old_cwd = ""
    try:
        old_cwd = os.getcwd()
        os.chdir(temp_dir if (temp_dir and os.path.isdir(temp_dir)) else tempfile.gettempdir())
    except Exception:
        pass

    try:
        result = uc.perform_uninstall(
            target,
            data_dir=data_dir,
            delete_data=bool(opts["delete_data"]),
            cleanup_legacy=bool(opts["cleanup_legacy_certs"]),
            parent_pid=wait_pid or None,
            # H1/R7：--data-dir 只是候选路径，绝不自动授予自定义目录删除权限；
            # 只有默认数据根，或环境变量 DY_DATA_DIR 精确指向且通过强标记/白名单校验的目录才可清理。
            allow_custom_data_dir=None,
            start_cwd=(opts.get("start_cwd") or old_cwd or None),
        )
    finally:
        if old_cwd:
            try:
                if os.path.isdir(old_cwd):
                    os.chdir(old_cwd)
            except Exception:
                pass
    # 始终写一份最近一次结果供排错；调用方指定 result-file 时同时写入该文件
    _write_json(os.path.join(tempfile.gettempdir(), "vcg_uninstaller_last.json"), result)
    if opts.get("result_file"):
        _write_json(opts["result_file"], result)

    if not silent:
        _show_result(result, lang)
    # 证书清理失败时保留临时副本（卸载器自身）以便用户以管理员身份重试，不自动清理。
    if temp_dir and not result.get("aborted_for_cert"):
        uc.schedule_self_cleanup(temp_dir)
    return 0 if result.get("ok") else 1


def _launcher_mode(opts):
    silent = bool(opts["silent"])
    target = os.path.abspath(opts.get("target") or uc.installed_app_dir())
    data_dir = os.path.abspath(opts.get("data_dir") or uc.default_data_dir())
    lang = _detect_lang(data_dir)

    if not uc.is_app_dir(target):
        if silent or opts.get("result_file"):
            failure = {
                "ok": False,
                "target_dir": target,
                "data_dir": data_dir,
                "delete_data": bool(opts["delete_data"]),
                "cleanup_legacy": bool(opts["cleanup_legacy_certs"]),
                "current_thumbprint": "",
                "cert_file": "",
                "legacy_detected": [],
                "removed_thumbprints": [],
                "cert_failures": [],
                "processes_before": [],
                "processes_stopped": [],
                "processes_remaining": [],
                "network_restore": {},
                "app_dir_removed": False,
                "data_dir_removed": False,
                "errors": ["目标目录不像本软件目录，已停止卸载"],
                "warnings": [],
            }
            _write_json(os.path.join(tempfile.gettempdir(), "vcg_uninstaller_last.json"), failure)
            if opts.get("result_file"):
                _write_json(opts["result_file"], failure)
        if not silent:
            if lang == "en":
                text = ("Cannot uninstall: this folder does not look like Video Cache Grabber.\n\n"
                        "Put 卸载软件.exe inside the app folder, or extract the portable package again and retry.")
            else:
                text = ("无法卸载：当前目录不像「缓存视频抓取软件」的目录。\n\n"
                        "请把「卸载软件.exe」放在软件目录中，或重新解压便携包后再运行。")
            _msg(text, MB_OK | MB_ICONERROR, lang)
        return 1

    proceed, delete_data, cleanup_legacy = _confirm_dialogs(opts, target, data_dir, lang)
    if not proceed:
        return 0

    # 卸载程序自身位于待删除目录时，先复制到 %TEMP% 再启动副本，避免文件被占用
    frozen = bool(getattr(sys, "frozen", False))
    running_exe = os.path.abspath(sys.executable) if frozen else ""
    if frozen and uc.is_path_under(running_exe, target):
        try:
            temp_dir = tempfile.mkdtemp(prefix="vcg_uninstall_")
            child_exe = os.path.join(temp_dir, os.path.basename(running_exe) or "卸载软件.exe")
            shutil.copy2(running_exe, child_exe)
            cmd = [
                child_exe, "--apply",
                "--target", target,
                "--data-dir", data_dir,
                "--temp-dir", temp_dir,
                "--wait-pid", str(os.getpid()),
            ]
            try:
                cmd += ["--start-cwd", os.getcwd()]
            except Exception:
                pass
            if delete_data:
                cmd.append("--delete-data")
            if cleanup_legacy:
                cmd.append("--cleanup-legacy-certs")
            if silent:
                cmd.append("--silent")
            if opts.get("result_file"):
                cmd += ["--result-file", opts["result_file"]]
            subprocess.Popen(
                cmd,
                cwd=temp_dir,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=uc.CREATE_NO_WINDOW if os.name == "nt" else 0,
            )
            return 0
        except Exception as e:
            if not silent:
                msg_text = (f"Failed to start the uninstall worker:\n{e}" if lang == "en"
                            else f"启动卸载进程失败：\n{e}")
                _msg(msg_text, MB_OK | MB_ICONERROR, lang)
            return 1

    # 未打包脚本或卸载程序位于目标目录之外：直接在当前进程完成
    opts.update({
        "target": target,
        "data_dir": data_dir,
        "delete_data": delete_data,
        "cleanup_legacy_certs": cleanup_legacy,
    })
    return _apply_mode(opts)


def main(argv=None):
    opts = _parse_args(sys.argv[1:] if argv is None else argv)
    if opts["apply"]:
        return _apply_mode(opts)
    return _launcher_mode(opts)


if __name__ == "__main__":
    sys.exit(main())