"""
actions/document_reader.py — Local PDF, Word & Document Intelligence Agent.

Reads and analyzes local files (.pdf, .docx, .txt, .md, .csv) on the user's
Desktop, Downloads, or specified directory. Generates authentic executive summaries
using Gemini LLM, with automatic visual scroll analysis fallback for scanned documents.
"""
from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

from core import gemini


def _resolve_file_path(filename_or_path: str) -> Path | None:
    """Locates the file in absolute path, Desktop, Downloads, or Documents."""
    clean = filename_or_path.strip().strip('"').strip("'")
    raw_path = Path(clean)
    if raw_path.exists() and raw_path.is_file():
        return raw_path

    # Check Desktop, Downloads, Documents
    candidates = [
        Path.home() / "Desktop" / raw_path.name,
        Path.home() / "Downloads" / raw_path.name,
        Path.home() / "Documents" / raw_path.name,
        Path.cwd() / raw_path.name,
    ]

    for c in candidates:
        if c.exists() and c.is_file():
            return c

    # Fuzzy match on Desktop / Downloads (e.g., user said partial name)
    target_lower = raw_path.name.lower()
    for search_dir in [Path.home() / "Desktop", Path.home() / "Downloads"]:
        if search_dir.exists():
            for f in search_dir.iterdir():
                if f.is_file() and target_lower in f.name.lower():
                    return f

    return None


def _extract_text(file_path: Path, max_pages: int = 30, max_chars: int = 35000) -> str:
    """Extracts raw text from PDF, Word, or plain text documents."""
    ext = file_path.suffix.lower()

    # Plain text / Markdown / Code / CSV
    if ext in (".txt", ".md", ".py", ".json", ".csv", ".log", ".html"):
        try:
            return file_path.read_text(encoding="utf-8", errors="replace")[:max_chars]
        except Exception:
            return file_path.read_text(encoding="latin-1", errors="replace")[:max_chars]

    # PDF Document
    if ext == ".pdf":
        try:
            import PyPDF2
            with open(file_path, "rb") as f:
                reader = PyPDF2.PdfReader(f)
                num_pages = len(reader.pages)
                pages_text = []
                for p in reader.pages[:max_pages]:
                    t = p.extract_text()
                    if t and t.strip():
                        pages_text.append(t.strip())
                full = "\n\n".join(pages_text)
                if full and len(full.strip()) > 30:
                    return full[:max_chars]
                return "__SCANNED_OR_EMPTY__"
        except Exception as e:
            return f"Error reading PDF: {e}"

    # Word Document (.docx)
    if ext == ".docx":
        try:
            import docx
            doc = docx.Document(file_path)
            paragraphs = [p.text for p in doc.paragraphs if p.text.strip()]
            full = "\n".join(paragraphs)
            return full[:max_chars] if full else "No extractable text found in Word document."
        except Exception as e:
            return f"Error reading DOCX: {e}"

    return f"Unsupported file type: {ext}"


def _summarize_with_llm(text: str, filename: str, user_query: str = "") -> str:
    """Generates an executive, voice-friendly summary using the Gemini ladder."""
    focus = f"Specifically answer the user's inquiry: '{user_query}'" if user_query else "Provide a structured executive briefing"
    prompt = f"""You are J.A.R.V.I.S., Tony Stark's personal AI assistant.
Analyze and summarize the following document '{filename}'.
Goal: {focus}.

Document content:
\"\"\"
{text[:25000]}
\"\"\"

Requirements:
- Speak directly to the user (e.g. 'Sir, according to {filename}...').
- Highlight the core topic, 3-4 key factual bullet points or figures/dates, and the final conclusion.
- Keep the summary engaging, concise, and clear for voice readout.
"""
    try:
        summary = gemini.text(prompt, tier=gemini.FAST, timeout_ms=15000)
        if summary and len(summary.strip()) > 20:
            return summary.strip()
    except Exception as e:
        print(f"[DocumentReader] LLM summarization error: {e}")

    # Fallback if offline
    return f"Sir, I analyzed '{filename}'. Main excerpt: {text[:400].strip()}..."


def _open_in_default_app(path: Path) -> None:
    """Open a file with whatever the OS uses for it.

    os.startfile() exists on Windows ONLY. Calling it on macOS or Linux raises
    AttributeError, which the caller's except turned into "could not scan" on
    every non-Windows machine.
    """
    if sys.platform == "win32":
        os.startfile(str(path))           # type: ignore[attr-defined]
    elif sys.platform == "darwin":
        subprocess.Popen(["open", str(path)])
    else:
        subprocess.Popen(["xdg-open", str(path)])


