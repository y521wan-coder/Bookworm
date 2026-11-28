# coding: utf-8

from __future__ import annotations

import re
from functools import cached_property
from pathlib import Path

import ftfy
from blake3 import blake3

from bookworm.utils import TextContentDecoder, remove_excess_blank_lines

from .. import BookMetadata
from .. import DocumentCapability as DC
from .. import BaseDocument, BasePage, DocumentError, Pager, ReadingMode, Section


def _natural_sort_key(path: Path):
    return tuple(
        (0, int(part)) if part.isdigit() else (1, part.casefold())
        for part in re.split(r"(\d+)", path.name)
    )


class ChapterFolderPage(BasePage):
    """One TXT file in a chapter folder."""

    def get_text(self):
        return self.document.get_chapter_content(self.index)

    def get_label(self):
        return self.document.chapter_titles[self.index]


class ChapterFolderDocument(BaseDocument):
    """Expose a folder of TXT files as one chapter-by-chapter document."""

    __internal__ = True
    is_chapter_folder = True
    format = "chapter-folder"
    name = "章节文件夹"
    extensions = ()
    capabilities = DC.ASYNC_READ | DC.TOC_TREE | DC.LINKS
    supported_reading_modes = (ReadingMode.CHAPTER_BASED,)
    default_reading_mode = ReadingMode.CHAPTER_BASED

    def read(self):
        folder = self.get_file_system_path()
        if not folder.is_dir():
            raise DocumentError(f"Not a directory: {folder}")
        self.chapter_files = tuple(
            sorted(
                (
                    path
                    for path in folder.iterdir()
                    if path.is_file() and path.suffix.casefold() == ".txt"
                ),
                key=_natural_sort_key,
            )
        )
        if not self.chapter_files:
            raise DocumentError(f"No TXT chapters found in folder: {folder}")
        self.chapter_titles = tuple(path.stem.replace("_", " ", 1) for path in self.chapter_files)
        self._chapter_bytes = tuple(path.read_bytes() for path in self.chapter_files)
        self._chapter_content_cache = {}
        hasher = blake3(b"bookworm-chapter-folder-v1")
        for path, content in zip(self.chapter_files, self._chapter_bytes, strict=True):
            encoded_name = path.name.encode("utf-8")
            hasher.update(len(encoded_name).to_bytes(4, "big"))
            hasher.update(encoded_name)
            hasher.update(len(content).to_bytes(8, "big"))
            hasher.update(content)
        self._content_hash = hasher.hexdigest()
        self._content_hash_has_images = False
        super().read()

    @staticmethod
    def _decode_chapter(content: bytes):
        content = TextContentDecoder(content).get_utf8()
        content = remove_excess_blank_lines(content)
        config = ftfy.TextFixerConfig(
            fix_character_width=False,
            uncurl_quotes=False,
            fix_latin_ligatures=False,
            normalization="NFC",
            unescape_html=False,
            fix_line_breaks=True,
        )
        return ftfy.fix_text(content, config)

    def get_chapter_content(self, index):
        if index not in self._chapter_content_cache:
            self._chapter_content_cache[index] = self._decode_chapter(self._chapter_bytes[index])
        return self._chapter_content_cache[index]

    def __len__(self):
        return len(self.chapter_files)

    def get_page(self, index):
        if index not in self:
            raise IndexError(index)
        return ChapterFolderPage(self, index)

    @cached_property
    def toc_tree(self):
        children = [
            Section(
                title=title,
                pager=Pager(first=index, last=index),
            )
            for index, title in enumerate(self.chapter_titles)
        ]
        return Section(
            title=self.metadata.title,
            children=children,
            pager=Pager(first=0, last=len(self) - 1),
        )

    @cached_property
    def metadata(self):
        return BookMetadata(
            title=Path(self.uri.path).name,
            author="",
            publication_year="",
        )

    def close(self):
        super().close()
        self.chapter_files = ()
        self.chapter_titles = ()
        self._chapter_bytes = ()
        self._chapter_content_cache = {}
