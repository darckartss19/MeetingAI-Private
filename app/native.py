"""Native Windows interface for the local MeetingAI backend."""
import os
import tkinter as tk
import winsound
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import datetime
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog, ttk

from .backend.__main__ import DEFAULT_ROOT, find_ffmpeg
from .backend.backup import BackupError
from .backend.exports import SECTIONS
from .backend.health import system_status
from .backend.meetings import MeetingError, Meetings
from .backend.minutes import MinuteError
from .backend.transcription import MediaError, validate_media
from .backend.recording import microphones
from .backend.windows_audio import devices as windows_audio_devices
from .backend.privacy import ensure_local_path
from .capture import open_capture


EXPECTED_ERRORS = (BackupError, MeetingError, MinuteError, MediaError, OSError)
STATUSES = {
    "imported": "Importada", "running": "En proceso", "completed": "Transcrita",
    "failed": "Error", "cancelled": "Cancelada", "interrupted": "Interrumpida",
}


def stamp(milliseconds):
    seconds = milliseconds // 1000
    return f"{seconds // 60}:{seconds % 60:02}"


def text_in(widget, value, editable=True):
    widget.configure(state="normal")
    widget.delete("1.0", "end")
    widget.insert("1.0", value)
    widget.configure(state="normal" if editable else "disabled")
    widget.edit_modified(False)


def toolbar(parent, *actions):
    row = ttk.Frame(parent)
    row.pack(fill="x", pady=(6, 0))
    for label, action in actions:
        ttk.Button(row, text=label, command=action).pack(side="left", padx=(0, 8))
    return row


