"""Separate license generation tool for authorized administrators."""

import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from license_manager import issue_license


class LicenseGeneratorApp:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title("Folder Sync Tool - License Generator")
        self.root.geometry("760x520")
        self.root.configure(bg="#F3F7FC")

        self.customer = tk.StringVar()
        self.server_limit = tk.StringVar(value="1")
        self.expiry = tk.StringVar()
        self.secret = tk.StringVar(
            value="CHANGE_THIS_PRIVATE_SIGNING_SECRET_BEFORE_RELEASE")

        frame = ttk.Frame(root, padding=20)
        frame.pack(fill="both", expand=True)

        ttk.Label(frame, text="License Generator", font=("Segoe UI", 16, "bold")).grid(
            row=0, column=0, columnspan=2, sticky="w", pady=(0, 16))
        ttk.Label(frame, text="Customer name:").grid(
            row=1, column=0, sticky="w", pady=5)
        ttk.Entry(frame, textvariable=self.customer, width=50).grid(
            row=1, column=1, sticky="ew", pady=5)
        ttk.Label(frame, text="Server limit:").grid(
            row=2, column=0, sticky="w", pady=5)
        ttk.Entry(frame, textvariable=self.server_limit, width=50).grid(
            row=2, column=1, sticky="ew", pady=5)
        ttk.Label(frame, text="Expiry (YYYY-MM-DD):").grid(row=3,
                                                           column=0, sticky="w", pady=5)
        ttk.Entry(frame, textvariable=self.expiry, width=50).grid(
            row=3, column=1, sticky="ew", pady=5)
        ttk.Label(frame, text="Signing secret:").grid(
            row=4, column=0, sticky="w", pady=5)
        ttk.Entry(frame, textvariable=self.secret, width=50,
                  show="*").grid(row=4, column=1, sticky="ew", pady=5)

        frame.columnconfigure(1, weight=1)
        ttk.Button(frame, text="Generate License", command=self.generate).grid(
            row=5, column=0, columnspan=2, sticky="w", pady=12)

        self.license_text = tk.Text(frame, height=12, wrap="word")
        self.license_text.grid(
            row=6, column=0, columnspan=2, sticky="nsew", pady=8)
        frame.rowconfigure(6, weight=1)

        ttk.Button(frame, text="Copy to Clipboard", command=self.copy).grid(
            row=7, column=0, sticky="w", pady=8)
        ttk.Button(frame, text="Save .key File", command=self.save).grid(
            row=7, column=1, sticky="e", pady=8)

    def generate(self) -> None:
        if not self.customer.get().strip():
            messagebox.showerror("Missing customer", "Enter a customer name.")
            return
        try:
            from datetime import datetime
            datetime.strptime(self.expiry.get().strip(), "%Y-%m-%d")
        except ValueError:
            messagebox.showerror(
                "Invalid expiry", "Enter a date as YYYY-MM-DD.")
            return
        try:
            server_limit = int(self.server_limit.get())
            if server_limit < 1:
                raise ValueError
        except ValueError:
            messagebox.showerror(
                "Invalid server limit", "Enter a whole number of servers greater than zero.")
            return
        license_text = issue_license(
            self.customer.get(), server_limit,
            self.expiry.get().strip(), self.secret.get(),
        )
        self.license_text.delete("1.0", "end")
        self.license_text.insert("1.0", license_text)

    def copy(self) -> None:
        text = self.license_text.get("1.0", "end").strip()
        if text:
            self.root.clipboard_clear()
            self.root.clipboard_append(text)

    def save(self) -> None:
        text = self.license_text.get("1.0", "end").strip()
        if not text:
            return
        path = filedialog.asksaveasfilename(
            defaultextension=".key", filetypes=[("License key", "*.key")])
        if path:
            with open(path, "w", encoding="utf-8") as handle:
                handle.write(text)


if __name__ == "__main__":
    root = tk.Tk()
    LicenseGeneratorApp(root)
    root.mainloop()
