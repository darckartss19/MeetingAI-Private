"""Recording controls. Only Start opens a microphone."""
import tkinter as tk
from tkinter import messagebox, ttk

from .backend.meetings import MeetingError
from .backend.recording import LIMIT, RATE, Recording, SystemRecording
from .backend.transcription import MediaError


def open_capture(window, ffmpeg, devices, outputs=()):
    if not devices and not outputs:
        window.status.set("Windows no encontró un micrófono DirectShow disponible.")
        return
    dialog = tk.Toplevel(window.root)
    window.capture_dialog = dialog
    dialog.title("Grabar capacitación" if outputs else "Grabar micrófono")
    dialog.transient(window.root)
    dialog.grab_set()
    frame = ttk.Frame(dialog, padding=18)
    frame.pack(fill="both", expand=True)
    ttk.Label(frame, text="Micrófono").pack(anchor="w")
    no_mic = "Solo audio de la PC"
    values = [*devices, no_mic] if outputs else devices
    device = ttk.Combobox(frame, values=values, state="readonly", width=46)
    device.current(0)
    device.pack(fill="x", pady=(0, 10))
    if outputs:
        ttk.Label(frame, text="Salida de Teams o Meet (auriculares o altavoces)").pack(anchor="w")
        output = ttk.Combobox(frame, values=outputs, state="readonly", width=46)
        output.current(0)
        output.pack(fill="x", pady=(0, 10))
        if not devices:
            ttk.Label(frame, text="Windows solo ofrece audio de salida en esta sesión.", wraplength=360).pack(anchor="w")
    ttk.Label(frame, text="Título de la reunión").pack(anchor="w")
    title = ttk.Entry(frame)
    title.pack(fill="x")
    status = tk.StringVar(value="Captura apagada.")
    ttk.Label(frame, textvariable=status, wraplength=360).pack(fill="x", pady=10)
    indicator = tk.Label(frame, text="", fg="#9a1c19", bg="#edf4f2", font=("Segoe UI Semibold", 10))
    indicator.pack(anchor="w")
    ttk.Label(frame, text="Nivel del audio" if outputs else "Nivel del micrófono").pack(anchor="w")
    level = ttk.Progressbar(frame, maximum=100)
    level.pack(fill="x")
    controls = ttk.Frame(frame)
    controls.pack(fill="x", pady=(8, 0))
    recording = None

    def start():
        nonlocal recording
        selected = "" if device.get() == no_mic else device.get()
        if recording is None:
            if not messagebox.askyesno(
                "Consentimiento", "¿Has informado a las personas presentes y tienes su consentimiento para grabar?",
                default="no", parent=dialog,
            ):
                return
            try:
                recording = (SystemRecording(window.store.root, ffmpeg, selected, output.get()) if outputs else
                             Recording(window.store.root, ffmpeg, selected))
            except OSError:
                status.set("No se pudo crear el archivo privado de grabación.")
                return
        recording.device = selected
        if outputs:
            recording.output = output.get()
        try:
            recording.start()
        except MediaError as error:
            status.set(str(error))
            return
        device.configure(state="disabled")
        if outputs:
            output.configure(state="disabled")
        start_button.configure(state="disabled")
        pause_button.configure(state="normal")
        status.set("Grabando audio de la PC y micrófono." if outputs and selected else
                   "Grabando audio de la PC." if outputs else "Grabación iniciada.")

    def pause():
        if not recording:
            return
        try:
            recording.pause()
        except MediaError as error:
            status.set(str(error))
            return
        device.configure(state="readonly")
        if outputs:
            output.configure(state="readonly")
        status.set("Grabación en pausa. Captura apagada.")
        start_button.configure(text="Reanudar", state="normal")
        pause_button.configure(state="disabled")

    def close():
        if recording and not messagebox.askyesno(
            "Descartar grabación", "¿Cerrar y descartar el audio de esta grabación?", default="no", parent=dialog,
        ):
            return
        if recording:
            try:
                recording.discard()
            except (MediaError, OSError) as error:
                status.set(str(error))
                return
        window.capture_dialog = None
        dialog.destroy()

    def save():
        if not recording:
            return
        name = title.get().strip()
        if not name:
            status.set("Escribe un título para guardar la reunión.")
            return
        try:
            audio = recording.finish()
            start_button.configure(state="disabled")
            pause_button.configure(state="disabled")
            status.set("Guardando la copia privada…")
            dialog.update_idletasks()
            meeting = window.store.import_media(audio, name)
        except (MediaError, MeetingError) as error:
            status.set(str(error))
            return
        except OSError:
            status.set("Windows no pudo guardar la grabación. Puedes volver a intentarlo.")
            return
        try:
            recording.discard()
        except OSError:
            # The imported meeting is already committed. An OS error must not trigger a duplicate import.
            window.status.set("Grabación guardada. Quedó una copia temporal privada.")
        else:
            window.status.set("Grabación guardada.")
        window.capture_dialog = None
        dialog.destroy()
        window.refresh_meetings()
        window.meetings.selection_set(meeting)
        window.open_meeting(meeting)

    start_button = ttk.Button(controls, text="Empezar", command=start)
    start_button.pack(side="left", padx=(0, 6))
    pause_button = ttk.Button(controls, text="Pausar", command=pause, state="disabled")
    pause_button.pack(side="left", padx=(0, 6))
    save_button = ttk.Button(controls, text="Detener y guardar", command=save, state="disabled")
    save_button.pack(side="left", padx=(0, 6))
    ttk.Button(controls, text="Descartar", command=close).pack(side="left")

    def poll():
        if recording:
            level.configure(value=recording.level)
            elapsed = recording.frames // RATE
            if recording.active:
                indicator.configure(text=f"● GRABANDO  {elapsed // 60}:{elapsed % 60:02}")
            else:
                indicator.configure(text="")
                if recording.error and not recording.sealed:
                    status.set(recording.error + " Puedes reanudar o guardar lo capturado.")
                    pause_button.configure(state="disabled")
                    start_button.configure(text="Reanudar", state="normal")
                    device.configure(state="readonly")
                    if outputs:
                        output.configure(state="readonly")
                elif recording.frames * 2 >= LIMIT and not recording.sealed:
                    pause_button.configure(state="disabled")
                    status.set("Se alcanzó el límite de dos horas. Puedes guardar la grabación.")
            if recording.frames:
                save_button.configure(state="normal")
        dialog.after(200, poll)

    dialog.protocol("WM_DELETE_WINDOW", close)
    poll()