class MeetingWindow:
    def __init__(self, root, store):
        self.root = root
        self.store = store
        self.pool = ThreadPoolExecutor(max_workers=1)
        self.job = None
        self.capture_dialog = None
        self.current = None
        self.transcript = None
        self.minute = None
        self.selected_segment = None
        self.edits = {}
        self.minute_dirty = False
        self.status = tk.StringVar()
        root.title("MeetingAI Private")
        root.geometry("1110x760")
        root.minsize(850, 620)
        root.configure(background="#edf4f2")
        root.protocol("WM_DELETE_WINDOW", self.close)
        style = ttk.Style(root)
        style.theme_use("clam")
        style.configure(".", font=("Segoe UI", 10))
        style.configure("TFrame", background="#edf4f2")
        style.configure("TLabel", background="#edf4f2", foreground="#153533")
        style.configure("Title.TLabel", font=("Segoe UI Semibold", 22))
        style.configure("Treeview", rowheight=28)
        wrapper = ttk.Frame(root, padding=20)
        wrapper.pack(fill="both", expand=True)
        ttk.Label(wrapper, text="MeetingAI Private", style="Title.TLabel").pack(anchor="w")
        toolbar(wrapper, ("Importar reunión", self.import_media), ("Grabar micrófono", self.record),
                ("Grabar capacitación", lambda: self.record(system=True)),
                ("Estado local", self.health),
                ("Crear respaldo", self.backup), ("Restaurar copia", self.restore))
        self.progress = ttk.Progressbar(wrapper, mode="indeterminate")
        self.status_label = ttk.Label(wrapper, textvariable=self.status, wraplength=980)
        self.status_label.pack(fill="x", pady=(6, 8))

        panes = ttk.Panedwindow(wrapper, orient="horizontal")
        panes.pack(fill="both", expand=True)
        left = ttk.Frame(panes, padding=(0, 0, 8, 0))
        right = ttk.Frame(panes, padding=(8, 0, 0, 0))
        panes.add(left, weight=1)
        panes.add(right, weight=3)
        ttk.Label(left, text="Reuniones", font=("Segoe UI Semibold", 13)).pack(anchor="w")
        self.meetings = ttk.Treeview(left, show="tree", selectmode="browse", height=12)
        self.meetings.column("#0", width=280, minwidth=210)
        self.meetings.pack(fill="both", expand=True)
        self.meetings.bind("<<TreeviewSelect>>", self.choose_meeting)
        self.title = ttk.Label(right, text="Selecciona una reunión", font=("Segoe UI Semibold", 14))
        self.title.pack(fill="x", pady=(0, 5))
        self.details = ttk.Label(right)
        self.details.pack(fill="x")
        toolbar(right, ("Borrar reunión", self.delete), ("Borrados pendientes", self.pending_deletions))

        tabs = ttk.Notebook(right)
        tabs.pack(fill="both", expand=True, pady=(10, 0))
        text_tab = ttk.Frame(tabs, padding=10)
        tabs.add(text_tab, text="Transcripción")
        controls = toolbar(text_tab, ("Transcribir", self.transcribe), ("Cancelar", self.cancel),
                           ("Guardar correcciones", self.save_transcript), ("Escuchar segmento", self.play))
        toolbar(text_tab, ("Revisiones de transcripción", self.transcript_history))
        self.language = ttk.Combobox(controls, values=("Automático", "Español", "Inglés"), width=13, state="readonly")
        self.language.current(0)
        self.language.pack(side="right")
        self.segments = ttk.Treeview(text_tab, columns=("texto",), show="tree headings", height=8, selectmode="browse")
        self.segments.heading("#0", text="Inicio")
        self.segments.column("#0", width=85, stretch=False)
        self.segments.heading("texto", text="Segmento")
        self.segments.column("texto", width=390)
        self.segments.pack(fill="both", expand=True, pady=(8, 4))
        self.segments.bind("<<TreeviewSelect>>", self.choose_segment)
        self.segment_text = tk.Text(text_tab, height=5, wrap="word", font=("Segoe UI", 11), state="disabled")
        self.segment_text.pack(fill="x")
        self.segment_text.bind("<<Modified>>", self.edit_segment)

        translation_tab = ttk.Frame(tabs, padding=10)
        tabs.add(translation_tab, text="Traducción")
        row = toolbar(translation_tab, ("Traducir", self.translate))
        self.target_language = ttk.Combobox(row, values=("Inglés", "Español"), state="readonly", width=13)
        self.target_language.current(0)
        self.target_language.pack(side="left")
        self.target_language.bind("<<ComboboxSelected>>", lambda _event: self.show_translation())
        ttk.Label(translation_tab, text="Traducción automática · comprueba el sentido antes de compartirla.").pack(anchor="w", pady=8)
        self.translated_text = tk.Text(translation_tab, wrap="word", font=("Segoe UI", 11), state="disabled")
        self.translated_text.pack(fill="both", expand=True)

        minute_tab = ttk.Frame(tabs, padding=10)
        tabs.add(minute_tab, text="Minuta")
        toolbar(minute_tab, ("Generar borrador", self.generate), ("Guardar borrador", lambda: self.save_minute(False)),
                ("Aprobar revisión", lambda: self.save_minute(True)), ("Historial", self.history))
        self.minute_label = ttk.Label(minute_tab, text="Sin minuta")
        self.minute_label.pack(anchor="w", pady=(8, 4))
        ttk.Label(minute_tab, text="Resumen").pack(anchor="w")
        self.summary = tk.Text(minute_tab, height=4, wrap="word", font=("Segoe UI", 11), state="disabled")
        self.summary.pack(fill="x")
        self.summary.bind("<<Modified>>", self.edit_summary)
        self.items = ttk.Treeview(minute_tab, columns=("texto",), show="tree headings", selectmode="browse", height=6)
        self.items.heading("#0", text="Sección")
        self.items.column("#0", width=165, stretch=False)
        self.items.heading("texto", text="Contenido")
        self.items.column("texto", width=390)
        self.items.pack(fill="both", expand=True, pady=(8, 0))
        self.items.bind("<Double-1>", lambda _event: self.edit_item())
        actions = toolbar(minute_tab, ("Añadir", lambda: self.edit_item(new=True)), ("Editar", self.edit_item),
                          ("Retirar", self.remove_item), ("Ver citas", self.show_evidence))
        exports = toolbar(minute_tab, ("Exportar TXT", lambda: self.export("txt")),
                          ("Exportar Word", lambda: self.export("docx")),
                          ("Exportar PDF", lambda: self.export("pdf")), ("Borrador de correo", self.email_draft))
        exports.pack_configure(side="bottom", before=self.items)
        actions.pack_configure(side="bottom", before=self.items)

        people_tab = ttk.Frame(tabs, padding=10)
        tabs.add(people_tab, text="Participantes")
        self.people = ttk.Treeview(people_tab, columns=("rol", "correo"), show="tree headings", selectmode="browse")
        self.people.heading("#0", text="Nombre")
        self.people.heading("rol", text="Función")
        self.people.heading("correo", text="Correo")
        self.people.column("#0", width=180)
        self.people.column("rol", width=140)
        self.people.column("correo", width=220)
        self.people.pack(fill="both", expand=True)
        toolbar(people_tab, ("Añadir participante", self.add_person), ("Retirar", self.remove_person))
        self.refresh_meetings()

    def submit(self, label, work, done=lambda _result: None):
        if self.job is not None:
            self.status.set("Hay una operación en curso.")
            return
        self.status.set(label)
        edit_states = [str(widget.cget("state")) for widget in (self.segment_text, self.summary)]
        for widget in (self.segment_text, self.summary):
            widget.configure(state="disabled")
        self.progress.pack(before=self.status_label, fill="x", pady=(10, 3))
        self.progress.start()
        self.job = self.pool.submit(work)

        def poll():
            if not self.job.done():
                self.root.after(100, poll)
                return
            finished, self.job = self.job, None
            self.progress.stop()
            self.progress.pack_forget()
            for widget, state in zip((self.segment_text, self.summary), edit_states, strict=True):
                widget.configure(state=state)
            try:
                answer = finished.result()
                self.status.set("")
                done(answer)
            except EXPECTED_ERRORS as error:
                self.status.set(str(error) if not isinstance(error, OSError) else "Windows no pudo completar la operación local.")
            except Exception as error:
                self.status.set(f"Error local ({type(error).__name__}).")
            self.refresh_meetings()

        self.root.after(100, poll)

    def close(self):
        if self.capture_dialog is not None:
            self.capture_dialog.lift()
            return
        if self.job is not None:
            self.status.set("Espera a que termine la operación o cancela la transcripción.")
            return
        if self.unsaved() and not messagebox.askyesno("Cambios pendientes", "¿Cerrar y descartar los cambios sin guardar?"):
            return
        self.pool.shutdown(wait=False)
        self.root.destroy()

    def refresh_meetings(self):
        records = self.store.list()
        latest = {meeting["id"] for meeting in records}
        for existing in self.meetings.get_children(""):
            if existing not in latest:
                self.meetings.delete(existing)
        for position, meeting in enumerate(records):
            identifier = meeting["id"]
            summary = f"{meeting['title']} · {STATUSES.get(meeting['status'], meeting['status'])}"
            if self.meetings.exists(identifier):
                self.meetings.item(identifier, text=summary)
                self.meetings.move(identifier, "", position)
            else:
                self.meetings.insert("", position, iid=identifier, text=summary)

    def unsaved(self):
        return bool(self.edits or self.minute_dirty)

    def choose_meeting(self, _event=None):
        selected = self.meetings.selection()
        if not selected or selected[0] == self.current:
            return
        if self.job is not None or (self.unsaved() and not messagebox.askyesno(
            "Cambios pendientes", "¿Descartar los cambios sin guardar de la reunión anterior?",
        )):
            if self.current and self.meetings.exists(self.current):
                self.meetings.selection_set(self.current)
            return
        self.open_meeting(selected[0])

    def open_meeting(self, identifier):
        self.current = identifier
        self.edits = {}
        self.minute_dirty = False
        self.selected_segment = None
        meeting = self.store.get(identifier)
        self.title.configure(text=meeting["title"])
        date = datetime.fromisoformat(meeting["created_at"]).astimezone().strftime("%d/%m/%Y %H:%M")
        try:
            self.transcript = self.store.transcript(identifier)
        except MeetingError:
            self.transcript = None
        self.details.configure(text=date + (f" · Idioma {self.transcript['language']}" if self.transcript else ""))
        self.segments.delete(*self.segments.get_children(""))
        text_in(self.segment_text, "", False)
        if self.transcript:
            for segment in self.transcript["segments"]:
                self.segments.insert("", "end", iid=str(segment["id"]), text=stamp(segment["start_ms"]),
                                     values=(segment["text"],))
        self.target_language.current(1 if self.transcript and self.transcript["language"] == "en" else 0)
        self.show_translation()
        self.minute = self.store.minute(identifier)
        self.show_minute()
        self.refresh_people()

    def import_media(self):
        if self.job is not None:
            return
        if self.unsaved() and not messagebox.askyesno("Cambios pendientes", "¿Descartar los cambios antes de importar?"):
            return
        choice = filedialog.askopenfilename(title="Selecciona una grabación",
                                           initialdir=str(DEFAULT_ROOT / "recordings"),
                                           filetypes=[("Audio y vídeo", "*.wav *.mp3 *.mp4")])
        if not choice:
            return
        name = simpledialog.askstring("Nueva reunión", "Título", initialvalue=Path(choice).stem)
        if not name:
            return

        def imported(identifier):
            self.refresh_meetings()
            self.meetings.selection_set(identifier)
            self.open_meeting(identifier)
            self.status.set("Grabación importada.")
        def import_checked():
            path = Path(choice)
            path = ensure_local_path(path)
            validate_media(find_ffmpeg(DEFAULT_ROOT), path)
            return self.store.import_media(path, name)
        self.submit("Importando en el almacén privado…", import_checked, imported)

    def record(self, system=False):
        if self.unsaved():
            self.status.set("Guarda los cambios antes de iniciar otra reunión.")
            return
        try:
            ffmpeg = find_ffmpeg(DEFAULT_ROOT)
        except MeetingError as error:
            self.status.set(str(error))
            return
        if system:
            def choose(result):
                outputs, devices = result
                if outputs:
                    open_capture(self, ffmpeg, devices, outputs)
                else:
                    self.status.set("Windows no encontró una salida de audio. Conecta el dispositivo y vuelve a intentar.")
            self.submit("Consultando audio de Windows…", windows_audio_devices, choose)
        else:
            self.submit("Consultando micrófonos de Windows…", lambda: microphones(ffmpeg),
                        lambda devices: open_capture(self, ffmpeg, devices))

    def transcribe(self):
        if not self.current:
            self.status.set("Selecciona una reunión.")
            return
        if self.unsaved():
            self.status.set("Guarda los cambios antes de volver a transcribir.")
            return
        meeting = self.current
        language = {"Español": "es", "Inglés": "en"}.get(self.language.get())
        self.submit("Transcribiendo con Whisper en este equipo…",
                    lambda: self.store.transcribe(meeting, find_ffmpeg(DEFAULT_ROOT),
                                                  DEFAULT_ROOT / "models" / "whisper", language),
                    lambda revision: (self.open_meeting(meeting), self.status.set(
                        f"Transcripción guardada · {len(revision['segments'])} segmentos.")))

    def cancel(self):
        if self.current and self.store.request_cancel(self.current):
            self.status.set("Cancelación solicitada. Esperando el final del segmento activo…")

    def choose_segment(self, _event):
        values = self.segments.selection()
        if self.job is not None or not values or not self.transcript:
            return
        self.selected_segment = values[0]
        item = next(s for s in self.transcript["segments"] if str(s["id"]) == self.selected_segment)
        text_in(self.segment_text, self.edits.get(self.selected_segment, item["text"]))

    def edit_segment(self, _event):
        if not self.segment_text.edit_modified():
            return
        self.segment_text.edit_modified(False)
        if self.selected_segment and self.transcript:
            value = self.segment_text.get("1.0", "end-1c")
            original = next(s["text"] for s in self.transcript["segments"] if str(s["id"]) == self.selected_segment)
            if value == original:
                self.edits.pop(self.selected_segment, None)
            else:
                self.edits[self.selected_segment] = value

    def save_transcript(self):
        if not self.current or not self.edits:
            return
        if self.minute_dirty:
            self.status.set("Guarda primero el borrador de minuta que estás editando.")
            return
        meeting, revision, edits = self.current, self.transcript["id"], dict(self.edits)
        self.submit("Guardando la revisión…", lambda: self.store.revise_transcript(meeting, revision, edits),
                    lambda _result: self.open_meeting(meeting))

    def play(self):
        if self.current and self.selected_segment:
            meeting, segment = self.current, int(self.selected_segment)
            self.submit("Reproduciendo el fragmento…", lambda: winsound.PlaySound(
                self.store.segment_audio(meeting, segment, find_ffmpeg(DEFAULT_ROOT)), winsound.SND_MEMORY))

    def translation_target(self):
        return "es" if self.target_language.get() == "Español" else "en"

    def show_translation(self):
        if self.job is not None:
            return
        target = self.translation_target()
        translation = self.store.translation(self.current, target) if self.current and self.transcript else None
        lines = (
            "\n\n".join(f"{stamp(item['start_ms'])}  {item['text']}" for item in translation["segments"])
            if translation else "Aún no hay traducción guardada para esta revisión y este idioma."
        )
        text_in(self.translated_text, lines, False)

    def translate(self):
        if not self.current or not self.transcript:
            self.status.set("Transcribe una reunión antes de traducir.")
            return
        if self.edits:
            self.status.set("Guarda primero las correcciones de la transcripción.")
            return
        meeting, target = self.current, self.translation_target()
        self.submit("Traduciendo con Ollama local…", lambda: self.store.translate_transcript(meeting, target),
                    lambda _result: self.show_translation())

    def show_minute(self):
        self.items.delete(*self.items.get_children(""))
        editable = bool(self.minute and self.minute["status"] == "draft")
        if not self.minute:
            text_in(self.summary, "", False)
            self.minute_label.configure(text="Sin minuta")
            return
        status = {
            "draft": "Borrador · verifica las citas antes de aprobar.",
            "approved": "Minuta aprobada.",
            "obsolete": "Revisión anterior · genera un borrador para la transcripción actual.",
        }
        self.minute_label.configure(text=status[self.minute["status"]])
        text_in(self.summary, self.minute["content"]["resumen"], editable)
        for key, title in SECTIONS.items():
            for index, item in enumerate(self.minute["content"][key]):
                caption = " · ".join(filter(None, (item["texto"], item["responsable"], item["fecha"])))
                self.items.insert("", "end", iid=f"{key}-{index}", text=title, values=(caption,))

    def edit_summary(self, _event):
        if not self.summary.edit_modified():
            return
        self.summary.edit_modified(False)
        if self.minute and self.minute["status"] == "draft":
            value = self.summary.get("1.0", "end-1c")
            if value != self.minute["content"]["resumen"]:
                self.minute_dirty = True
                self.minute["content"]["resumen"] = value

    def generate(self):
        if not self.current or not self.transcript:
            self.status.set("Transcribe una reunión antes de generar una minuta.")
            return
        if self.unsaved():
            self.status.set("Guarda los cambios antes de generar otro borrador.")
            return
        meeting = self.current

        def ready(minute):
            self.minute = minute
            self.minute_dirty = False
            self.show_minute()
            self.status.set("Borrador listo para revisar.")
        self.submit("Preparando la minuta con Ollama local…", lambda: self.store.generate_minute(meeting), ready)

    def selected_entry(self):
        selected = self.items.selection()
        if not selected or not self.minute:
            return None
        key, index = selected[0].rsplit("-", 1)
        return key, int(index)

    def edit_item(self, new=False):
        if self.job is not None or not self.minute or self.minute["status"] != "draft":
            return
        chosen = None if new else self.selected_entry()
        if not new and chosen is None:
            return
        initial_group = chosen[0] if chosen else "tareas"
        initial = self.minute["content"][initial_group][chosen[1]] if chosen else {}
        segments = {str(s["id"]): s["text"] for s in self.transcript["segments"]}
        if not segments:
            return
        evidence = initial.get("evidencia", [])
        first = evidence[0] if evidence else {"segmento": next(iter(segments)), "cita": ""}
        dialog = tk.Toplevel(self.root)
        dialog.title("Elemento de la minuta")
        dialog.transient(self.root)
        dialog.grab_set()
        panel = ttk.Frame(dialog, padding=14)
        panel.pack(fill="both", expand=True)
        labels = {name: key for key, name in SECTIONS.items()}
        group = tk.StringVar(value=SECTIONS[initial_group])
        segment = tk.StringVar(value=str(first["segmento"]))
        values = {key: tk.StringVar(value=initial.get(key) or "") for key in ("texto", "responsable", "fecha")}
        for key, label in (("texto", "Descripción"), ("responsable", "Responsable"), ("fecha", "Fecha")):
            ttk.Label(panel, text=label).pack(anchor="w")
            ttk.Entry(panel, textvariable=values[key], width=65).pack(fill="x", pady=(0, 6))
        ttk.Label(panel, text="Sección").pack(anchor="w")
        ttk.Combobox(panel, values=tuple(labels), textvariable=group, state="readonly").pack(fill="x", pady=(0, 6))
        ttk.Label(panel, text="Segmento citado").pack(anchor="w")
        pick = ttk.Combobox(panel, values=tuple(segments), textvariable=segment, state="readonly")
        pick.pack(fill="x", pady=(0, 6))
        ttk.Label(panel, text="Cita literal").pack(anchor="w")
        quote = tk.Text(panel, width=62, height=5, wrap="word")
        quote.pack(fill="both")
        text_in(quote, first["cita"] or segments[segment.get()])
        pick.bind("<<ComboboxSelected>>", lambda _event: text_in(quote, segments[segment.get()]))

        def save():
            body = {key: value.get().strip() or None for key, value in values.items()}
            citation = quote.get("1.0", "end-1c").strip()
            if not body["texto"] or not citation:
                messagebox.showerror("Elemento incompleto", "Escribe la descripción y la cita literal.", parent=dialog)
                return
            body["evidencia"] = [{"segmento": int(segment.get()), "cita": citation}, *evidence[1:]]
            if chosen:
                self.minute["content"][chosen[0]].pop(chosen[1])
            self.minute["content"][labels[group.get()]].append(body)
            self.minute_dirty = True
            self.show_minute()
            dialog.destroy()

        toolbar(panel, ("Guardar elemento", save), ("Cancelar", dialog.destroy))

    def remove_item(self):
        if self.job is not None or not self.minute or self.minute["status"] != "draft":
            return
        item = self.selected_entry()
        if item:
            self.minute["content"][item[0]].pop(item[1])
            self.minute_dirty = True
            self.show_minute()

    def show_evidence(self):
        item = self.selected_entry()
        if item:
            refs = self.minute["content"][item[0]][item[1]]["evidencia"]
            self.show_text("Evidencia de la transcripción",
                           "\n\n".join(f"Segmento {ref['segmento']}\n{ref['cita']}" for ref in refs))

    def save_minute(self, approve):
        if not self.minute or self.minute["status"] != "draft":
            return
        if approve and self.edits:
            self.status.set("Guarda las correcciones de la transcripción antes de aprobar.")
            return
        if approve and not messagebox.askyesno("Aprobar minuta", "¿Verificaste los acuerdos, responsables y fechas con sus citas?"):
            return
        meeting, identifier = self.current, self.minute["id"]
        content = deepcopy(self.minute["content"])
        status = "approved" if approve else "draft"

        def saved(result):
            self.minute = result
            self.minute_dirty = False
            self.show_minute()
            self.status.set("Minuta aprobada." if approve else "Borrador guardado.")
        self.submit("Validando la revisión…", lambda: self.store.review_minute(meeting, identifier, content, status), saved)

    def transcript_history(self):
        if not self.current:
            return
        meeting = self.current

        def describe(revision_id):
            transcript = self.store.transcript_revision(meeting, revision_id)
            return "\n\n".join(f"{stamp(part['start_ms'])}  {part['text']}" for part in transcript["segments"])

        self.open_history("Revisiones de transcripción", self.store.transcript_history(meeting), describe)

    def history(self):
        if not self.current:
            return
        meeting = self.current

        def describe(revision_id):
            revision = self.store.minute_revision(meeting, revision_id)
            lines = ["Resumen", revision["content"]["resumen"]]
            for key, section in SECTIONS.items():
                lines.extend(("", section))
                for item in revision["content"][key]:
                    detail = " · ".join(filter(None, (item["texto"], item["responsable"], item["fecha"])))
                    lines.append(detail)
                    lines.extend(f"  Segmento {ref['segmento']} · {ref['cita']}" for ref in item["evidencia"])
            return "\n".join(lines)

        self.open_history("Revisiones de minuta", self.store.minute_history_index(meeting), describe)

    def open_history(self, title, rows, describe):
        dialog = tk.Toplevel(self.root)
        dialog.title(title)
        dialog.geometry("720x450")
        def label(row):
            date = datetime.fromisoformat(row["created_at"]).astimezone().strftime("%d/%m/%Y %H:%M:%S")
            status = {"approved": "Aprobada", "draft": "Borrador"}.get(row.get("status"))
            return f"{date} · {row['id'][:8]}" + (f" · {status}" if status else "")

        choices = ttk.Combobox(dialog, state="readonly", values=[label(row) for row in rows])
        choices.pack(fill="x", padx=12, pady=8)
        body = tk.Text(dialog, wrap="word", padx=12, pady=12)
        body.pack(fill="both", expand=True)

        def show(_event=None):
            selected = choices.current()
            try:
                value = describe(rows[selected]["id"]) if selected >= 0 else "Aún no hay revisiones."
            except MeetingError as error:
                value = str(error)
            text_in(body, value, False)

        choices.bind("<<ComboboxSelected>>", show)
        if rows:
            choices.current(0)
        show()


    def show_text(self, title, content):
        dialog = tk.Toplevel(self.root)
        dialog.title(title)
        dialog.geometry("680x500")
        text = tk.Text(dialog, wrap="word", font=("Segoe UI", 11), padx=12, pady=12)
        text.pack(fill="both", expand=True)
        text_in(text, content, False)

    def export(self, extension):
        if not self.minute or self.minute["status"] != "approved":
            self.status.set("Aprueba primero la minuta.")
            return
        meeting, identifier = self.current, self.minute["id"]
        self.submit("Exportando al almacén privado…",
                    lambda: self.store.export_minute(meeting, identifier, extension),
                    lambda path: self.status.set(f"Guardada en {path}"))

    def refresh_people(self):
        self.people.delete(*self.people.get_children(""))
        for person in self.store.participants(self.current):
            self.people.insert("", "end", iid=person["id"], text=person["name"], values=(person["role"], person["email"]))

    def add_person(self):
        if self.current and self.job is None:
            name = simpledialog.askstring("Participante", "Nombre")
            if not name:
                return
            role = simpledialog.askstring("Participante", "Función (opcional)")
            if role is None:
                return
            email = simpledialog.askstring("Participante", "Correo (opcional)")
            if email is None:
                return
            meeting = self.current
            self.submit("Guardando participante…",
                        lambda: self.store.add_participant(meeting, {"name": name, "role": role, "email": email}),
                        lambda _result: self.refresh_people())

    def remove_person(self):
        selected = self.people.selection()
        if self.current and selected and self.job is None:
            meeting = self.current
            self.submit("Retirando participante…", lambda: self.store.remove_participant(meeting, selected[0]),
                        lambda _result: self.refresh_people())

    def email_draft(self):
        if not self.current:
            return
        meeting = self.current
        self.submit("Preparando borrador local…", lambda: self.store.email_draft(meeting),
                    lambda draft: self.show_text("Borrador de correo", "\n\n".join((
                        "Para · " + ", ".join(draft["recipient_suggestions"]),
                        "Asunto · " + draft["subject"], draft["body"],
                    ))))

    def health(self):
        def ready(result):
            self.show_text("Estado del equipo", "\n".join((
                f"CPU · {result['cpu_percent']} %",
                f"RAM libre · {(result['ram_available_bytes'] or 0) / 2**30:.1f} GiB",
                f"Disco libre · {result['free_bytes'] / 2**30:.1f} GiB",
                f"Ollama {result['ollama_model']} · {'disponible' if result['ollama_ready'] else 'no disponible'}",
                "Whisper · " + ("caché detectada" if result["whisper_cache_present"] else "caché ausente"),
                f"Almacén · {result['data_root']}",
            )))
        self.submit("Consultando el equipo…", lambda: system_status(DEFAULT_ROOT, self.store.root), ready)

    def backup(self):
        self.submit("Creando copia privada…", self.store.backup,
                    lambda path: self.status.set(f"Respaldo guardado en {path}"))

    def restore(self):
        if self.job is not None:
            return
        folder = self.store.root / "backups"
        choice = filedialog.askopenfilename(
            title="Elige una copia local", initialdir=str(folder if folder.is_dir() else self.store.root),
            filetypes=[("MeetingAI ZIP", "*.zip")],
        )
        if choice:
            self.submit("Restaurando en una carpeta separada…", lambda: self.store.restore(Path(choice)),
                        lambda path: self.status.set(f"Copia recuperada en {path}"))

    def delete(self):
        if self.current and self.job is None:
            self.confirm_delete(self.current, self.title.cget("text"))

    def pending_deletions(self):
        if self.job is not None:
            return
        rows = self.store.pending_deletions()
        if rows:
            self.confirm_delete(rows[0]["id"], rows[0]["title"])
        else:
            self.status.set("Sin borrados pendientes.")

    def confirm_delete(self, identifier, title):
        confirmed = messagebox.askyesno(
            "Borrar copia local", f"¿Borrar «{title}» y sus derivados del almacén privado? "
            "El original importado y los respaldos previos conservan su propia retención.",
        )
        if not confirmed:
            return

        def finished(_result):
            if identifier == self.current:
                self.current = self.transcript = self.minute = None
                self.edits = {}
                self.minute_dirty = False
                self.selected_segment = None
                self.title.configure(text="Selecciona una reunión")
                self.details.configure(text="")
                self.segments.delete(*self.segments.get_children(""))
                text_in(self.segment_text, "", False)
                self.people.delete(*self.people.get_children(""))
                self.show_translation()
                self.show_minute()
            self.status.set("Copia local borrada.")

        self.submit("Borrando la copia local…", lambda: self.store.delete_meeting(identifier), finished)


def main():
    root = tk.Tk()
    try:
        store = Meetings(Path(os.environ.get("MEETINGAI_DATA_ROOT", DEFAULT_ROOT / "data" / "meetingai")))
        MeetingWindow(root, store)
    except EXPECTED_ERRORS as error:
        root.withdraw()
        messagebox.showerror("MeetingAI Private", str(error))
        root.destroy()
        return
    root.mainloop()


if __name__ == "__main__":
    main()