def _screenshot_bytes() -> tuple[bytes, str]:
    """One screen grab as (bytes, mime). Compressed by screen_processor when it
    is importable, with pyautogui as the fallback."""
    try:
        from actions.screen_processor import _capture_screen
        return _capture_screen()
    except Exception:
        pass
    import io
    import pyautogui
    buf = io.BytesIO()
    pyautogui.screenshot().save(buf, format="JPEG", quality=80)
    return buf.getvalue(), "image/jpeg"


def _visual_scroll_inspect(path: Path, log) -> str:
    """Opens document on screen, scrolls through, captures vision frames, and synthesizes."""
    log(f"Scanned document detected. Launching visual screen analysis for '{path.name}'…")
    try:
        import pyautogui
        from google.genai import types as gtypes

        _open_in_default_app(path)
        time.sleep(2.0)

        # Two frames: the first page, then one screenful further down.
        page1, mime1 = _screenshot_bytes()
        pyautogui.scroll(-700)
        time.sleep(0.8)
        page2, mime2 = _screenshot_bytes()

        prompt = (
            f"These two screenshots are consecutive views of the document "
            f"'{path.name}'. Summarize what it contains: the core topic, its key "
            f"headings, and any important figures or dates you can read. Answer "
            f"in prose suitable for reading aloud."
        )
        # The old code imported screen_process() from actions.screen_processor.
        # No such function has ever existed there, so this fallback raised
        # ImportError every time and the scan always reported failure. The
        # vision call the name implied is made directly instead.
        answer = gemini.text(
            [
                gtypes.Part.from_bytes(data=page1, mime_type=mime1),
                gtypes.Part.from_bytes(data=page2, mime_type=mime2),
                prompt,
            ],
            tier=gemini.FAST,
            timeout_ms=25_000,
        )
        if answer and len(answer.strip()) > 20:
            return answer.strip()
        return f"I opened '{path.name}' on screen but could not read enough of it to summarize."
    except Exception as e:
        return f"Could not perform visual document scan: {e}"


def read_document(
    file_path: str,
    query: str = "",
    auto_scroll: bool = False,
    player=None,
    **kwargs,
) -> str:
    """Action handler to read, inspect, and summarize local documents with LLM intelligence."""
    log = (lambda m: player.write_log(f"JARVIS: {m}")) if player else print

    if not file_path:
        return "Please specify the filename or path of the document you would like me to read."

    path = _resolve_file_path(file_path)
    if not path:
        return f"I couldn't locate '{file_path}' on your Desktop, Downloads, or specified directory."

    log(f"Inspecting document: {path.name}…")
    text = _extract_text(path)

    if text == "__SCANNED_OR_EMPTY__" or auto_scroll:
        # Scanned PDF or requested visual scroll
        return _visual_scroll_inspect(path, log)

    if not text or "Error reading" in text or "Unsupported" in text:
        return f"Could not extract content from '{path.name}': {text}"

    num_words = len(text.split())
    log(f"Synthesizing intelligence briefing for {path.name} ({num_words} words)…")

    summary = _summarize_with_llm(text, path.name, query)
    log(f"Document briefing complete: {path.name}")
    return summary


# ── Action tool declaration (auto-discovered by core/action_loader.py) ───────
TOOL = {
    "name": "read_document",
    "description": (
        "Reads, analyzes, and synthesizes structured intelligence summaries of local documents "
        "(.pdf, .docx, .txt, .md, .csv) on the user's Desktop, Downloads, or file system. "
        "Understands full multi-page PDFs and Word documents, answering specific questions or providing "
        "executive briefings. For scanned PDFs or when asked to scroll through, it inspects pages visually. "
        "Use whenever the user asks to read, summarize, or inspect a document or PDF "
        "(in English or Malayalam: 'ഈ PDF വായിക്കൂ', 'സമ്മറൈസ് ചെയ്യൂ', 'ഡെസ്ക്ടോപ്പിലെ ഫയൽ എന്താണെന്ന് പറയൂ', "
        "'summarize document')."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "file_path": {
                "type": "STRING",
                "description": "The file name or path of the document to inspect (e.g., 'contract.pdf', 'invoice.pdf', 'notes.docx').",
            },
            "query": {
                "type": "STRING",
                "description": "Optional specific question or detail to look for inside the document.",
            },
            "auto_scroll": {
                "type": "BOOLEAN",
                "description": "If true, opens the document on screen and visually scrolls through pages to inspect scanned or visual elements.",
            },
        },
        "required": ["file_path"],
    },
    "handler": read_document,
}
