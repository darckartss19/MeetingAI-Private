import io
import os
import tempfile
from pathlib import Path
from xml.sax.saxutils import escape


SECTIONS = {
    "temas": "Temas",
    "acuerdos": "Acuerdos confirmados",
    "propuestas": "Propuestas",
    "tareas": "Tareas confirmadas",
    "seguimientos": "Seguimiento",
}


def paragraphs(title: str, minute: dict):
    yield "title", title
    yield "meta", f"Minuta {minute['id']} · Transcripción {minute['transcript_id']}"
    yield "heading", "Resumen"
    yield "text", minute["content"]["resumen"]
    for key, heading in SECTIONS.items():
        yield "heading", heading
        entries = minute["content"][key]
        if not entries:
            yield "text", "Sin elementos registrados."
        for entry in entries:
            detail = " · ".join(value for value in (entry["responsable"], entry["fecha"]) if value)
            yield "text", entry["texto"] + (f" ({detail})" if detail else "")
            for reference in entry["evidencia"]:
                yield "meta", f"Segmento {reference['segmento']} — {reference['cita']}"


def render(title: str, minute: dict, extension: str) -> bytes:
    content = list(paragraphs(title, minute))
    output = io.BytesIO()
    if extension == "txt":
        return ("\n".join(text for _, text in content) + "\n").encode("utf-8")
    if extension == "docx":
        from docx import Document

        document = Document()
        for kind, text in content:
            if kind in ("title", "heading"):
                document.add_heading(text, level=0 if kind == "title" else 1)
            else:
                document.add_paragraph(text)
        document.save(output)
        return output.getvalue()
    if extension == "pdf":
        from reportlab.lib.styles import getSampleStyleSheet
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.ttfonts import TTFont
        from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer

        font = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts" / "arial.ttf"
        pdfmetrics.registerFont(TTFont("MeetingAIBody", str(font)))
        styles = getSampleStyleSheet()
        names = {"title": "Title", "heading": "Heading2", "meta": "Italic", "text": "BodyText"}
        for style in names.values():
            styles[style].fontName = "MeetingAIBody"
        document = SimpleDocTemplate(output, title=title, author="MeetingAI Private")
        flow = []
        for kind, text in content:
            flow.extend((Paragraph(escape(text).replace("\n", "<br/>"), styles[names[kind]]), Spacer(1, 6)))
        document.build(flow)
        return output.getvalue()
    raise ValueError("Selecciona un formato TXT, DOCX o PDF.")


def save_new(path: Path, data: bytes) -> None:
    staged = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb", dir=path.parent, prefix=".export-", suffix=".tmp", delete=False,
        ) as output:
            staged = Path(output.name)
            output.write(data)
            output.flush()
            os.fsync(output.fileno())
        os.rename(staged, path)
    finally:
        if staged is not None:
            staged.unlink(missing_ok=True)
