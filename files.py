"""Создание файлов по просьбе: что за файл просили и как собрать Word и Excel без сторонних библиотек."""
import io
import re
import zipfile
from typing import Any, Dict, List, Optional
from xml.sax.saxutils import escape

FOLDER = "папка"
TYPES = ("docx", "xlsx", "pdf", "txt", "md", "csv", FOLDER)

_CREATE = re.compile(r"\b(?:созда(?:й|йте|ть|шь)|сдела(?:й|йте|ть|ешь)|сохрани\w*|запиши\w*|заведи)\b", re.IGNORECASE)
# Порядок важен: «текстовый документ» это txt, а просто «документ» уже Word
_KINDS = (
    (FOLDER, r"папк[уаи]\b|папочк\w+"),
    ("xlsx", r"[еэ]ксел\w*|excel|xlsx?\b"),
    ("csv", r"csv\b"),
    ("md", r"markdown|маркдаун|md\b"),
    ("txt", r"txt\b|тхт\b|текстов\w+"),
    ("pdf", r"pdf\b|пдф\b"),
    ("docx", r"ворд\w*|word\w*|docx?\b|документ\b|докс?\b"),
    ("pptx", r"презентаци\w+|powerpoint|пауэрпоинт|pptx?\b"),
)
_PLACES = (
    ("desktop", r"(?:на\s+)?(?:мо[йеё]м?\s+)?рабоч\w+\s+стол\w*|(?:на\s+)?(?:desktop|десктоп\w*)"),
    ("documents", r"в\s+(?:папк[уе]\s+)?[«\"]?документ(?:ах|ы)[»\"]?"),
    ("downloads", r"в\s+(?:папк[уе]\s+)?[«\"]?загрузк(?:ах|и)[»\"]?"),
)
_QUOTED = r"[«\"“„']([^«»\"“”„']+)[»\"”“']"
_NAMING = r"(?:(?:под|с)\s+(?:названием|именем)|по\s+имени|назови(?:\s+(?:его|е[её]))?|назвав|названи[ея]|имя)\s*:?\s*"
_SMALL_WORDS = re.compile(
    r"\b(?:nova|нова|пожалуйста|плиз|мне|можешь|файл\w*|пуст\w+|нов\w+|формат\w*|расширени\w+|тип\w*|его|е[её]|там|в|на|с|и|для)\b",
    re.IGNORECASE)


def parse_request(text: str) -> Optional[Dict[str, Any]]:
    """Разбирает «создай ворд файл на рабочем столе под названием "дз"». None, если файл создавать не просят.

    simple=True: сказано всё нужное и ничего сверх того, модель не требуется."""
    if not _CREATE.search(text) or re.search(r"заметк|stl\b|3d|3д|модел\w+", text, re.IGNORECASE):
        return None
    rest, name, place, kind = text, "", "", ""

    def take(pattern: str) -> Optional["re.Match[str]"]:
        nonlocal rest
        found = re.search(pattern, rest, re.IGNORECASE)
        if found:
            rest = f"{rest[:found.start()]} {rest[found.end():]}"
        return found

    # Имя вынимаем первым: внутри него могут быть слова «ворд» или «на рабочем столе»
    named = take(_NAMING + _QUOTED)
    if not named:
        quote = re.search(_QUOTED, rest)
        writing = re.search(r"напиш|запиш|текст", rest, re.IGNORECASE)
        if quote and not (writing and writing.start() < quote.start()):
            named = take(_QUOTED)
    if named:
        name = named[1].strip()
    for key, words in _PLACES:
        if take(words):
            place = key
            break
    if not name:
        named = take(_NAMING + r"([\w.-]+(?:\s+(?!(?:на|в|и|с|со|где|чтобы)\b)[\w.-]+)*)")
        name = named[1].strip(" .") if named else ""
    ending = re.search(r"\.(docx?|xlsx?|txt|md|csv|pptx?|pdf)$", name, re.IGNORECASE)
    if ending:
        kind = {"doc": "docx", "xls": "xlsx", "ppt": "pptx"}.get(ending[1].lower(), ending[1].lower())
        name = name[:ending.start()]
    for key, words in _KINDS:
        if take(rf"(?:\.|\b)(?:{words})"):
            kind = kind or key
            if key == "txt":
                take(r"\bдокумент\b")
            break
    if not kind and not re.search(r"\bфайл\w*", text, re.IGNORECASE):
        return None
    left = _SMALL_WORDS.sub(" ", _CREATE.sub(" ", rest))
    return {"name": name, "file_type": kind, "folder": place, "simple": not re.search(r"\w", left)}


