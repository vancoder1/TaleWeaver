import codecs
import io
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
# A small ZIP can unpack into gigabytes
MAX_UNPACKED_BYTES = 200 * 1024 * 1024
# What a broken file can raise on the way, all of it means "can't read this"
READ_ERRORS = (ValueError, TypeError, KeyError, IndexError, AttributeError, RuntimeError, EOFError, zlib.error, zipfile.BadZipFile,
               ElementTree.ParseError)
BLOCK_TAGS = {'p', 'div', 'section', 'article', 'blockquote', 'li', 'tr', 'hr', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6'}
HIDDEN_TAGS = {'script', 'style'}
# Notes and extras an EPUB marks as not the story
EXTRAS = {'backmatter', 'footnote', 'footnotes', 'endnote', 'endnotes', 'rearnote', 'rearnotes', 'bibliography', 'index', 'toc',
          'copyright-page', 'colophon'}
FB2_LINES = {'p', 'v', 'subtitle', 'text-author'}
FB2_NOTES = {'notes', 'comments', 'footnotes'}
HTML_START = re.compile(r'\s*(<\?xml[^>]*>\s*)?(<!--.*?-->\s*)*<(!doctype html|html|head|body)\b', re.IGNORECASE | re.DOTALL)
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


class BookError(Exception):
    def __init__(self, key: str):
        super().__init__(key)
        self.key = key


def read_book(data: bytes, file_name: str) -> Tuple[str, str]:
    try:
        title, text = _read(data)
    except READ_ERRORS as e:
        logger.error(f"Failed to read the book {file_name}: {type(e).__name__} {e}")
        raise BookError('error_book_format')
    title, text = _without_license(title, text)
    text = text.strip()
    if not text:
        raise BookError('error_book_empty')
    if len(text) > MAX_TEXT_CHARS:
        raise BookError('error_book_big')
    return ' '.join(title.split()) or os.path.splitext(os.path.basename(file_name))[0], text


def _read(data: bytes) -> Tuple[str, str]:
    if b'%PDF-' in data[:1024]:
        return _read_pdf(data)
    if data.startswith(b'{\\rtf'):
        return '', _paragraphs(rtf_to_text(data.decode('latin-1'), errors='replace').split('\n'))
    if zipfile.is_zipfile(io.BytesIO(data)):
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            return _read_zip(archive)
    if b'<FictionBook' in data[:4096]:
        return _read_fb2(data)
    text = _decode(data)
    if HTML_START.match(text):
        page = _PageText()
        page.feed(text)
        page.close()
        return page.title, page.text()
    return '', _plain_text(text)


def _decode(data: bytes) -> str:
    if data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return data.decode('utf-16')
    if b'\0' in data:
        raise ValueError('Not a text')
    try:
        return data.decode('utf-8-sig')
    except UnicodeDecodeError:
        # Old Russian and Chinese files are in the encodings of their time
        guess = from_bytes(data).best()
        if guess is None:
            raise ValueError('Unknown encoding')
        return str(guess)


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
        if self.hidden:
            self.depth += tag == self.hidden
        elif tag in HIDDEN_TAGS or not EXTRAS.isdisjoint((dict(attrs).get('epub:type') or '').split()):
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
    if 'word/document.xml' in names:
        return _read_docx(archive)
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
    pages = [posixpath.normpath(posixpath.join(folder, unquote(files[item.get('idref')])))
             for item in _all(package, 'itemref') if item.get('linear') != 'no']
    if not _locked_files(archive).isdisjoint(pages):
        raise BookError('error_book_locked')
    texts = []
    room = MAX_UNPACKED_BYTES
    for path in pages:
        data = _unpack(archive, path, room)
        room -= len(data)
        page = _PageText()
        page.feed(_decode(data))
        page.close()
        texts.append(page.text())
    return _title(package, 'title'), '\n\n'.join(filter(None, texts))


def _locked_files(archive: zipfile.ZipFile) -> Set[str]:
    # Many books only scramble their fonts, those still open
    if 'META-INF/encryption.xml' not in archive.namelist():
        return set()
    encryption = ElementTree.fromstring(_unpack(archive, 'META-INF/encryption.xml'))
    return {unquote(element.get('URI', '')) for element in _all(encryption, 'CipherReference')}


def _read_fb2(data: bytes) -> Tuple[str, str]:
    book = ElementTree.fromstring(data)
    lines = [''.join(line.itertext()) for body in _all(book, 'body') if body.get('name') not in FB2_NOTES
             for line in body.iter() if _name(line) in FB2_LINES]
    return _title(book, 'book-title'), _paragraphs(lines)


def _read_docx(archive: zipfile.ZipFile) -> Tuple[str, str]:
    document = ElementTree.fromstring(_unpack(archive, 'word/document.xml'))
    spaces = {'tab': ' ', 'br': ' ', 'cr': ' '}
    lines = [''.join(part.text or '' if _name(part) == 't' else spaces.get(_name(part), '') for part in line.iter())
             for line in _all(document, 'p')]
    has_title = 'docProps/core.xml' in archive.namelist()
    title = _title(ElementTree.fromstring(_unpack(archive, 'docProps/core.xml')), 'title') if has_title else ''
    return title, _paragraphs(lines)


def _read_odt(archive: zipfile.ZipFile) -> Tuple[str, str]:
    if 'META-INF/manifest.xml' in archive.namelist() and b'encryption-data' in _unpack(archive, 'META-INF/manifest.xml'):
        raise BookError('error_book_locked')
    content = ElementTree.fromstring(_unpack(archive, 'content.xml'))
    notes = {line for note in _all(content, 'note') for line in note.iter()}
    lines = [_odt_text(line) for text in _all(content, 'text') for line in text.iter() if _name(line) in ('p', 'h') and line not in notes]
    has_title = 'meta.xml' in archive.namelist()
    title = _title(ElementTree.fromstring(_unpack(archive, 'meta.xml')), 'title') if has_title else ''
    return title, _paragraphs(lines)


def _odt_text(element: ElementTree.Element) -> str:
    text = element.text or ''
    for part in element:
        if _name(part) in ('s', 'tab', 'line-break'):
            text += ' '
        elif _name(part) != 'note':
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
        with closing(document[number]) as page, closing(page.get_textpage()) as text_page:
            text = text_page.get_text_range().replace(BROKEN_WORD, '')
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
    text = ''
    for line in lines:
        text += line
        if SENTENCE_END.search(line) and len(line) < full * 0.85:
            text += '\n\n'
        elif re.search(r'\w-$', line):
            text = text[:-1]
        else:
            text += ' '
    return _paragraphs(text.split('\n\n'))


def _all(root: ElementTree.Element, name: str) -> List[ElementTree.Element]:
    return [element for element in root.iter() if _name(element) == name]


def _name(element: ElementTree.Element) -> str:
    # Without the namespace, the same format comes with several
    return str(element.tag).rpartition('}')[2]


def _title(root: ElementTree.Element, name: str) -> str:
    return next((''.join(element.itertext()).strip() for element in _all(root, name)), '')
