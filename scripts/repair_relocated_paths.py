"""Repair relocated paths after moving D:\\MiniMax-H3, D:\\WanGP, and D:\\LocalAI\\Services into D:\\Projects\\video_gen."""
from __future__ import annotations

import ctypes
from ctypes import wintypes
import io
import json
from pathlib import Path
import shutil
import zipfile

ROOT = Path(r"D:\Projects\video_gen")
WANGP = ROOT / "wangp"
COMFYUI = ROOT / "comfyui"
SERVICES = ROOT / "services"
BACKUP_EXPORT = ROOT / "_migration_backup" / "servy_export_before"

OLD_WANGP_BS = r"D:\WanGP"
NEW_WANGP_BS = r"D:\Projects\video_gen\wangp"
OLD_WANGP_FS = "D:/WanGP"
NEW_WANGP_FS = "D:/Projects/video_gen/wangp"

OLD_COMFY_BS = r"D:\MiniMax-H3"
NEW_COMFY_BS = r"D:\Projects\video_gen\comfyui"
OLD_COMFY_FS = "D:/MiniMax-H3"
NEW_COMFY_FS = "D:/Projects/video_gen/comfyui"

OLD_SVC_BS = r"D:\LocalAI\Services"
NEW_SVC_BS = r"D:\Projects\video_gen\services"
OLD_SVC_FS = "D:/LocalAI/Services"
NEW_SVC_FS = "D:/Projects/video_gen/services"


def _setup_kernel32():
    k32 = ctypes.windll.kernel32
    k32.LoadLibraryExW.argtypes = [wintypes.LPCWSTR, wintypes.HANDLE, wintypes.DWORD]
    k32.LoadLibraryExW.restype = wintypes.HMODULE
    k32.FreeLibrary.argtypes = [wintypes.HMODULE]
    k32.FreeLibrary.restype = wintypes.BOOL
    k32.FindResourceW.argtypes = [wintypes.HMODULE, wintypes.LPCWSTR, ctypes.c_void_p]
    k32.FindResourceW.restype = wintypes.HRSRC
    k32.LoadResource.argtypes = [wintypes.HMODULE, wintypes.HRSRC]
    k32.LoadResource.restype = wintypes.HGLOBAL
    k32.LockResource.argtypes = [wintypes.HGLOBAL]
    k32.LockResource.restype = ctypes.c_void_p
    k32.SizeofResource.argtypes = [wintypes.HMODULE, wintypes.HRSRC]
    k32.SizeofResource.restype = wintypes.DWORD
    k32.BeginUpdateResourceW.argtypes = [wintypes.LPCWSTR, wintypes.BOOL]
    k32.BeginUpdateResourceW.restype = wintypes.HANDLE
    k32.UpdateResourceW.argtypes = [
        wintypes.HANDLE, ctypes.c_void_p, wintypes.LPCWSTR, wintypes.WORD, ctypes.c_void_p, wintypes.DWORD
    ]
    k32.UpdateResourceW.restype = wintypes.BOOL
    k32.EndUpdateResourceW.argtypes = [wintypes.HANDLE, wintypes.BOOL]
    k32.EndUpdateResourceW.restype = wintypes.BOOL
    enum_cb = ctypes.WINFUNCTYPE(
        wintypes.BOOL, wintypes.HMODULE, ctypes.c_void_p, wintypes.LPCWSTR, wintypes.WORD, ctypes.c_void_p
    )
    k32.EnumResourceLanguagesW.argtypes = [
        wintypes.HMODULE, ctypes.c_void_p, wintypes.LPCWSTR, enum_cb, ctypes.c_void_p
    ]
    k32.EnumResourceLanguagesW.restype = wintypes.BOOL
    return k32, enum_cb


def replace_paths_str(value: str) -> str:
    pairs = [
        (OLD_WANGP_BS, NEW_WANGP_BS),
        (OLD_WANGP_FS, NEW_WANGP_FS),
        (OLD_COMFY_BS, NEW_COMFY_BS),
        (OLD_COMFY_FS, NEW_COMFY_FS),
        (OLD_SVC_BS, NEW_SVC_BS),
        (OLD_SVC_FS, NEW_SVC_FS),
    ]
    for old, new in pairs:
        value = value.replace(old, new)
    return value


