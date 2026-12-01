import re
import tkinter as tk
from tkinter import font as tkfont, ttk

from switch_style import switch_style


TITLE = "DD 停用需要重启"
ACKNOWLEDGEMENT = "我已知悉，如果玩FPS等其他游戏之前我会自己重启电脑，以后不再提醒我"


def ask_exit_restart_reminder(parent: tk.Tk, message: str, *, accent: str, soft: str) -> bool:
    dialog = tk.Toplevel(parent)
    dialog.withdraw()
    dialog.title(TITLE)
    dialog.resizable(False, False)
    parent_visible = parent.winfo_viewable()
    if parent_visible:
        dialog.transient(parent)

    skip = tk.BooleanVar(dialog, value=False)
    acknowledged = False

    def confirm():
        nonlocal acknowledged
        acknowledged = skip.get()
        dialog.destroy()

    body_font = tkfont.Font(dialog, family="Microsoft YaHei UI", size=10)
    frame = ttk.Frame(dialog, padding=(22, 18, 22, 16))
    frame.pack(fill="both", expand=True)
    body = re.sub(r"([。；])(?=[^\n])", r"\1\n", message)
    ttk.Label(frame, text=body, font=body_font, justify="left",
              wraplength=body_font.measure(ACKNOWLEDGEMENT)).pack(anchor="w")
    background = ttk.Style(frame).lookup("TFrame", "background", default=dialog.cget("background"))
    style = switch_style(frame, accent=accent, soft=soft, background=background, font=body_font)
    ttk.Checkbutton(frame, text=ACKNOWLEDGEMENT, variable=skip, style=style).pack(anchor="w", pady=(15, 15))
    button = ttk.Button(frame, text="确定", command=confirm, default="active")
    button.pack(anchor="e")

    dialog.protocol("WM_DELETE_WINDOW", dialog.destroy)
    dialog.bind("<Escape>", lambda _event: dialog.destroy())
    dialog.bind("<Return>", lambda _event: confirm())
    dialog.update_idletasks()
    if parent_visible:
        x = parent.winfo_rootx() + (parent.winfo_width() - dialog.winfo_reqwidth()) // 2
        y = parent.winfo_rooty() + (parent.winfo_height() - dialog.winfo_reqheight()) // 2
    else:
        x = (dialog.winfo_screenwidth() - dialog.winfo_reqwidth()) // 2
        y = (dialog.winfo_screenheight() - dialog.winfo_reqheight()) // 2
    dialog.geometry(f"+{x}+{y}")
    dialog.deiconify()
    dialog.wait_visibility()
    dialog.grab_set()
    button.focus_set()
    dialog.wait_window()
    return acknowledged
