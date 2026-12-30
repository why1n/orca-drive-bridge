"""Console Windows launcher for interactive CLI commands."""
import sys

import bridge


def main():
    try:
        return bridge.main()
    except KeyboardInterrupt:
        print("已停止")
        return 130
    except Exception as exc:
        print("启动或执行失败", bridge.failure(exc))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