def repair_venv() -> None:
    venv = WANGP / "venv"
    pyvenv = venv / "pyvenv.cfg"
    text = pyvenv.read_text(encoding="utf-8")
    updated = replace_paths_str(text)
    if updated != text:
        pyvenv.write_text(updated, encoding="utf-8")
        print(f"[OK] Updated {pyvenv}")
    else:
        print(f"[SKIP] {pyvenv} already updated")

    scripts = venv / "Scripts"
    text_updated = 0
    for item in sorted(scripts.iterdir()):
        if not item.is_file() or item.suffix.lower() in {".exe", ".dll", ".pyd"}:
            continue
        raw = item.read_bytes()
        try:
            content = raw.decode("utf-8")
        except UnicodeDecodeError:
            continue
        new_content = replace_paths_str(content)
        if new_content != content:
            item.write_bytes(new_content.encode("utf-8"))
            text_updated += 1
    print(f"[OK] Updated {text_updated} text script(s) in {scripts}")

    # Losslessly update uv PE trampoline executables via Win32 UpdateResourceW
    k32, enum_cb = _setup_kernel32()
    RT_RCDATA = ctypes.c_void_p(10)
    LOAD_LIBRARY_AS_DATAFILE = 0x00000002

    exe_updated = 0
    exe_skipped = 0
    for exe in sorted(scripts.glob("*.exe")):
        h = k32.LoadLibraryExW(str(exe), None, LOAD_LIBRARY_AS_DATAFILE)
        if not h:
            raise RuntimeError(f"LoadLibraryExW failed for {exe}")
        try:
            r_py = k32.FindResourceW(h, "UV_PYTHON_PATH", RT_RCDATA)
            if not r_py:
                exe_skipped += 1
                continue
            langs: list[int] = []
            k32.EnumResourceLanguagesW(
                h, RT_RCDATA, "UV_PYTHON_PATH",
                enum_cb(lambda m, t, n, lang, l: (langs.append(lang), True)[1]), 0
            )
            py_bytes = ctypes.string_at(
                k32.LockResource(k32.LoadResource(h, r_py)), k32.SizeofResource(h, r_py)
            )
            r_sc = k32.FindResourceW(h, "UV_SCRIPT_DATA", RT_RCDATA)
            sc_bytes = (
                ctypes.string_at(k32.LockResource(k32.LoadResource(h, r_sc)), k32.SizeofResource(h, r_sc))
                if r_sc else None
            )
        finally:
            k32.FreeLibrary(h)

        py_str = py_bytes.decode("utf-8")
        new_py_str = replace_paths_str(py_str)
        if new_py_str == py_str:
            exe_skipped += 1
            continue
        new_py_bytes = new_py_str.encode("utf-8")

        new_sc_bytes = None
        if sc_bytes is not None:
            buf = io.BytesIO()
            with zipfile.ZipFile(io.BytesIO(sc_bytes), "r") as zin, zipfile.ZipFile(
                buf, "w", compression=zipfile.ZIP_STORED
            ) as zout:
                for info in zin.infolist():
                    payload = zin.read(info.filename)
                    if info.filename == "__main__.py":
                        payload = payload.replace(py_bytes, new_py_bytes)
                    zout.writestr(info, payload)
            new_sc_bytes = buf.getvalue()

        lang = langs[0] if langs else 0
        upd = k32.BeginUpdateResourceW(str(exe), False)
        if not upd:
            raise RuntimeError(f"BeginUpdateResourceW failed for {exe}")
        ok = bool(k32.UpdateResourceW(upd, RT_RCDATA, "UV_PYTHON_PATH", lang, new_py_bytes, len(new_py_bytes)))
        if ok and new_sc_bytes is not None:
            ok = bool(k32.UpdateResourceW(upd, RT_RCDATA, "UV_SCRIPT_DATA", lang, new_sc_bytes, len(new_sc_bytes)))
        if not ok:
            k32.EndUpdateResourceW(upd, True)
            raise RuntimeError(f"UpdateResourceW failed for {exe}")
        if not k32.EndUpdateResourceW(upd, False):
            raise RuntimeError(f"EndUpdateResourceW failed for {exe}")
        exe_updated += 1
    print(f"[OK] Relocated {exe_updated} uv trampoline .exe launcher(s), skipped {exe_skipped}")