def guess_name(text: str) -> str:
    """Имя без кавычек и слова «название»: «создай ворд файл сочинение и напиши…»."""
    found = re.search(r"\b(?:файл|документ|таблиц[уа]|папк[уа])\s+(?!(?:на|в|и|с|со|где|для|про|под|о|об|excel|word)\b)([^\W\d_][\w-]*)", text, re.IGNORECASE)
    return found[1] if found else ""


def build(file_type: str, content: str) -> bytes:
    if file_type == "docx":
        return _docx(content)
    if file_type == "xlsx":
        return _xlsx(content)
    if file_type == "pdf":
        return _pdf(content)
    # С этой меткой Excel открывает русский csv без кракозябр
    return content.encode("utf-8-sig" if file_type == "csv" else "utf-8")


def _load_pdf_font(size: int, bold: bool = False) -> Any:
    from pathlib import Path
    from PIL import ImageFont

    windir = Path("C:/Windows/Fonts")
    candidates = ("segoeuib.ttf", "arialbd.ttf") if bold else ("segoeui.ttf", "arial.ttf")
    for name in candidates:
        fp = windir / name
        if fp.exists():
            try:
                return ImageFont.truetype(str(fp), size=size)
            except Exception:
                continue
    return ImageFont.load_default()


def _wrap_pdf_line(draw: Any, text: str, font: Any, max_width: int) -> List[str]:
    if not text:
        return [""]
    words = text.split(" ")
    lines: List[str] = []
    current = ""
    for word in words:
        candidate = word if not current else f"{current} {word}"
        if draw.textlength(candidate, font=font) <= max_width:
            current = candidate
            continue
        if current:
            lines.append(current)
            current = ""
        # Длинное слово без пробелов режем посимвольно
        if draw.textlength(word, font=font) <= max_width:
            current = word
        else:
            chunk = ""
            for ch in word:
                if draw.textlength(chunk + ch, font=font) <= max_width:
                    chunk += ch
                else:
                    if chunk:
                        lines.append(chunk)
                    chunk = ch
            current = chunk
    if current:
        lines.append(current)
    return lines or [""]


def _pdf(content: str) -> bytes:
    """Рендерит русский текст в многостраничный PDF (A4, 150 DPI) через Pillow."""
    from PIL import Image, ImageDraw

    width, height, margin = 1240, 1754, 100
    max_w = width - 2 * margin
    body_font = _load_pdf_font(26, bold=False)
    h1_font = _load_pdf_font(40, bold=True)
    h2_font = _load_pdf_font(32, bold=True)
    pages: List[Any] = []

    def new_page() -> tuple[Any, Any, int]:
        img = Image.new("RGB", (width, height), "white")
        return img, ImageDraw.Draw(img), margin

    page, draw, y = new_page()
    for raw_line in (content.splitlines() or [""]):
        heading = re.match(r"^\s*(#{1,6})\s+(.*)", raw_line)
        if heading:
            level = len(heading[1])
            font = h1_font if level == 1 else h2_font
            line_h = 54 if level == 1 else 44
            text = heading[2].replace("**", "").strip()
            if y > margin:
                y += 12
        else:
            font = body_font
            line_h = 38
            text = re.sub(r"^(\s*)[-*•]\s+", r"\1• ", raw_line).replace("**", "")

        for wrapped in _wrap_pdf_line(draw, text, font, max_w):
            if y + line_h > height - margin:
                pages.append(page)
                page, draw, y = new_page()
            if wrapped:
                draw.text((margin, y), wrapped, fill="#1a1a1a", font=font)
            y += line_h if wrapped else line_h // 2

    pages.append(page)
    out = io.BytesIO()
    pages[0].save(out, format="PDF", save_all=True, append_images=pages[1:], resolution=150.0)
    return out.getvalue()


