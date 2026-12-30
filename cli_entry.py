"""Console Windows launcher for interactive CLI commands (UTF-8 enabled)."""
import ctypes
import sys

import bridge
import i18n
from i18n import t


def enable_utf8_console():
    """Force UTF-8 code page and Python text streams on Windows consoles."""
    try:
        kernel = ctypes.windll.kernel32
        kernel.SetConsoleOutputCP(65001)
        kernel.SetConsoleCP(65001)
    except Exception:
        pass
    for name in ("stdin", "stdout", "stderr"):
        stream = getattr(sys, name, None)
        if stream is not None and hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def is_own_console():
    """Return True if this process is the sole owner of its console window."""
    try:
        buf = (ctypes.c_uint32 * 4)()
        count = ctypes.windll.kernel32.GetConsoleProcessList(buf, 4)
        return count == 1
    except Exception:
        return False


def should_pause(argv):
    if "--pause" in argv:
        return True
    return bool(getattr(sys, "frozen", False) and is_own_console())


def main():
    enable_utf8_console()
    i18n.set_language(i18n.detect_language(bridge.ROOT))
    pause = should_pause(sys.argv[1:])
    code = 0
    try:
        code = bridge.main()
    except KeyboardInterrupt:
        print(t("common.stopped"))
        code = 130
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else 1
    except Exception as exc:
        print(t("common.startup_failed"), bridge.failure(exc))
        code = 1
    finally:
        if pause:
            try:
                input("\n" + t("common.press_enter_close"))
            except (EOFError, KeyboardInterrupt, OSError):
                pass
    return code


if __name__ == "__main__":
    raise SystemExit(main())
