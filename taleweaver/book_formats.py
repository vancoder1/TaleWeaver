import codecs
import io
import lzma
import os
import posixpath
import re
import threading
import zipfile
import zlib
from collections import Counter
from contextlib import closing
from html.parser import HTMLParser
from typing import Iterable, List, Optional, Set, Tuple
from urllib.parse import unquote
from xml.etree import ElementTree

from charset_normalizer import from_bytes
from pypdfium2 import PdfDocument, PdfiumError
from pypdfium2.raw import FPDF_ERR_PASSWORD
from striprtf.striprtf import rtf_to_text

from loguru import logger

BOOK_FILES = ['.txt', '.md', '.html', '.htm', '.epub', '.fb2', '.zip', '.docx', '.odt', '.rtf', '.pdf']
# War and Peace has 3 million
MAX_TEXT_CHARS = 8_000_000
# A small ZIP can unpack into gigabytes, and War and Peace as a DOCX takes about 30 MB
MAX_UNPACKED_BYTES = 64 * 1024 * 1024
# What a broken file can raise on the way, all of it means "can't read this"
READ_ERRORS = (ValueError, TypeError, LookupError, AttributeError, RuntimeError, EOFError, OSError, zlib.error, lzma.LZMAError,
               zipfile.BadZipFile, ElementTree.ParseError)
