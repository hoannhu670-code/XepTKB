import sys
import os


def _install_patch():
    """Nạp thư mục patch/ cạnh file .exe để ghi đè module gốc (hỗ trợ cập nhật nhỏ gọn)."""
    if not getattr(sys, "frozen", False):
        return
    patch_dir = os.path.join(os.path.dirname(sys.executable), "patch")
    if not os.path.isdir(patch_dir):
        return
    import importlib.abc
    import importlib.util

    class _PatchFinder(importlib.abc.MetaPathFinder):
        def find_spec(self, fullname, path, target=None):
            parts = fullname.split(".")
            pkg = os.path.join(patch_dir, *parts, "__init__.py")
            if os.path.isfile(pkg):
                return importlib.util.spec_from_file_location(
                    fullname, pkg,
                    submodule_search_locations=[os.path.dirname(pkg)])
            mod = os.path.join(patch_dir, *parts) + ".py"
            if os.path.isfile(mod):
                return importlib.util.spec_from_file_location(fullname, mod)
            return None

    sys.meta_path.insert(0, _PatchFinder())


_install_patch()


def _say(*a):
    """In an toàn: bản đóng gói windowed có sys.stdout = None."""
    try:
        if sys.stdout:
            print(*a, flush=True)
    except Exception:
        pass


def selftest(out):
    """Kiểm tra nhanh bản đóng gói: xếp dữ liệu mẫu rồi xuất Excel."""
    from tkb import excel, model, solver
    p = model.sample_project()
    p["time_limit"] = 20
    r = solver.solve(p)
    _say("status", r["status"], "lessons", len(r["lessons"]))
    if not r["lessons"]:
        _say("selftest FAILED: không xếp được")
        sys.exit(1)
    excel.export(p, r["lessons"], out)
    _say("ok", out)


if __name__ == "__main__":
    if len(sys.argv) > 2 and sys.argv[1] == "--selftest":
        selftest(sys.argv[2])
    else:
        from tkb.gui import main
        main()
