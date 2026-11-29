# coding: utf-8
"""Static, read-only rules for the official 七猫中文网 website."""

QIMAO_SOURCE = {
    "bookSourceName": "七猫中文网",
    "bookSourceUrl": "https://www.qimao.com",
    "bookSourceGroup": "优先书源",
    "enabled": True,
    "searchUrl": "https://www.qimao.com/api/search/result?keyword={{key}}&page={{page}}",
    "ruleSearch": {
        "bookList": "$.data.search_list[*]",
        "name": "$.title",
        "bookUrl": "$.read_url",
        "author": "$.author",
        "intro": "$.intro",
        "kind": "$.category2_name",
        "lastChapter": "$.latest_chapter_title",
        "coverUrl": "$.image_link",
    },
    "ruleBookInfo": {
        "tocUrl": "https://www.qimao.com/api/book/chapter-list?book_id={{baseUrl.match(/shuku\/(\d+)/)[1]}}",
    },
    "ruleToc": {
        "chapterList": "$.data.chapters[*]",
        "chapterName": "$.title",
        "chapterUrl": "https://www.qimao.com/shuku/{{baseUrl.match(/book_id=(\d+)/)[1]}}-{{$.id}}/",
    },
    "ruleContent": {"content": "@css:.article"},
}