BLOCK_TAGS = {'p', 'div', 'section', 'article', 'blockquote', 'li', 'tr', 'td', 'th', 'dt', 'dd', 'pre', 'figcaption', 'hr', 'v', 'subtitle',
              'text-author', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6'}
HIDDEN_TAGS = {'script', 'style', 'svg'}
# The others can go without a closing tag, and then the rest of the book would be left out too
CLOSED_TAGS = {'body', 'section', 'article', 'aside', 'div', 'nav', 'ol', 'ul'}
# Notes and extras an EPUB marks as not the story
EXTRAS = {'backmatter', 'footnote', 'footnotes', 'endnote', 'endnotes', 'rearnote', 'rearnotes', 'bibliography', 'index', 'toc',
          'copyright-page', 'colophon'}
# It can sit inside the back matter
EPILOGUE = 'epilogue'
DOCX_TEXT = re.compile(r'word/document\d*\.xml')
DOCX_LETTERS = {'tab': ' ', 'br': ' ', 'cr': ' ', 'noBreakHyphen': '-'}
FB2_LINES = {'p', 'v', 'subtitle', 'text-author'}
FB2_NOTES = {'notes', 'comments', 'footnotes'}
ODT_NOTES = {'note', 'annotation', 'tracked-changes'}
# *+ never goes back over the comments, with * a few dozen of them take minutes
HTML_START = re.compile(r'\s*(<\?xml[^>]*>\s*)?(<!--.*?-->\s*)*+<(!doctype html|html|head|body)\b', re.IGNORECASE | re.DOTALL)
HTML_FILES = ('.html', '.htm', '.xhtml')
# Pictures are most of an RTF, as long rows of hex digits
RTF_PICTURE = re.compile(rb'[0-9a-fA-F\s]{200,}')
FB2_PICTURE = re.compile(rb'<binary\b[^<]*</binary>')
# What a page says about itself, the guess goes by it. UTF-8 was tried already
NAMED_ENCODING = re.compile(rb'(charset|encoding)\s*=\s*["\']?(?!utf|["\'\s])', re.IGNORECASE)
LETTER_ROW = re.compile(rb'[\x80-\xff]{4,}')
XML_ENCODING = re.compile(rb'<\?xml[^>]*encoding=["\']([\w-]+)')
# Only there for the look of a line, they'd hide words from the search
INVISIBLE = str.maketrans('', '', '\u00ad\u200b\u2060\ufeff')
# What Word and the like write when nobody gave the book a title
NO_TITLE = re.compile(r'Microsoft Word\b.*|untitled|unknown|.*\.(docx?|rtf|indd|pdf)', re.IGNORECASE)
FILE_ENDING = re.compile(r'(\.fb2)?\.\w+$', re.IGNORECASE)
GUTENBERG_START = re.compile(r'\*\*\* ?START OF TH(?:E|IS) PROJECT GUTENBERG[^*]*\*\*\*')
GUTENBERG_END = re.compile(r'\*\*\* ?END OF TH(?:E|IS) PROJECT GUTENBERG')
GUTENBERG_TITLE = re.compile(r'^Title: (.+)$', re.MULTILINE)
# With fewer empty lines than this, every line is a paragraph of its own
MAX_PARAGRAPH_CHARS = 2000
SENTENCE_END = re.compile(r'[.!?…:。！？]["”’»)」』]*$')
# A line this often on top or at the bottom of the pages is the book's name or a chapter's
REPEATED_PAGES = 4
# PDFium breaks when two threads use it
PDF_LOCK = threading.Lock()
# What it puts where a line broke a word in two
BROKEN_WORD = '\ufffe'
BROKEN_LETTER = '\ufffd'


class BookError(Exception):
    def __init__(self, key: str):
        super().__init__(key)
        self.key = key


def read_book(data: bytes, file_name: str) -> Tuple[str, str]:
    try:
        title, text = _read(data, file_name)
    except READ_ERRORS as e:
        logger.error(f"Failed to read the book {file_name}: {type(e).__name__} {e}")
        raise BookError('error_book_format')
    title, text = _without_license(title, text)
    title = ' '.join(title.translate(INVISIBLE).split())
    text = text.translate(INVISIBLE).strip()
    if not text:
        raise BookError('error_book_empty')
    if len(text) > MAX_TEXT_CHARS:
        raise BookError('error_book_big')
    if not title or NO_TITLE.fullmatch(title):
        title = FILE_ENDING.sub('', os.path.basename(file_name))
    return title, text


def _read(data: bytes, file_name: str) -> Tuple[str, str]:
    if b'%PDF-' in data[:1024]:
        return _read_pdf(data)
    if data.startswith(b'{\\rtf'):
        text = RTF_PICTURE.sub(b' ', data).decode('latin-1')
        return '', _paragraphs(rtf_to_text(text, errors='replace').split('\n'))
    if zipfile.is_zipfile(io.BytesIO(data)):
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            return _read_zip(archive)
    if b'<FictionBook' in data[:4096]:
        return _read_fb2(data)
    text = _decode(data)
    if '<FictionBook' in text[:4096]:
        return _read_broken_fb2(text)
    if HTML_START.match(text) or file_name.lower().endswith(HTML_FILES):
        return _read_page(text)
    return '', _plain_text(text)


def _read_page(text: str) -> Tuple[str, str]:
    page = _PageText()
    page.feed(text)
    page.close()
    return page.title, page.text()


def _decode(data: bytes) -> str:
    if data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return data.decode('utf-16')
    if b'\0' in data:
        raise ValueError('Not a text')
    text = data.decode('utf-8-sig', 'replace')
    broken = text.count(BROKEN_LETTER)
    # A few bad bytes don't make it another encoding
    if not broken or sum(letter > '\x7f' for letter in text) > broken * 2:
        return text
    return _decode_old(data)


def _decode_old(data: bytes) -> str:
    # The guess often takes French or Portuguese for another language
    if not NAMED_ENCODING.search(data[:4096]) and _is_western(data):
        return data.decode('cp1252', 'replace')
    # Old Russian and Chinese files are in the encodings of their time
    guess = from_bytes(data).best()
    if guess is None:
        raise ValueError('Unknown encoding')
    return str(guess)


def _is_western(data: bytes) -> bool:
    # Accents stand alone between plain letters, Russian and Chinese letters come in rows
    letters = len(data.translate(None, bytes(range(128))))
    in_rows = sum(len(row) for row in LETTER_ROW.findall(data))
    return letters * 3 < len(data) and in_rows * 4 < letters


def _plain_text(text: str) -> str:
    text = text.replace('\r\n', '\n').replace('\r', '\n')
    blocks = re.split(r'\n[^\S\n]*\n', text)
    if len(text) > len(blocks) * MAX_PARAGRAPH_CHARS:
        blocks = text.split('\n')
    return _paragraphs(blocks)


def _paragraphs(blocks: Iterable[str]) -> str:
    return '\n\n'.join(filter(None, (' '.join(block.split()) for block in blocks)))


def _without_license(title: str, text: str) -> Tuple[str, str]:
    # The license would pass for the ending of the book
    start = GUTENBERG_START.search(text)
    if not start:
        return title, text
    end = GUTENBERG_END.search(text, start.end())
    # The header is one paragraph after another, its title line can have others behind it
    named = GUTENBERG_TITLE.search(text[:start.start()])
    return title or (named.group(1) if named else ''), text[start.end():end.start() if end else None]


class _PageText(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.title = ''
        self.parts: List[str] = []
        self.in_title = False
        # The tag being left out and how many of the same are open inside it
        self.hidden: Optional[str] = None
        self.depth = 0

    def handle_starttag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> None:
        kinds = (dict(attrs).get('epub:type') or '').split()
        if EPILOGUE in kinds:
            self.hidden = None
        if self.hidden:
            self.depth += tag == self.hidden
        elif tag in HIDDEN_TAGS or tag in CLOSED_TAGS and not EXTRAS.isdisjoint(kinds):
            self.hidden = tag
            self.depth = 1
        elif tag == 'title':
            self.in_title = True
        elif tag in BLOCK_TAGS:
            self.parts.append('\n\n')
        elif tag == 'br':
            self.parts.append('\n')

    def handle_endtag(self, tag: str) -> None:
        if tag == self.hidden:
            self.depth -= 1
            if not self.depth:
                self.hidden = None
        elif tag == 'title':
            self.in_title = False
        elif tag in BLOCK_TAGS and not self.hidden:
            self.parts.append('\n\n')

    def handle_data(self, data: str) -> None:
        if self.in_title:
            self.title += data
        elif not self.hidden:
            self.parts.append(re.sub(r'\s+', ' ', data))

    def text(self) -> str:
        blocks = re.split(r'\n\s*\n', ''.join(self.parts))
        lines = ('\n'.join(line.strip() for line in block.split('\n')).strip() for block in blocks)
        return '\n\n'.join(filter(None, lines))


def _read_zip(archive: zipfile.ZipFile) -> Tuple[str, str]:
    names = set(archive.namelist())
    if 'META-INF/container.xml' in names:
        return _read_epub(archive)
    document = next((name for name in names if DOCX_TEXT.fullmatch(name)), None)
    if document:
        return _read_docx(archive, document)
    if 'content.xml' in names:
        return _read_odt(archive)
    book = next((name for name in sorted(names) if name.lower().endswith('.fb2')), None)
    if book is None:
        raise ValueError('No book in this ZIP')
    return _read_fb2(_unpack(archive, book))


def _unpack(archive: zipfile.ZipFile, name: str, room: Optional[int] = None) -> bytes:
    room = MAX_UNPACKED_BYTES if room is None else room
    if archive.getinfo(name).flag_bits & 1:
        raise BookError('error_book_locked')
    # The size written in the ZIP can be a lie, so only this much is read
    with archive.open(name) as file:
        data = file.read(room + 1)
    if len(data) > room:
        raise BookError('error_book_big')
    return data


def _read_epub(archive: zipfile.ZipFile) -> Tuple[str, str]:
    container = ElementTree.fromstring(_unpack(archive, 'META-INF/container.xml'))
    package_path = _all(container, 'rootfile')[0].attrib['full-path']
    package = ElementTree.fromstring(_unpack(archive, package_path))
    files = {item.get('id'): item.get('href') for item in _all(package, 'item')}
    folder = posixpath.dirname(package_path)
    # Windows doesn't mind the wrong case in a name, so some books have it
    real_names = {name.lower(): name for name in archive.namelist()}
    paths = [posixpath.normpath(posixpath.join(folder, unquote(files.get(item.get('idref')) or '')))
             for item in _all(package, 'itemref') if item.get('linear') != 'no']
    pages = [real_names.get(path.lower(), path) for path in paths]
    if not _locked_files(archive).isdisjoint(pages):
        raise BookError('error_book_locked')
    texts = []
    room = MAX_UNPACKED_BYTES
    for path in pages:
        try:
            data = _unpack(archive, path, room)
            texts.append(_read_page(_decode(data))[1])
        except READ_ERRORS as e:
            # The rest of the book is still worth having
            logger.error(f"Failed to read {path} of an EPUB: {type(e).__name__} {e}")
            continue
        room -= len(data)
    if not texts:
        raise ValueError('No pages in this EPUB')
    return _title(package, 'title'), '\n\n'.join(filter(None, texts))


def _locked_files(archive: zipfile.ZipFile) -> Set[str]:
    # Many books only scramble their fonts, those still open
    if 'META-INF/encryption.xml' not in archive.namelist():
        return set()
    encryption = ElementTree.fromstring(_unpack(archive, 'META-INF/encryption.xml'))
    return {unquote(element.get('URI', '')) for element in _all(encryption, 'CipherReference')}


def _read_fb2(data: bytes) -> Tuple[str, str]:
    data = FB2_PICTURE.sub(b'', data)
    try:
        book = ElementTree.fromstring(data)
    except (ElementTree.ParseError, LookupError, ValueError) as e:
        if b'<!ENTITY' in data:
            raise
        logger.error(f"Failed to read an FB2 as XML, trying it as a page: {e}")
        encoding = XML_ENCODING.match(data)
        return _read_broken_fb2(data.decode(encoding.group(1).decode(), 'replace') if encoding else _decode(data))
    lines = [''.join(line.itertext()) for body in _all(book, 'body') if body.get('name') not in FB2_NOTES
             for line in body.iter() if _name(line) in FB2_LINES]
    return _title(book, 'book-title'), _paragraphs(lines)


def _read_broken_fb2(text: str) -> Tuple[str, str]:
    title = re.search(r'<book-title[^>]*>(.*?)</book-title>', text, re.DOTALL)
    bodies = re.findall(r'<body\b([^>]*)>(.*?)(?:</body>|\Z)', text, re.DOTALL)
    story = ''.join(body for attributes, body in bodies if not any(f'"{name}"' in attributes for name in FB2_NOTES))
    # A title here is a chapter's, a page has only one for the whole book
    return title.group(1) if title else '', _read_page(re.sub(r'(</?)title\b', r'\1div', story))[1]


def _read_docx(archive: zipfile.ZipFile, name: str) -> Tuple[str, str]:
    document = ElementTree.fromstring(_unpack(archive, name))
    # Word keeps a second copy of every text box for old versions
    copies = {line for copy in _all(document, 'Fallback') for line in copy.iter()}
    lines = [_docx_text(line) for line in _all(document, 'p') if line not in copies]
    has_title = 'docProps/core.xml' in archive.namelist()
    title = _title(ElementTree.fromstring(_unpack(archive, 'docProps/core.xml')), 'title') if has_title else ''
    return title, _paragraphs(lines)


def _docx_text(element: ElementTree.Element) -> str:
    text = ''
    for part in element:
        name = _name(part)
        if name == 't':
            text += part.text or ''
        elif name in DOCX_LETTERS:
            text += DOCX_LETTERS[name]
        elif name not in ('p', 'Fallback'):
            text += _docx_text(part)
    return text


def _read_odt(archive: zipfile.ZipFile) -> Tuple[str, str]:
    if 'META-INF/manifest.xml' in archive.namelist() and b'encryption-data' in _unpack(archive, 'META-INF/manifest.xml'):
        raise BookError('error_book_locked')
    content = ElementTree.fromstring(_unpack(archive, 'content.xml'))
    notes = {line for name in ODT_NOTES for note in _all(content, name) for line in note.iter()}
    lines = [_odt_text(line) for text in _all(content, 'text') for line in text.iter() if _name(line) in ('p', 'h') and line not in notes]
    has_title = 'meta.xml' in archive.namelist()
    title = _title(ElementTree.fromstring(_unpack(archive, 'meta.xml')), 'title') if has_title else ''
    return title, _paragraphs(lines)


def _odt_text(element: ElementTree.Element) -> str:
    text = element.text or ''
    for part in element:
        if _name(part) in ('s', 'tab', 'line-break'):
            text += ' '
        elif _name(part) not in ODT_NOTES:
            text += _odt_text(part)
        text += part.tail or ''
    return text


def _read_pdf(data: bytes) -> Tuple[str, str]:
    with PDF_LOCK:
        try:
            document = PdfDocument(data)
        except PdfiumError as e:
            if e.err_code == FPDF_ERR_PASSWORD:
                raise BookError('error_book_locked')
            raise
        with closing(document):
            pages = _pdf_pages(document)
            title = document.get_metadata_dict().get('Title')
    return title or '', _pdf_paragraphs(_without_headers(pages))


def _pdf_pages(document: PdfDocument) -> List[List[str]]:
    pages = []
    size = 0
    for number in range(len(document)):
        try:
            with closing(document[number]) as page, closing(page.get_textpage()) as text_page:
                text = text_page.get_text_range().replace(BROKEN_WORD, '')
        except PdfiumError as e:
            logger.error(f"Failed to read page {number + 1} of a PDF: {e}")
            continue
        size += len(text)
        if size > MAX_TEXT_CHARS:
            raise BookError('error_book_big')
        pages.append([line.strip() for line in text.splitlines() if line.strip()])
    return pages


def _without_headers(pages: List[List[str]]) -> List[str]:
    def shape(line: str) -> str:
        return re.sub(r'\d+', '#', line)

    ends = Counter(shape(line) for page in pages for line in {*page[:1], *page[-1:]})
    repeated = {line for line, count in ends.items() if count >= REPEATED_PAGES}
    lines = []
    for page in pages:
        last = len(page) - 1
        lines += [line for number, line in enumerate(page) if number not in (0, last) or shape(line) not in repeated]
    return lines


def _pdf_paragraphs(lines: List[str]) -> str:
    # A PDF only has lines, a short one that ends a sentence ends the paragraph too
    full = sorted(len(line) for line in lines)[len(lines) * 3 // 4] if lines else 0
    parts = []
    for line in lines:
        if SENTENCE_END.search(line) and len(line) < full * 0.85:
            parts.append(f"{line}\n\n")
        elif re.search(r'\w-$', line):
            parts.append(line[:-1])
        else:
            parts.append(f"{line} ")
    return _paragraphs(''.join(parts).split('\n\n'))


def _all(root: ElementTree.Element, name: str) -> List[ElementTree.Element]:
    return [element for element in root.iter() if _name(element) == name]


def _name(element: ElementTree.Element) -> str:
    # Without the namespace, the same format comes with several
    return str(element.tag).rpartition('}')[2]


def _title(root: ElementTree.Element, name: str) -> str:
    return next((''.join(element.itertext()).strip() for element in _all(root, name)), '')
