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


TryRegister = Callable[[str, str, str, str], str | None]


def ask_login(
    default_username: str | None,
    try_login: Callable[[str, str], str | None],
    try_register: TryRegister | None = None,
) -> bool:
    """Username/password form. try_login returns None on success or an error to
    show (wrong password, server unreachable); the person can retry or cancel.
    With try_register, a "Create account…" button opens the sign-up form; a
    successful sign-up also logs in, which closes this window too."""
    root = _root()
    result = {"ok": False}
    frame = ttk.Frame(root, padding=16)
    frame.pack(fill="both", expand=True)
    intro = "Log in to start recording.\nNothing is recorded while you are logged out."
    if try_register is not None:
        intro += (
            "\n\nNew user? Click “Create account…” first "
            "(you need the invite code from your admin)."
        )
    ttk.Label(frame, text=intro, wraplength=380, justify="left").grid(
        row=0, column=0, columnspan=2, sticky="w", pady=(0, 12)
    )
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

    def create_account() -> None:
        assert try_register is not None
        if _register_dialog(root, try_register):
            result["ok"] = True
            root.destroy()

    buttons = ttk.Frame(frame, padding=(0, 12, 0, 0))
    buttons.grid(row=4, column=0, columnspan=2, sticky="we")
    if try_register is not None:
        ttk.Button(buttons, text="Create account…", command=create_account).pack(
            side="left"
        )
    ttk.Button(buttons, text="Not now", command=root.destroy).pack(side="right")
    ttk.Button(buttons, text="Log in", command=submit).pack(side="right", padx=8)
    root.bind("<Return>", submit)
    root.protocol("WM_DELETE_WINDOW", root.destroy)
    _center(root)
    (pass_entry if default_username else user_entry).focus_set()
    root.mainloop()
    return result["ok"]


def _register_dialog(parent: tk.Tk, try_register: TryRegister) -> bool:
    """Modal sign-up form over the login window. True once the account exists
    and is logged in; Back/close = False (back to the login form)."""
    win = tk.Toplevel(parent)
    win.title(f"{TITLE}: create account")
    win.resizable(False, False)
    win.transient(parent)
    win.attributes("-topmost", True)
    done = {"ok": False}
    frame = ttk.Frame(win, padding=16)
    frame.pack(fill="both", expand=True)
    ttk.Label(
        frame,
        text="Create your Monitor account.\n"
        "The invite code comes from the person who runs the server.",
        justify="left",
    ).grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, 12))
    fields = {
        name: tk.StringVar() for name in ("username", "password", "repeat", "code")
    }
    rows = [
        ("Username", "username", ""),
        ("Password", "password", "•"),
        ("Repeat password", "repeat", "•"),
        ("Invite code", "code", ""),
    ]
    entries = []
    for i, (label, key, show) in enumerate(rows, start=1):
        ttk.Label(frame, text=label).grid(row=i, column=0, sticky="w")
        entry = ttk.Entry(frame, textvariable=fields[key], show=show, width=28)
        entry.grid(row=i, column=1, pady=2)
        entries.append(entry)
    ttk.Label(
        frame,
        text="Username: letters, digits, _ . @ + - (an email works).",
        foreground="#555",
    ).grid(row=5, column=0, columnspan=2, sticky="w", pady=(6, 0))
    error = ttk.Label(frame, text="", foreground="#b3261e", wraplength=340)
    error.grid(row=6, column=0, columnspan=2, sticky="w", pady=(8, 0))

    def submit(_event: object = None) -> None:
        error.configure(text="Creating your account…")
        win.update_idletasks()
        message = try_register(
            fields["username"].get().strip(),
            fields["password"].get(),
            fields["repeat"].get(),
            fields["code"].get().strip(),
        )
        if message is None:
            done["ok"] = True
            win.destroy()
        else:
            error.configure(text=message)

    buttons = ttk.Frame(frame, padding=(0, 12, 0, 0))
    buttons.grid(row=7, column=0, columnspan=2, sticky="e")
    ttk.Button(buttons, text="Back", command=win.destroy).pack(side="right")
    ttk.Button(buttons, text="Create account", command=submit).pack(
        side="right", padx=8
    )
    win.bind("<Return>", submit)
    win.protocol("WM_DELETE_WINDOW", win.destroy)
    win.update_idletasks()
    x = parent.winfo_rootx() + 20
    y = parent.winfo_rooty() + 20
    win.geometry(f"+{max(x, 0)}+{max(y, 0)}")
    entries[0].focus_set()
    win.grab_set()
    parent.wait_window(win)
    return done["ok"]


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
