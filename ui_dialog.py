"""One modal dialog per process. The tray never imports Tk on its worker thread."""
import json
import sys


def main():
    import tkinter as tk
    from tkinter import ttk, scrolledtext

    title, body, approve = json.loads(sys.stdin.buffer.read())
    window = tk.Tk()
    accepted = False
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
            nonlocal accepted
            accepted = True
            window.quit()

        if approve:
            ttk.Button(bar, text=approve, command=accept).pack(side="right")
        ttk.Button(bar, text="暂缓" if approve else "确定",
                   command=window.quit).pack(side="right", padx=8)
        window.protocol("WM_DELETE_WINDOW", window.quit)
        window.bind("<Escape>", lambda event: window.quit())
        window.report_callback_exception = lambda *_: window.quit()
        window.lift()
        window.mainloop()
    finally:
        window.destroy()
    # No output, cancellation, and abnormal exits are never approval.
    if accepted:
        sys.stdout.buffer.write(b"APPROVED")
        sys.stdout.buffer.flush()


if __name__ == "__main__":
    main()
