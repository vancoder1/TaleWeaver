import hashlib
import os
import re
import sqlite3
import tempfile
import unicodedata
from contextlib import closing
from pathlib import Path
from typing import Dict, Iterable, Iterator, List, Tuple

from loguru import logger

# Checked on 90 questions about 10 books, longer or shorter ones don't find more
PASSAGE_CHARS = 800
# So "wizards" finds "wizard" and "волшебнику" finds "волшебник", in every language alike
WORD_CHARS = 5
# The best ones for the action and for the turns before it, added up
BEST_PASSAGES = 200
WORDS = re.compile(r'[^\W_]+')
# Chinese, Japanese and Korean words don't stand apart, their letters go in pairs
PAIRED_LETTERS = re.compile(r'[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]+')
SENTENCE_ENDS = re.compile(r'[.!?…]["”’»)]*\s|[。！？][」』”]*')
BOOK_ID = re.compile(r'[0-9a-f]{16}')
TABLES = '''
CREATE TABLE book (title TEXT, size INTEGER);
CREATE TABLE passages (id INTEGER PRIMARY KEY, text TEXT);
CREATE VIRTUAL TABLE search USING fts5(words, content='', tokenize='unicode61 remove_diacritics 2');
'''


def add_book(books_dir: str, title: str, text: str) -> str:
    # By its text, so the same book added again is still the one its stories know
    book_id = hashlib.sha256(text.encode('utf-8', 'replace')).hexdigest()[:16]
    if book_exists(books_dir, book_id):
        return book_id
    os.makedirs(books_dir, exist_ok=True)
    handle, unfinished = tempfile.mkstemp('.tmp', dir=books_dir)
    os.close(handle)
    try:
        _write(unfinished, title, text)
        os.replace(unfinished, _book_file(books_dir, book_id))
    finally:
        if os.path.exists(unfinished):
            os.remove(unfinished)
    return book_id


def _write(path: str, title: str, text: str) -> None:
    # A broken character can't be saved, it becomes a ?
    text = text.encode('utf-8', 'replace').decode('utf-8')
    title = title.encode('utf-8', 'replace').decode('utf-8')
    with closing(sqlite3.connect(path)) as book:
        book.executescript(TABLES)
        book.execute('INSERT INTO book VALUES (?, ?)', (title, len(text)))
        for number, passage in enumerate(_passages(text)):
            book.execute('INSERT INTO passages VALUES (?, ?)', (number, passage))
            book.execute('INSERT INTO search (rowid, words) VALUES (?, ?)', (number, ' '.join(_words(passage))))
        book.commit()


def list_books(books_dir: str) -> Dict[str, str]:
    if not os.path.isdir(books_dir):
        return {}
    books = {}
    for file in os.listdir(books_dir):
        book_id, extension = os.path.splitext(file)
        if extension != '.db' or not book_exists(books_dir, book_id):
            continue
        try:
            with closing(_open(books_dir, book_id)) as book:
                books[book_id] = book.execute('SELECT title FROM book').fetchone()[0]
        except (sqlite3.Error, TypeError) as e:
            logger.error(f"Failed to open the book {file}: {e}")
    return dict(sorted(books.items(), key=lambda item: item[1].lower()))


def book_exists(books_dir: str, book_id: str) -> bool:
    return BOOK_ID.fullmatch(book_id) is not None and os.path.exists(_book_file(books_dir, book_id))


def book_size(books_dir: str, book_id: str) -> int:
    with closing(_open(books_dir, book_id)) as book:
        return book.execute('SELECT size FROM book').fetchone()[0]


def trash_book(books_dir: str, trash_dir: str, book_id: str) -> None:
    os.makedirs(trash_dir, exist_ok=True)
    os.replace(_book_file(books_dir, book_id), _book_file(trash_dir, book_id))


def find_passages(books_dir: str, book_id: str, action: str, context: str, room: int) -> List[str]:
    action_words = dict.fromkeys(_words(action))
    context_words = [word for word in dict.fromkeys(_words(context)) if word not in action_words]
    with closing(_open(books_dir, book_id)) as book:
        scores = _scores(book, action_words)
        for number, score in _scores(book, context_words).items():
            scores[number] = scores.get(number, 0) + score
        best = sorted(scores, key=scores.get, reverse=True)
        # Read in the book's order, whatever fits best came first only to get in
        return [text for _, text in sorted(_fitting(book, best, room))]


def opening(books_dir: str, book_id: str, room: int) -> List[str]:
    with closing(_open(books_dir, book_id)) as book:
        # More than fit, _fitting() stops in time
        return [text for _, text in _fitting(book, range(room // 100 + 1), room)]


def _open(books_dir: str, book_id: str) -> sqlite3.Connection:
    # Read only, a missing file would be made anew and empty otherwise
    return sqlite3.connect(f"{Path(_book_file(books_dir, book_id)).absolute().as_uri()}?mode=ro", uri=True)


def _scores(book: sqlite3.Connection, words: Iterable[str]) -> Dict[int, float]:
    query = ' OR '.join(f'"{word}"' for word in words)
    if not query:
        return {}
    # bm25 is lower for a better match
    return dict(book.execute('SELECT rowid, -bm25(search) FROM search WHERE search MATCH ? ORDER BY bm25(search) LIMIT ?',
                             (query, BEST_PASSAGES)))


def _fitting(book: sqlite3.Connection, numbers: Iterable[int], room: int) -> Iterator[Tuple[int, str]]:
    for number in numbers:
        row = book.execute('SELECT text FROM passages WHERE id = ?', (number,)).fetchone()
        if row is None or len(row[0]) > room:
            return
        room -= len(row[0])
        yield number, row[0]


def _passages(text: str) -> Iterator[str]:
    passage = ''
    for paragraph in filter(None, (part.strip() for part in text.split('\n\n'))):
        start = 0
        while start < len(paragraph):
            room = PASSAGE_CHARS - len(passage) - 1
            if len(paragraph) - start <= room:
                passage = f"{passage}\n{paragraph[start:]}".strip()
                break
            # More than half full is good enough, the paragraph starts the next one
            if len(passage) >= PASSAGE_CHARS // 2:
                yield passage
                passage = ''
                continue
            ends = [match.end() for match in SENTENCE_ENDS.finditer(paragraph, start, start + room)]
            end = ends[-1] if ends else start + room
            yield f"{passage}\n{paragraph[start:end]}".strip()
            passage = ''
            start = end
    if passage:
        yield passage


def _words(text: str) -> List[str]:
    words = []
    for word in WORDS.findall(unicodedata.normalize('NFKC', text).lower()):
        start = 0
        for match in PAIRED_LETTERS.finditer(word):
            if match.start() > start:
                words.append(word[start:match.start()][:WORD_CHARS])
            letters = match.group()
            words += [letters[index:index + 2] for index in range(len(letters) - 1)] or [letters]
            start = match.end()
        if start < len(word):
            words.append(word[start:][:WORD_CHARS])
    return words


def _book_file(books_dir: str, book_id: str) -> str:
    return os.path.join(books_dir, f"{book_id}.db")
