import queue
import threading

import customtkinter as ctk
from tkinter import filedialog

from engine import get_default_engine
from file_ops import process_file, process_folder

POLL_MS = 100


# -----------------------------
# UI CONFIG
# -----------------------------
ctk.set_appearance_mode("dark")
ctk.set_default_color_theme("dark-blue")


class App(ctk.CTk):

    def __init__(self):
        super().__init__()

        self.title("Privacy Shield Pro")
        self.geometry("1200x700")

        # layout
        self.grid_columnconfigure(1, weight=1)
        self.grid_rowconfigure(0, weight=1)

        # -----------------------------
        # SIDEBAR
        # -----------------------------
        self.sidebar = ctk.CTkFrame(self, width=220)
        self.sidebar.grid(row=0, column=0, sticky="ns")

        self.title_label = ctk.CTkLabel(
            self.sidebar,
            text="Privacy Shield",
            font=("Arial", 18, "bold")
        )
        self.title_label.pack(pady=15)

        self.status = ctk.CTkLabel(self.sidebar, text="Ready")
        self.status.pack(pady=10)

        self.btn_file = ctk.CTkButton(
            self.sidebar,
            text="Open File",
            command=self.open_file
        )
        self.btn_file.pack(pady=8)

        self.btn_folder = ctk.CTkButton(
            self.sidebar,
            text="Open Folder",
            command=self.open_folder
        )
        self.btn_folder.pack(pady=8)

        self.btn_cancel = ctk.CTkButton(
            self.sidebar,
            text="Cancel",
            command=self.cancel_job,
            state="disabled"
        )
        self.btn_cancel.pack(pady=8)

        # progress bar
        self.progress = ctk.CTkProgressBar(self.sidebar)
        self.progress.set(0)
        self.progress.pack(pady=15)

        # -----------------------------
        # MAIN TEXT AREA
        # -----------------------------
        self.textbox = ctk.CTkTextbox(self)
        self.textbox.grid(row=0, column=1, sticky="nsew", padx=10, pady=10)

        # -----------------------------
        # ENTITY PANEL
        # -----------------------------
        self.entity_panel = ctk.CTkTextbox(self, width=300)
        self.entity_panel.grid(row=0, column=2, sticky="ns", padx=10, pady=10)

        self.entity_panel.insert("end", "Detected Entities\n-----------------\n\n")

        # -----------------------------
        # WORKER STATE
        # -----------------------------
        self.engine = get_default_engine()
        self.events = queue.Queue()
        self.worker = None
        self.cancel_requested = threading.Event()

    # -----------------------------
    # BACKGROUND WORK
    # -----------------------------
    # Redaction runs on a worker thread. The worker never touches widgets: it
    # puts messages on self.events, and poll_events() applies them on the UI
    # thread. This keeps the window responsive on large folders.
    def start_job(self, target, *args):
        if self.worker and self.worker.is_alive():
            return
        self.cancel_requested.clear()
        self.btn_file.configure(state="disabled")
        self.btn_folder.configure(state="disabled")
        self.btn_cancel.configure(state="normal")
        self.progress.set(0)
        self.worker = threading.Thread(target=target, args=args, daemon=True)
        self.worker.start()
        self.after(POLL_MS, self.poll_events)

    def poll_events(self):
        try:
            while True:
                kind, payload = self.events.get_nowait()
                if kind == "status":
                    self.status.configure(text=payload)
                elif kind == "progress":
                    done, total = payload
                    self.progress.set(done / total if total else 1)
                    self.status.configure(text=f"Processing {done}/{total}...")
                elif kind == "result":
                    self.render_result(payload)
                elif kind == "summary":
                    self.textbox.insert("end", payload)
                elif kind == "done":
                    self.finish_job(payload)
                    return
        except queue.Empty:
            pass
        self.after(POLL_MS, self.poll_events)

    def finish_job(self, status_text):
        self.btn_file.configure(state="normal")
        self.btn_folder.configure(state="normal")
        self.btn_cancel.configure(state="disabled")
        self.status.configure(text=status_text)

    def cancel_job(self):
        self.cancel_requested.set()
        self.status.configure(text="Cancelling...")

    def _loading_status(self):
        if not self.engine.loaded:
            self.events.put(("status", "Loading model..."))

    # -----------------------------
    # FILE HANDLER
    # -----------------------------
    def open_file(self):

        path = filedialog.askopenfilename(
            filetypes=[("Supported files", "*.txt *.docx"), ("All files", "*.*")]
        )
        if not path:
            return

        self.status.configure(text="Processing file...")
        self.start_job(self._file_worker, path)

    def _file_worker(self, path):
        try:
            self._loading_status()
            self.events.put(("status", "Processing file..."))
            result = process_file(path, self.engine)
            self.events.put(("result", result))
            self.events.put(("progress", (1, 1)))
            self.events.put(("done", "Done ✓"))
        except Exception as exc:
            self.events.put(("result", {"text": f"Error: {exc}", "entities": []}))
            self.events.put(("done", "Failed ✗"))

    # -----------------------------
    # FOLDER HANDLER
    # -----------------------------
    def open_folder(self):

        folder = filedialog.askdirectory()
        if not folder:
            return

        self.status.configure(text="Processing folder...")
        self.start_job(self._folder_worker, folder)

    def _folder_worker(self, folder):
        try:
            self._loading_status()
            self.events.put(("status", "Processing folder..."))

            def on_progress(done, total, result):
                self.events.put(("progress", (done, total)))

            results = process_folder(
                folder, self.engine,
                on_progress=on_progress,
                should_stop=self.cancel_requested.is_set,
            )
        except Exception as exc:
            self.events.put(("result", {"text": f"Error: {exc}", "entities": []}))
            self.events.put(("done", "Failed ✗"))
            return

        ok = [r for r in results if "error" not in r]
        failed = [r for r in results if "error" in r]

        # show last file result + summary
        if ok:
            self.events.put(("result", ok[-1]))
        else:
            self.events.put(("result", {"text": "", "entities": []}))

        lines = [f"\n\nProcessed {len(results)} files total"]
        if failed:
            lines.append(f", {len(failed)} failed:")
            lines += [f"\n  {r['path']}: {r['error']}" for r in failed]
        self.events.put(("summary", "".join(lines)))

        cancelled = self.cancel_requested.is_set()
        self.events.put(("progress", (1, 1)) if not cancelled else ("status", ""))
        self.events.put(("done", "Cancelled" if cancelled else "Done ✓"))

    # -----------------------------
    # SAFE RENDER (FIXED CRASHES)
    # -----------------------------
    def render_result(self, result):

        # -----------------------------
        # SAFETY: handle string fallback
        # -----------------------------
        if isinstance(result, str):
            result = {
                "text": result,
                "entities": []
            }

        # -----------------------------
        # MAIN TEXT
        # -----------------------------
        self.textbox.delete("1.0", "end")
        self.textbox.insert("end", result.get("text", ""))

        # -----------------------------
        # ENTITY PANEL
        # -----------------------------
        self.entity_panel.delete("1.0", "end")
        self.entity_panel.insert("end", "Detected Entities\n-----------------\n\n")

        entities = result.get("entities", [])

        if not entities:
            self.entity_panel.insert("end", "No entities detected\n")
            return

        for e in entities:

            self.entity_panel.insert(
                "end",
                f"{e.get('type','?')} → {e.get('value','?')} ({e.get('confidence',0)})\n"
            )


# -----------------------------
# RUN APP
# -----------------------------
if __name__ == "__main__":
    app = App()
    app.mainloop()