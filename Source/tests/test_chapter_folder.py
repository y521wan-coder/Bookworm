import pytest

from bookworm.document import DocumentError, create_document
from bookworm.document.uri import DocumentUri


def chapter_folder_uri(path):
    return DocumentUri(format="chapter-folder", path=str(path), openner_args={})


def test_chapter_folder_uses_natural_filename_order(tmp_path):
    (tmp_path / "10_第十章.txt").write_text("第十章正文", encoding="utf-8")
    (tmp_path / "2_第二章.txt").write_text("第二章正文", encoding="utf-8")
    (tmp_path / "1_第一章.txt").write_text("第一章正文", encoding="utf-8-sig")
    (tmp_path / "封面.jpg").write_bytes(b"not a chapter")

    document = create_document(chapter_folder_uri(tmp_path))

    assert document.metadata.title == tmp_path.name
    assert document.chapter_titles == ("1 第一章", "2 第二章", "10 第十章")
    assert [document[index].get_text() for index in range(len(document))] == [
        "第一章正文",
        "第二章正文",
        "第十章正文",
    ]
    assert [section.title for section in document.toc_tree.children] == list(
        document.chapter_titles
    )
    assert [section.pager.first for section in document.toc_tree.children] == [0, 1, 2]


def test_chapter_folder_rejects_folder_without_txt_files(tmp_path):
    (tmp_path / "说明.md").write_text("没有章节", encoding="utf-8")
    document = create_document(chapter_folder_uri(tmp_path), read=False)

    with pytest.raises(DocumentError):
        document.read()