def repair_wangp_configs_and_engine() -> None:
    cfg = WANGP / "frame-workflow" / "validation-runtime" / "wgp_config.json"
    raw = cfg.read_text(encoding="utf-8-sig")
    updated = replace_paths_str(raw)
    if updated != raw:
        # Validate JSON before writing
        json.loads(updated)
        cfg.write_text(updated, encoding="utf-8")
        print(f"[OK] Updated {cfg}")
    else:
        print(f"[SKIP] {cfg} already updated")

    engine_py = WANGP / "frame-workflow" / "engine.py"
    src = engine_py.read_text(encoding="utf-8")
    old_line = 'CONFIG = WANGP / "config" / "wgp_config.json"'
    new_line = 'CONFIG = Path(os.environ.get("WANGP_WORKBENCH_CONFIG") or (WANGP / "config" / "wgp_config.json"))'
    if old_line in src:
        engine_py.write_text(src.replace(old_line, new_line, 1), encoding="utf-8")
        print(f"[OK] Updated {engine_py} to honor WANGP_WORKBENCH_CONFIG")
    elif new_line in src:
        print(f"[SKIP] {engine_py} already honors WANGP_WORKBENCH_CONFIG")
    else:
        print(f"[WARN] Could not find expected CONFIG line in {engine_py}")


def reorganize_services_and_generate_servy_configs() -> None:
    logs = SERVICES / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    (SERVICES / "temp").mkdir(parents=True, exist_ok=True)

    log_renames = [
        ("LocalAI-ComfyUI", "ComfyUI"),
        ("LocalAI-WanGP", "WanGP"),
        ("LocalAI-WanGP-Workbench", "WanGP-Workbench"),
    ]
    for old_name, new_name in log_renames:
        src = logs / old_name
        dst = logs / new_name
        if src.exists() and not dst.exists():
            src.rename(dst)
            print(f"[OK] Renamed log dir {src} -> {dst}")
        elif not dst.exists():
            dst.mkdir(parents=True, exist_ok=True)
            print(f"[OK] Created log dir {dst}")

    configs = SERVICES / "configs"
    legacy = configs / "legacy"
    legacy.mkdir(parents=True, exist_ok=True)
    for item in sorted(configs.glob("LocalAI-*.json")):
        target = legacy / item.name
        if not target.exists():
            shutil.move(str(item), str(target))
            print(f"[OK] Archived {item.name} -> {target}")

    # Load from live Servy exports (preserving every stored field) and update paths
    log_dir_map = {
        r"LocalAI-ComfyUI": "ComfyUI",
        r"LocalAI-WanGP-Workbench": "WanGP-Workbench",
        r"LocalAI-WanGP": "WanGP",
    }

    mapping = [
        ("ComfyUI.json", "ComfyUI.json", False),
        ("WanGP.json", "WanGP.json", False),
        ("WanGP-Workbench.json", "WanGP-Workbench.json", True),
    ]
    for export_name, out_name, is_workbench in mapping:
        export_path = BACKUP_EXPORT / export_name
        if not export_path.is_file():
            raise FileNotFoundError(f"Expected Servy export missing: {export_path}")
        data = json.loads(export_path.read_text(encoding="utf-8-sig"))
        for field in ("ExecutablePath", "StartupDirectory", "Parameters", "StdoutPath", "StderrPath", "EnvironmentVariables"):
            val = data.get(field)
            if isinstance(val, str) and val:
                val = replace_paths_str(val)
                if field in ("StdoutPath", "StderrPath"):
                    for old_seg, new_seg in log_dir_map.items():
                        val = val.replace(f"\\{old_seg}\\", f"\\{new_seg}\\")
                data[field] = val
        if is_workbench:
            env = data.get("EnvironmentVariables") or ""
            cfg_kv = "WANGP_WORKBENCH_CONFIG=D:/Projects/video_gen/wangp/frame-workflow/validation-runtime/wgp_config.json"
            if "WANGP_WORKBENCH_CONFIG=" not in env:
                env = env.rstrip(";") + ";" + cfg_kv if env else cfg_kv
                data["EnvironmentVariables"] = env

        out_path = configs / out_name
        out_path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"[OK] Generated updated Servy config: {out_path}")

    # Also update the Chinese-named config copy if present so there is no stale duplicate in configs/
    old_cn = configs / "WanGP \u5de5\u4f5c\u53f0.json"
    if old_cn.exists():
        shutil.move(str(old_cn), str(legacy / old_cn.name))
        print(f"[OK] Archived previous {old_cn.name} -> legacy/")


def main() -> None:
    repair_venv()
    repair_wangp_configs_and_engine()
    reorganize_services_and_generate_servy_configs()
    print("[OK] All relocated paths repaired successfully.")


if __name__ == "__main__":
    main()
