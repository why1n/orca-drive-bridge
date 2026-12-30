"""Windowed Windows launcher. Attach to the invoking terminal only for CLI commands."""
import ctypes
import sys


def console():
    if any(stream is None for stream in (sys.stdin, sys.stdout, sys.stderr)):
        kernel = ctypes.windll.kernel32
        if not kernel.GetConsoleWindow() and not kernel.AttachConsole(-1):
            kernel.AllocConsole()
        if sys.stdin is None:
            sys.stdin = open("CONIN$", "r", encoding="utf-8")
        if sys.stdout is None:
            sys.stdout = open("CONOUT$", "w", encoding="utf-8", buffering=1)
        if sys.stderr is None:
            sys.stderr = sys.stdout


def main():
    if sys.argv[1:] == ["--internal-dialog"]:
        try:
            import ui_dialog
            ui_dialog.main()
            return 0
        except Exception:
            return 1
    if len(sys.argv) == 1:
        import tray_bridge
        return tray_bridge.main()
    console()
    import bridge
    try:
        return bridge.main()
    except KeyboardInterrupt:
        return 130
    except Exception as exc:
        print("启动或执行失败", bridge.failure(exc))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