_HEAD = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
_PACKAGE = "http://schemas.openxmlformats.org/package/2006"
_OFFICE = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"


def _pack(main: str, main_type: str, parts: Dict[str, str], types: Dict[str, str]) -> bytes:
    overrides = "".join(f'<Override PartName="/{p}" ContentType="{t}"/>' for p, t in {main: main_type, **types}.items())
    files = {
        "[Content_Types].xml": f'<Types xmlns="{_PACKAGE}/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                               f'<Default Extension="xml" ContentType="application/xml"/>{overrides}</Types>',
        "_rels/.rels": f'<Relationships xmlns="{_PACKAGE}/relationships"><Relationship Id="rId1" Type="{_OFFICE}/officeDocument" Target="{main}"/></Relationships>',
        **parts,
    }
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for path, xml in files.items():
            z.writestr(path, _HEAD + xml)
    return out.getvalue()


def _clean(text: str) -> str:
    """Управляющие символы в XML запрещены: с ними Word не откроет файл."""
    return escape(re.sub(r"[\x00-\x08\x0b-\x1f\ufffe\uffff]", "", text))


def _docx(content: str) -> bytes:
    body: List[str] = []
    for line in content.splitlines():
        heading = re.match(r"\s*(#{1,6})\s+(.*)", line)
        if heading:
            line = heading[2].replace("**", "")
        line = re.sub(r"^(\s*)[-*•]\s+", r"\1• ", line)
        size = f'<w:sz w:val="{max(24, 36 - 4 * len(heading[1]))}"/>' if heading else ""
        runs = ""
        for i, piece in enumerate(re.split(r"\*\*(.+?)\*\*", line)):
            if piece:
                look = ("<w:b/>" if heading or i % 2 else "") + size
                runs += f'<w:r>{f"<w:rPr>{look}</w:rPr>" if look else ""}<w:t xml:space="preserve">{_clean(piece)}</w:t></w:r>'
        body.append(f"<w:p>{runs}</w:p>")
    document = (
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>'
        + ("".join(body) or "<w:p/>")
        + '<w:sectPr><w:pgSz w:w="11906" w:h="16838"/><w:pgMar w:top="1134" w:right="850" w:bottom="1134" w:left="1701" w:header="708" w:footer="708" w:gutter="0"/></w:sectPr>'
        "</w:body></w:document>"
    )
    kind = "application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"
    return _pack("word/document.xml", kind, {"word/document.xml": document}, {})


def _xlsx(content: str) -> bytes:
    rows = []
    for line in content.splitlines():
        line = line.strip()
        if not line or re.fullmatch(r"[|\s:-]+", line):  # строка «|---|---|» под шапкой таблицы
            continue
        cells = line.strip("|").split("|") if "|" in line else re.split(r"[;\t]", line)
        row = ""
        for cell in (c.strip().replace("**", "") for c in cells):
            if re.fullmatch(r"-?(?:0|[1-9]\d{0,14})(?:[.,]\d+)?", cell):
                row += f"<c><v>{cell.replace(',', '.')}</v></c>"
            else:
                row += f'<c t="inlineStr"><is><t xml:space="preserve">{_clean(cell)}</t></is></c>'
        rows.append(f"<row>{row}</row>")
    ns = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    main = "application/vnd.openxmlformats-officedocument.spreadsheetml"
    return _pack("xl/workbook.xml", f"{main}.sheet.main+xml", {
        "xl/workbook.xml": f'<workbook xmlns="{ns}" xmlns:r="{_OFFICE}"><sheets><sheet name="Лист1" sheetId="1" r:id="rId1"/></sheets></workbook>',
        "xl/_rels/workbook.xml.rels": f'<Relationships xmlns="{_PACKAGE}/relationships"><Relationship Id="rId1" Type="{_OFFICE}/worksheet" Target="worksheets/sheet1.xml"/></Relationships>',
        "xl/worksheets/sheet1.xml": f'<worksheet xmlns="{ns}"><sheetData>{"".join(rows)}</sheetData></worksheet>',
    }, {"xl/worksheets/sheet1.xml": f"{main}.worksheet+xml"})
