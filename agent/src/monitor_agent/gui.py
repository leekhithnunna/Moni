"""Small tkinter dialogs for the background agent (pythonw has no console).

Same gate as the console: the full consent notice must be accepted, then a
login, before anything is recorded. Closing a dialog counts as "no".
tkinter ships with the python.org Windows installer; if it can't open a
window, the caller treats that as declined and records nothing.
"""

from __future__ import annotations

import logging
import tkinter as tk
from collections.abc import Callable
from tkinter import ttk

log = logging.getLogger(__name__)

TITLE = "Monitor agent"


class GuiUnavailable(RuntimeError):
    pass


def _root() -> tk.Tk:
    try:
        root = tk.Tk()
    except tk.TclError as exc:
        raise GuiUnavailable(str(exc)) from exc
    root.title(TITLE)
    root.resizable(False, False)
    root.attributes("-topmost", True)  # started at sign-in: don't hide behind windows
    return root


def _center(root: tk.Tk) -> None:
    root.update_idletasks()
    x = (root.winfo_screenwidth() - root.winfo_width()) // 2
    y = (root.winfo_screenheight() - root.winfo_height()) // 3
    root.geometry(f"+{max(x, 0)}+{max(y, 0)}")
    root.focus_force()


def ask_consent(notice: str) -> bool:
    """Show the full notice; True only if 'I agree' is clicked."""
    root = _root()
    answer = {"agreed": False}
    frame = ttk.Frame(root, padding=16)
    frame.pack(fill="both", expand=True)
    text = tk.Text(frame, width=70, height=24, wrap="word", font=("Consolas", 10))
    text.insert("1.0", notice.strip("\n"))
    text.configure(state="disabled")
    text.pack(fill="both", expand=True)

    def agree() -> None:
        answer["agreed"] = True
        root.destroy()

    buttons = ttk.Frame(frame, padding=(0, 12, 0, 0))
    buttons.pack(fill="x")
    ttk.Button(buttons, text="Decline", command=root.destroy).pack(side="right")
    ttk.Button(buttons, text="I agree", command=agree).pack(side="right", padx=8)
    root.protocol("WM_DELETE_WINDOW", root.destroy)
    _center(root)
    root.mainloop()
    return answer["agreed"]


def ask_login(
    default_username: str | None, try_login: Callable[[str, str], str | None]
) -> bool:
    """Username/password form. try_login returns None on success or an error to
    show (wrong password, server unreachable); the person can retry or cancel."""
    root = _root()
    result = {"ok": False}
    frame = ttk.Frame(root, padding=16)
    frame.pack(fill="both", expand=True)
    ttk.Label(
        frame,
        text="Log in to start recording.\nNothing is recorded while you are logged out.",
    ).grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, 12))
    user_var = tk.StringVar(value=default_username or "")
    pass_var = tk.StringVar()
    ttk.Label(frame, text="Username").grid(row=1, column=0, sticky="w")
    user_entry = ttk.Entry(frame, textvariable=user_var, width=28)
    user_entry.grid(row=1, column=1, pady=2)
    ttk.Label(frame, text="Password").grid(row=2, column=0, sticky="w")
    pass_entry = ttk.Entry(frame, textvariable=pass_var, show="•", width=28)
    pass_entry.grid(row=2, column=1, pady=2)
    error = ttk.Label(frame, text="", foreground="#b3261e", wraplength=320)
    error.grid(row=3, column=0, columnspan=2, sticky="w", pady=(8, 0))

    def submit(_event: object = None) -> None:
        error.configure(text="Logging in…")
        root.update_idletasks()
        message = try_login(user_var.get().strip(), pass_var.get())
        pass_var.set("")
        if message is None:
            result["ok"] = True
            root.destroy()
        else:
            error.configure(text=message)
            pass_entry.focus_set()

    buttons = ttk.Frame(frame, padding=(0, 12, 0, 0))
    buttons.grid(row=4, column=0, columnspan=2, sticky="e")
    ttk.Button(buttons, text="Not now", command=root.destroy).pack(side="right")
    ttk.Button(buttons, text="Log in", command=submit).pack(side="right", padx=8)
    root.bind("<Return>", submit)
    root.protocol("WM_DELETE_WINDOW", root.destroy)
    _center(root)
    (pass_entry if default_username else user_entry).focus_set()
    root.mainloop()
    return result["ok"]


def ask_server(current_url: str, try_save: Callable[[str, str], str | None]) -> bool:
    """First-run setup: server address + optional CA file. try_save returns None
    when saved, or an error to show; Cancel/close = False (nothing configured)."""
    from tkinter import filedialog

    root = _root()
    result = {"ok": False}
    frame = ttk.Frame(root, padding=16)
    frame.pack(fill="both", expand=True)
    ttk.Label(
        frame,
        text="Which Monitor server should this agent use?\n"
        "Use the address you were given (https://…).",
    ).grid(row=0, column=0, columnspan=3, sticky="w", pady=(0, 12))
    url_var = tk.StringVar(value=current_url)
    ca_var = tk.StringVar()
    ttk.Label(frame, text="Server").grid(row=1, column=0, sticky="w")
    url_entry = ttk.Entry(frame, textvariable=url_var, width=40)
    url_entry.grid(row=1, column=1, columnspan=2, pady=2, sticky="we")
    ttk.Label(frame, text="CA file").grid(row=2, column=0, sticky="w")
    ttk.Entry(frame, textvariable=ca_var, width=32).grid(row=2, column=1, pady=2)

    def browse() -> None:
        path = filedialog.askopenfilename(
            parent=root,
            title="CA certificate (ca.pem)",
            filetypes=[("Certificates", "*.pem *.crt *.cer"), ("All files", "*")],
        )
        if path:
            ca_var.set(path)

    ttk.Button(frame, text="Browse…", command=browse).grid(row=2, column=2, padx=(6, 0))
    ttk.Label(frame, text="Only for a LAN test server; leave empty otherwise.").grid(
        row=3, column=1, columnspan=2, sticky="w"
    )
    error = ttk.Label(frame, text="", foreground="#b3261e", wraplength=360)
    error.grid(row=4, column=0, columnspan=3, sticky="w", pady=(8, 0))

    def submit(_event: object = None) -> None:
        error.configure(text="Checking…")
        root.update_idletasks()
        message = try_save(url_var.get().strip(), ca_var.get().strip())
        if message is None:
            result["ok"] = True
            root.destroy()
        else:
            error.configure(text=message)

    buttons = ttk.Frame(frame, padding=(0, 12, 0, 0))
    buttons.grid(row=5, column=0, columnspan=3, sticky="e")
    ttk.Button(buttons, text="Cancel", command=root.destroy).pack(side="right")
    ttk.Button(buttons, text="Save", command=submit).pack(side="right", padx=8)
    root.bind("<Return>", submit)
    root.protocol("WM_DELETE_WINDOW", root.destroy)
    _center(root)
    url_entry.focus_set()
    root.mainloop()
    return result["ok"]


def message(text: str, error: bool = False) -> None:
    """A plain OK box, for setup run without a terminal (double-clicked app)."""
    from tkinter import messagebox

    root = _root()
    root.withdraw()
    (messagebox.showerror if error else messagebox.showinfo)(TITLE, text, parent=root)
    root.destroy()
