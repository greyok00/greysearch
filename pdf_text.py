"""Prints the text of the PDF on standard input. Runs as a process of its own, so that a broken file cannot stop the search."""
import subprocess
import sys

try:
    import pypdfium2
except ImportError:
    pypdfium2 = None

PAGES = 80


def main() -> None:
    if not pypdfium2:
        sys.exit(subprocess.run(["pdftotext", "-q", "-l", str(PAGES), "-", "-"], check=False).returncode)
    pdf = pypdfium2.PdfDocument(sys.stdin.buffer.read())
    for i in range(min(len(pdf), PAGES)):
        text = pdf[i].get_textpage().get_text_bounded()
        sys.stdout.buffer.write((text.replace("\r\n", "\n").replace("\ufffe\n", "").replace("\ufffe", "") + "\n\f").encode("utf-8", "replace"))


if __name__ == "__main__":
    main()
