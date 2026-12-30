"""One modal dialog per process. The tray never imports Tk on its worker thread."""
import json
import sys


def main():
    import tkinter as tk
    from tkinter import ttk, scrolledtext

    payload = json.loads(sys.stdin.buffer.read())
    if isinstance(payload, dict):
        title = payload["title"]
        body = payload["body"]
        approve = payload.get("approve")
        close_label = payload.get("close")
        cancel_label = payload.get("cancel")
    else:
        title, body, approve = payload[:3]
        close_label = payload[3] if len(payload) > 3 else None
        cancel_label = payload[4] if len(payload) > 4 else None
    if not cancel_label:
        cancel_label = "Defer" if (approve or close_label) else "OK"

    window = tk.Tk()
    decision = b""
    try:
        window.title("Orca Drive Bridge · " + title)
        window.minsize(480, 300)
        ttk.Label(window, text=title, wraplength=620).pack(anchor="w", padx=16, pady=12)
        text = scrolledtext.ScrolledText(window, wrap="word", width=78, height=20)
        text.insert("1.0", body)
        text.configure(state="disabled")
        text.pack(fill="both", expand=True, padx=16)
        bar = ttk.Frame(window)
        bar.pack(fill="x", padx=16, pady=12)

        def accept():
            nonlocal decision
            decision = b"APPROVED"
            window.quit()

        def close_task():
            nonlocal decision
            decision = b"CLOSED"
            window.quit()

        if approve:
            ttk.Button(bar, text=approve, command=accept).pack(side="right")
        if close_label:
            ttk.Button(bar, text=close_label, command=close_task).pack(side="right", padx=(0, 8))
        ttk.Button(bar, text=cancel_label, command=window.quit).pack(side="right", padx=8)
        window.protocol("WM_DELETE_WINDOW", window.quit)
        window.bind("<Escape>", lambda event: window.quit())
        window.report_callback_exception = lambda *_: window.quit()
        window.lift()
        window.mainloop()
    finally:
        window.destroy()
    # No output, cancellation, and abnormal exits are never approval or closure.
    if decision:
        sys.stdout.buffer.write(decision)
        sys.stdout.buffer.flush()


if __name__ == "__main__":
    main()
