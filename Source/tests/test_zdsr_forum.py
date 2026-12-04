from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest
import requests
import wx

from bookworm import zdsr_forum


def test_floor_labels_can_be_shown_or_hidden():
    post = zdsr_forum.ForumPost("2楼 张三", "内容", ())
    assert zdsr_forum._post_label(post, 1, True) == "2楼沙发 张三"
    assert zdsr_forum._post_label(post, 1, False) == "张三"
    assert zdsr_forum._post_label(zdsr_forum.ForumPost("李四", "内容", ()), 2, True) == "3楼地板 李四"


def test_clean_reading_keeps_own_reply_and_removes_quote_and_source(monkeypatch):
    html = ('<div id="body"><div class="post"><div class="post-meta">2楼 桑瑞</div>'
            '<div class="message"><p>回葫芦居士的1楼</p>'
            '其实也不是非常大，小规模的欢迎仪式是可以的。<br/>'
            '来自：<a href="/download">之多云</a>'
            '<blockquote><span>引用 葫芦居士：</span><p>先复制一段摘要。</p></blockquote>'
            '</div></div></div>')
    page = zdsr_forum.ZdsrForumClient.parse_page(FakeResponse(html))
    post = page.posts[0]
    assert "引用 葫芦居士" in post.text
    assert post.reading_text == "回葫芦居士的1楼\n其实也不是非常大，小规模的欢迎仪式是可以的。"
    monkeypatch.setattr(zdsr_forum.config, "conf", {"zdsr_forum": {"read_posts_without_quotes": False}})
    assert zdsr_forum._post_reading_text(post) == post.text
    zdsr_forum.config.conf["zdsr_forum"]["read_posts_without_quotes"] = True
    assert zdsr_forum._post_reading_text(post) == post.reading_text


def test_clean_reading_puts_each_complete_reply_in_one_floor_list_item(monkeypatch):
    own_reply = "回葫芦居士的1楼\n" + "正文很长。" * 45
    post = zdsr_forum.ForumPost("2楼 桑瑞", own_reply + "\n来自\n之多云\n引用旧帖", (),
                               reading_text=own_reply)
    page = zdsr_forum.ForumPage("主题", "", "https://www.zd.hk/thread/42", (), (post,))
    dialog = Mock(_post_view_mode="list", _history=[])
    dialog.link_list.GetCount.return_value = 1
    dialog.link_list.IsEnabled.return_value = True
    dialog.link_list.HasFocus.return_value = True
    monkeypatch.setattr(zdsr_forum.config, "conf", {
        "zdsr_forum": {"read_posts_without_quotes": True, "show_floor_labels": False},
    })

    zdsr_forum.ZdsrForumDialog._show_page(dialog, page)

    assert dialog.link_list.Set.call_args.args[0][0] == f"桑瑞：{own_reply}"


@pytest.mark.parametrize("mode,expected_length", [("list", 120), ("classic", 256), ("full", None)])
def test_floor_list_full_mode_does_not_truncate_without_changing_post(monkeypatch, mode, expected_length):
    body = "这一楼的正文。" * 80
    post = zdsr_forum.ForumPost("2楼 桑瑞", body, ())
    page = zdsr_forum.ForumPage("主题", "", "https://www.zd.hk/thread/42", (), (post,))
    dialog = Mock(_post_view_mode=mode, _history=[])
    dialog.link_list.GetCount.return_value = 1
    dialog.link_list.IsEnabled.return_value = True
    dialog.link_list.HasFocus.return_value = True
    monkeypatch.setattr(zdsr_forum.config, "conf", {
        "zdsr_forum": {"read_posts_without_quotes": False, "show_floor_labels": False},
    })

    zdsr_forum.ZdsrForumDialog._show_page(dialog, page)

    expected = body if expected_length is None else body[:expected_length]
    assert dialog.link_list.Set.call_args.args[0][0] == f"桑瑞：{expected}"
    assert post.text == body


def test_author_and_content_only_list_omits_source_quote_and_edit_footer(monkeypatch):
    html = ('<div id="body">'
            '<div class="post"><div class="post-meta">1楼 无语真人</div>'
            '<div class="message">前提是得有能带动这个游戏的电脑。有想玩的朋友，在我帖子下面盖楼吧。'
            '我看看这个游戏在老盲圈子里热度咋样？<br/>本楼来自<a href="/app">天坦百宝箱</a>'
            '</div></div>'
            '<div class="post"><div class="post-meta">2楼 商业版用户许继康</div>'
            '<div class="message">不想玩，题材和战斗方式都不感兴趣。<br/>来自<a href="/app">之多云</a>'
            '<blockquote>引用 无语真人：前提是得有能带动这个游戏的电脑。</blockquote>'
            '<br/>本帖由商业版用户许继康在2026-12-05 00:08:25编辑'
            '</div></div></div>')
    page = zdsr_forum.ZdsrForumClient.parse_page(FakeResponse(html, "https://www.zd.hk/thread/42"))
    assert page.posts[0].content_only_text == (
        "前提是得有能带动这个游戏的电脑。有想玩的朋友，在我帖子下面盖楼吧。"
        "我看看这个游戏在老盲圈子里热度咋样？"
    )
    assert page.posts[1].content_only_text == "不想玩，题材和战斗方式都不感兴趣。"
    assert "本帖由" in page.posts[1].text
    dialog = Mock(_post_view_mode="list", _history=[])
    dialog.link_list.GetCount.return_value = 2
    dialog.link_list.IsEnabled.return_value = True
    dialog.link_list.HasFocus.return_value = True
    monkeypatch.setattr(zdsr_forum.config, "conf", {"zdsr_forum": {
        "read_posts_without_quotes": False,
        "list_author_and_content_only": True,
        "show_floor_labels": True,
    }})

    zdsr_forum.ZdsrForumDialog._show_page(dialog, page)

    labels = dialog.link_list.Set.call_args.args[0]
    assert labels[0] == f"无语真人：{page.posts[0].content_only_text}"
    assert labels[1] == "商业版用户许继康：不想玩，题材和战斗方式都不感兴趣。"
    dialog.link_list.GetSelection.return_value = 1
    zdsr_forum.ZdsrForumDialog._show_selected_post(dialog)
    assert page.posts[1].text in dialog.page_text.SetValue.call_args.args[0]
from bookworm.gui.book_viewer.menubar import FileMenu

AUTHENTICATED_HOME = """
<html><head><title>论坛首页 - 争渡网</title></head><body>
<nav><a href="/user-logout.htm">退出</a></nav>
<div id="body">
  <h1>论坛首页</h1>
  <a href="/forum-1-1.htm">读书交流</a>
  <a href="https://outside.example/unsafe">外部链接</a>
</div>
</body></html>
"""

LOGIN_PAGE = """
<html><head><title>请先登录</title></head><body>
<form id="login_form"></form>
</body></html>
"""


class FakeResponse:
    def __init__(self, text, url="https://www.zd.hk/"):
        self.text = text
        self.url = url

    def raise_for_status(self):
        return None


class FakeSession:
    def __init__(self, get_responses=(), post_response=None):
        self.headers = {}
        self.get_responses = list(get_responses)
        self.post_response = post_response
        self.posts = []
        self.gets = []
        self.closed = False

    def get(self, url, **kwargs):
        self.gets.append((url, kwargs))
        return self.get_responses.pop(0)

    def post(self, url, **kwargs):
        self.posts.append((url, kwargs))
        return self.post_response

    def close(self):
        self.closed = True


def test_zdsr_forum_login_uses_official_contract_without_app_secret(monkeypatch):
    session = FakeSession(
        get_responses=[
            FakeResponse(LOGIN_PAGE, zdsr_forum.LOGIN_URL),
            FakeResponse(AUTHENTICATED_HOME),
        ],
        post_response=FakeResponse(
            '<p class="card-text">登录成功</p>',
            zdsr_forum.LOGIN_ENDPOINT,
        ),
    )
    monkeypatch.setattr(
        zdsr_forum,
        "APP_CONFIG",
        {
            "appkey": "public-app-id",
            "seckey": "private-secret",
            "screenname": "飞船争渡网",
        },
        raising=False,
    )

    page = zdsr_forum.ZdsrForumClient(session=session).login("user", "password")

    assert page.title == "论坛首页"
    assert session.headers["User-Agent"].isascii()
    assert [link.label for link in page.links] == ["读书交流"]
    assert session.posts[0][0] == "https://www.zd.hk/user-login.htm"
    payload = session.posts[0][1]["data"]
    assert payload["email"] == "user"
    assert payload["password"] == "password"
    assert payload["referer"] == "/"
    assert payload["clienttime"].isdigit()
    assert "appkey" not in payload
    assert "seckey" not in payload
    assert "private-secret" not in repr(session.posts)


def test_login_reports_the_official_error_message():
    session = FakeSession(
        get_responses=[
            FakeResponse(LOGIN_PAGE, zdsr_forum.LOGIN_URL),
            FakeResponse(LOGIN_PAGE),
        ],
        post_response=FakeResponse(
            '<html><title>帐号不存在</title><p class="card-text">帐号不存在</p></html>',
            zdsr_forum.LOGIN_ENDPOINT,
        ),
    )

    with pytest.raises(zdsr_forum.ForumLoginError, match="帐号不存在"):
        zdsr_forum.ZdsrForumClient(session=session).login("missing", "bad")


def test_parse_page_keeps_only_https_zdsr_links_and_removes_scripts():
    response = FakeResponse(
        """
        <html><head><title>主题标题 - 争渡网</title></head><body>
        <div id="body">
          <script>secret script text</script>
          <p>帖子正文</p>
          <a href="/thread-42.htm#last">阅读主题</a>
          <a href="http://zd.hk/thread-42.htm#duplicate">重复链接</a>
          <a href="mailto:test@example.com">邮件</a>
        </div></body></html>
        """,
        "https://www.zd.hk/forum-1-1.htm",
    )

    page = zdsr_forum.ZdsrForumClient.parse_page(response)

    assert page.title == "主题标题"
    assert "帖子正文" in page.text
    assert "secret script text" not in page.text
    assert page.links == (
        zdsr_forum.ForumLink(
            "阅读主题",
            "https://www.zd.hk/thread-42.htm",
        ),
    )


def test_fetch_rejects_non_zdsr_urls_before_network_request():
    session = FakeSession()
    client = zdsr_forum.ZdsrForumClient(session=session)
    client.authenticated = True

    with pytest.raises(zdsr_forum.ForumError, match="只能"):
        client.fetch("https://example.com/phishing")

    assert session.gets == []


def test_windows_credential_manager_round_trip(monkeypatch):
    saved = {}

    class MissingCredential(Exception):
        winerror = 1168

    fake = SimpleNamespace(
        CRED_TYPE_GENERIC=1,
        CRED_PERSIST_LOCAL_MACHINE=2,
    )

    def read(target, credential_type, flags):
        if not saved:
            raise MissingCredential()
        return saved

    def write(credential, flags):
        saved.update(credential)

    def delete(target, credential_type, flags):
        if not saved:
            raise MissingCredential()
        saved.clear()

    fake.CredRead = read
    fake.CredWrite = write
    fake.CredDelete = delete
    monkeypatch.setattr(zdsr_forum, "_credential_module", lambda: fake)

    assert zdsr_forum.load_saved_credentials() is None
    zdsr_forum.save_credentials("reader", "secret-password")
    assert zdsr_forum.load_saved_credentials() == ("reader", "secret-password")
    assert saved["TargetName"] == zdsr_forum.CREDENTIAL_TARGET
    assert saved["CredentialBlob"] == "secret-password"
    zdsr_forum.delete_saved_credentials()
    assert zdsr_forum.load_saved_credentials() is None


def test_forum_home_and_section_menus_have_stable_accessible_order():
    page = zdsr_forum.ForumPage(
        "论坛首页", "网页杂项", "https://www.zd.hk/",
        (
            zdsr_forum.ForumLink("使用交流", "https://www.zd.hk/forum-2-1.htm"),
            zdsr_forum.ForumLink("最新回复", "https://www.zd.hk/replies.htm"),
            zdsr_forum.ForumLink("分类排行", "https://www.zd.hk/rank.htm"),
            zdsr_forum.ForumLink("最新主题", "https://www.zd.hk/latest.htm"),
            zdsr_forum.ForumLink("争渡公告", "https://www.zd.hk/forum/1"),
        ),
    )
    home = zdsr_forum.make_forum_menu(page, "home")
    ranking = zdsr_forum.make_forum_menu(page, "分类排行", page)
    boards = zdsr_forum.make_forum_menu(page, "板块大厅", page)

    assert home.text == ranking.text == boards.text == ""
    assert [link.label for link in home.links] == list(zdsr_forum.FORUM_HOME_ITEMS)
    assert home.links[-1].url == "https://www.zd.hk/forum/1"
    assert [link.label for link in ranking.links] == ["最新主题", "最新回复", "抢沙发", "热门回复", "精华主题"]
    assert ranking.links[0].url == "https://www.zd.hk/latest.htm"
    assert [link.label for link in boards.links] == list(zdsr_forum.FORUM_SECTIONS["板块大厅"])
    assert boards.links[0].url == "https://www.zd.hk/forum-2-1.htm"


def test_board_page_prioritizes_topics_over_site_navigation():
    page = zdsr_forum.ForumPage(
        "使用交流", "内容", "https://www.zd.hk/forum-2-1.htm",
        (
            zdsr_forum.ForumLink("发新帖", "https://www.zd.hk/post-thread.htm"),
            zdsr_forum.ForumLink("个人中心", "https://www.zd.hk/user.htm"),
            zdsr_forum.ForumLink("主题一", "https://www.zd.hk/thread-1.htm"),
            zdsr_forum.ForumLink("下一页", "https://www.zd.hk/forum-2-2.htm"),
        ),
    )
    ordered = zdsr_forum.prioritize_forum_topics(page)
    assert [link.label for link in ordered.links] == ["主题一", "下一页"]


def test_board_page_omits_numeric_thread_page_shortcuts_but_keeps_topics():
    page = zdsr_forum.ForumPage(
        "使用交流", "内容", "https://www.zd.hk/forum/2",
        (
            zdsr_forum.ForumLink("主题一", "https://www.zd.hk/thread/184577"),
            zdsr_forum.ForumLink("6", "https://www.zd.hk/thread/184577?page=6"),
            zdsr_forum.ForumLink("主题二", "https://www.zd.hk/thread/185053"),
            zdsr_forum.ForumLink("3", "https://www.zd.hk/thread/185053?page=3"),
            zdsr_forum.ForumLink("6", "https://www.zd.hk/thread/185054"),
        ),
    )

    ordered = zdsr_forum.prioritize_forum_topics(page)

    assert [link.label for link in ordered.links] == ["主题一", "主题二", "6"]


def test_thread_rows_show_board_counts_author_and_post_time_without_changing_title():
    html = '''<div id="body"><div class="threadlist">
      <div class="thread"><div class="subject">
        <a class="grey" href="/forum-index-fid-6.htm">【聊吧】</a>
        <a class="subject_link" href="/thread/186056">刚才刷抖音刷到了这么坏的女人</a>
      </div><div class="username"><span class="grey"><a href="/user/1">么么哒</a></span>
        <span class="small">今天 16:30:02</span></div>
        <div class="views"><span>21 / </span><span>588</span></div>
      </div></div></div>'''
    page = zdsr_forum.ZdsrForumClient.parse_page(
        FakeResponse(html, "https://www.zd.hk/?orderby=tid"))
    topic = next(link for link in page.links if link.label.startswith("刚才刷抖音"))
    assert topic.label == "刚才刷抖音刷到了这么坏的女人"
    assert topic.list_label == (
        "刚才刷抖音刷到了这么坏的女人，所属聊吧，点击588，回复21，"
        "作者么么哒，发表于今天 16:30:02"
    )
    assert zdsr_forum.prioritize_forum_topics(page).links[0] == topic


def test_global_announcements_only_appear_in_announcement_board():
    html = ('<div id="body"><div class="subject"><a class="thread_icon">'
            '<span class="icon-top-3"></span></a><a class="subject_link" '
            'href="/thread/10">公告</a></div><a href="/thread/11">普通主题</a></div>')
    board = zdsr_forum.ZdsrForumClient.parse_page(
        FakeResponse(html, "https://www.zd.hk/forum/2"))
    announcement = zdsr_forum.ZdsrForumClient.parse_page(
        FakeResponse(html, "https://www.zd.hk/forum/1"))
    assert [link.label for link in zdsr_forum.prioritize_forum_topics(board).links] == ["普通主题"]
    assert [link.label for link in zdsr_forum.prioritize_forum_topics(announcement).links] == ["公告", "普通主题"]


def test_lecture_recordings_announcement_stays_in_announcement_board():
    recording = zdsr_forum.ForumLink("争渡大讲堂录音汇总", "https://www.zd.hk/thread/20")
    regular = zdsr_forum.ForumLink("普通主题", "https://www.zd.hk/thread/21")
    board = zdsr_forum.ForumPage("使用交流", "", "https://www.zd.hk/forum/2", (recording, regular))
    announcements = zdsr_forum.ForumPage("争渡公告", "", "https://www.zd.hk/forum/1", (recording, regular))

    assert zdsr_forum.prioritize_forum_topics(board).links == (regular,)
    assert zdsr_forum.prioritize_forum_topics(announcements).links == (recording, regular)


def test_real_forum_shape_extracts_floors_and_page_controls():
    page = zdsr_forum.ZdsrForumClient.parse_page(FakeResponse(
        '<html><title>主题</title><div id="body"><div class="post">'
        '<div class="post-meta">1楼 作者</div><div class="message">第一楼正文'
        '<a href="/thread/12?page=2">链接</a></div>'
        '<a href="/post-post.htm?fid=1&amp;tid=12&amp;pid=99">引用</a></div>'
        '<a href="/thread/12?page=1">1</a><a href="/thread/12?page=2">2</a>'
        '</div></html>',
        "https://www.zd.hk/thread/12",
    ))
    assert len(page.posts) == 1
    assert page.posts[0].heading == "1楼 作者"
    assert "第一楼正文" in page.posts[0].text
    assert page.posts[0].reply_url == "https://www.zd.hk/post-post.htm?fid=1&tid=12&pid=99"
    assert [link.label for link in zdsr_forum.make_page_navigation(page)] == [
        "下一页", "到尾页", "页数跳转 当前第1页 共2页"
    ]
    second_page = zdsr_forum.ForumPage(
        page.title, page.text, "https://www.zd.hk/thread/12?page=2", page.links, page.posts)
    assert [link.label for link in zdsr_forum.make_page_navigation(second_page)] == [
        "第一页", "到尾页", "上一页", "页数跳转 当前第2页 共2页"
    ]
    board = zdsr_forum.ForumPage(
        page.title, page.text, "https://www.zd.hk/forum/2", (
            zdsr_forum.ForumLink("1", "https://www.zd.hk/forum/2?page=1"),
            zdsr_forum.ForumLink("2", "https://www.zd.hk/forum/2?page=2"),
        ))
    assert [link.label for link in zdsr_forum.make_page_navigation(board)] == [
        "第一页", "到尾页", "下一页", "页数跳转 当前第1页 共2页"
    ]


def test_forum_search_keeps_keyword_in_query():
    session = FakeSession(get_responses=[FakeResponse(AUTHENTICATED_HOME)])
    client = zdsr_forum.ZdsrForumClient(session=session)
    client.authenticated = True
    client.search("电子书")
    assert session.gets[0][0].startswith("https://www.zd.hk/search?keyword=")


def test_specific_reply_uses_selected_floor_form_without_app_secret():
    reply_url = "https://www.zd.hk/post-post.htm?fid=1&tid=12&pid=99"
    form_html = '<form action="post-post-fid-1-tid-12-pid-99.htm" method="post"><textarea name="message"></textarea></form>'
    session = FakeSession(
        get_responses=[FakeResponse(form_html, reply_url), FakeResponse(
            '<a href="/user-logout.htm">退出</a><div id="body"><div class="post">'
            '<div class="post-meta">2楼 作者</div><div class="message">测试内容</div></div></div>',
            "https://www.zd.hk/thread/12")],
        post_response=FakeResponse('<title>主题</title>', "https://www.zd.hk/thread/12"),
    )
    client = zdsr_forum.ZdsrForumClient(session=session)
    client.authenticated = True
    client.reply_to_post(reply_url, "测试内容")
    assert session.posts == [
        ("https://www.zd.hk/post-post-fid-1-tid-12-pid-99.htm",
         {"data": {"message": "测试内容"}, "timeout": zdsr_forum.REQUEST_TIMEOUT})
    ]


def test_reply_accepts_post_endpoint_response_after_new_floor_appears_on_last_page():
    reply_url = "https://www.zd.hk/post-post.htm?fid=2&tid=12&pid=0"
    form = ('<form action="post-post-fid-2-tid-12-pid-0.htm" method="post">'
            '<textarea name="message"></textarea></form>')
    first = ('<a href="/user-logout.htm">退出</a><div id="body">'
             '<a href="/thread/12?page=2">2</a></div>')
    last = ('<a href="/user-logout.htm">退出</a><div id="body"><div class="post">'
            '<div class="post-meta">30楼 新气象</div>'
            '<div class="message">刚发出的回复</div></div></div>')
    session = FakeSession(
        get_responses=[FakeResponse(form, reply_url),
                       FakeResponse(first, "https://www.zd.hk/thread/12"),
                       FakeResponse(last, "https://www.zd.hk/thread/12?page=2")],
        post_response=FakeResponse("提交完成", "https://www.zd.hk/post-post-fid-2-tid-12-pid-0.htm"),
    )
    client = zdsr_forum.ZdsrForumClient(session=session)
    client.authenticated = True
    page = client.reply_to_post(reply_url, "刚发出的回复")
    assert page.url.endswith("page=2")
    assert page.posts[0].text == "刚发出的回复"


def test_reply_reports_unconfirmed_post_without_retrying_submission():
    reply_url = "https://www.zd.hk/post-post.htm?fid=2&tid=12&pid=0"
    form = ('<form action="post-post-fid-2-tid-12-pid-0.htm" method="post">'
            '<textarea name="message"></textarea></form>')
    session = FakeSession(
        get_responses=[FakeResponse(form, reply_url), FakeResponse(
            '<a href="/user-logout.htm">退出</a><div id="body">没有新楼层</div>',
            "https://www.zd.hk/thread/12")],
        post_response=FakeResponse("失败", "https://www.zd.hk/post-post-fid-2-tid-12-pid-0.htm"),
    )
    client = zdsr_forum.ZdsrForumClient(session=session)
    client.authenticated = True
    with pytest.raises(zdsr_forum.ForumError, match="未显示新回复"):
        client.reply_to_post(reply_url, "刚发出的回复")
    assert len(session.posts) == 1


def test_specific_reply_rejects_mismatched_form_action():
    reply_url = "https://www.zd.hk/post-post.htm?fid=1&tid=12&pid=99"
    session = FakeSession(get_responses=[FakeResponse(
        '<form action="post-post-fid-1-tid-12-pid-100.htm" method="post">'
        '<textarea name="message"></textarea></form>', reply_url,
    )])
    client = zdsr_forum.ZdsrForumClient(session=session)
    client.authenticated = True
    with pytest.raises(zdsr_forum.ForumError, match="不一致"):
        client.reply_to_post(reply_url, "测试内容")
    assert session.posts == []


def test_new_thread_uses_selected_board_category_and_live_form():
    board_url = "https://www.zd.hk/forum/6"
    form_url = "https://www.zd.hk/post-thread.htm?fid=6"
    session = FakeSession(
        get_responses=[
            FakeResponse('<a href="/post-thread.htm?fid=6">发新帖</a>', board_url),
            FakeResponse('<form action="post-thread.htm" method="post">'
                         '<input name="subject"><input name="fid" value="6">'
                         '<select name="typeid1"><option value="0">分类</option>'
                         '<option value="2">品味生活</option></select>'
                         '<textarea name="message"></textarea></form>', form_url),
        ],
        post_response=FakeResponse('<title>新主题</title>', "https://www.zd.hk/thread/123"),
    )
    client = zdsr_forum.ZdsrForumClient(session=session)
    client.authenticated = True
    page = client.create_thread(board_url, " 求助 ", " 内容 ", "2")
    assert page.url == "https://www.zd.hk/thread/123"
    assert session.posts[0][1]["data"] == {
        "subject": "求助", "message": "内容", "fid": "6", "typeid1": "2",
    }


def test_new_thread_rejects_wrong_board_form_without_posting():
    board_url = "https://www.zd.hk/forum/6"
    session = FakeSession(get_responses=[
        FakeResponse('<a href="/post-thread.htm?fid=6">发新帖</a>', board_url),
        FakeResponse('<form action="post-thread.htm" method="post">'
                     '<input name="subject"><input name="fid" value="7">'
                     '<textarea name="message"></textarea></form>',
                     "https://www.zd.hk/post-thread.htm?fid=6"),
    ])
    client = zdsr_forum.ZdsrForumClient(session=session)
    client.authenticated = True
    with pytest.raises(zdsr_forum.ForumError, match="不一致"):
        client.create_thread(board_url, "标题", "正文")
    assert session.posts == []


def test_embedded_audio_is_first_post_link_and_plain_links_remain_web():
    html = ('<div id="body"><div class="post"><div class="post-meta">楼主</div>'
            '<div class="message">正文<a href="https://example.org/page">网页</a>'
            '<audio controls src="https://audio.example.org/song.mp3"></audio>'
            '</div></div></div>')
    page = zdsr_forum.ZdsrForumClient.parse_page(
        FakeResponse(html, "https://www.zd.hk/thread/42")
    )
    assert [(link.label, link.kind) for link in page.posts[0].links] == [
        ("播放本楼音乐", "audio"), ("网页", "web"),
    ]


def test_post_has_direct_browser_anchor_for_its_floor():
    html = ("<div id='body'><div class='post'>"
            "<div class='post-meta' id='post_meta_2902685'>1楼 楼主</div>"
            "<div class='message' id='message_2902685'>正文</div></div></div>")
    page = zdsr_forum.ZdsrForumClient.parse_page(
        FakeResponse(html, "https://www.zd.hk/thread/186095?page=2")
    )
    assert page.posts[0].web_url == "https://www.zd.hk/thread/186095?page=2#post_meta_2902685"


def test_fetch_all_thread_posts_combines_pages_without_pagination_controls():
    base = "https://www.zd.hk/thread/42"

    def thread_html(*floors, page_links=""):
        posts = "".join(
            f'<div class="post"><div class="post-meta" id="post_meta_{number}">'
            f'{number}楼 作者{number}</div><div class="message">第{number}楼正文</div></div>'
            for number in floors
        )
        return '<a href="/user-logout.htm">退出</a><div id="body">' + posts + page_links + '</div>'

    session = FakeSession(get_responses=[
        FakeResponse(thread_html(1, 2, page_links='<a href="?page=2">下一页</a>'
                            '<a href="?page=3">到尾页</a>'), base),
        FakeResponse(thread_html(2, 3, 4), base + "?page=2"),
        FakeResponse(thread_html(5), base + "?page=3"),
    ])
    client = zdsr_forum.ZdsrForumClient(session=session)
    client.authenticated = True
    progress = []

    page = client.fetch_all_thread_posts(base + "?page=2", lambda current, total: progress.append((current, total)))

    assert [post.heading for post in page.posts] == [f"{number}楼 作者{number}" for number in range(1, 6)]
    assert page.links == ()
    assert page.url == base
    assert [url for url, _ in session.gets] == [base, base + "?page=2", base + "?page=3"]
    assert progress == [(1, 3), (2, 3), (3, 3)]


def test_all_thread_posts_request_uses_background_loader(monkeypatch):
    forum = zdsr_forum.ZdsrForumDialog
    dialog = Mock(_page=None, _menu_kind=None)
    dialog._next_operation.return_value = 1
    dialog.link_list.HasFocus.return_value = False
    focus_order = []
    dialog.status.SetFocusFromKbd.side_effect = lambda: focus_order.append("status")
    dialog._set_busy.side_effect = lambda *args, **kwargs: focus_order.append("busy")
    dialog.client.fetch_all_thread_posts.return_value = zdsr_forum.ForumPage(
        "主题", "", "https://www.zd.hk/thread/42", (),
    )
    monkeypatch.setattr(zdsr_forum.config, "conf", {
        "zdsr_forum": {"show_all_thread_posts": True},
    })
    thread = Mock()
    monkeypatch.setattr(zdsr_forum.threading, "Thread", thread)
    monkeypatch.setattr(wx, "CallAfter", lambda callback, *args: callback(*args))

    forum._load_page(dialog, "https://www.zd.hk/thread/42", add_history=True)

    assert dialog._loading_all_pages is True
    assert focus_order[:2] == ["status", "busy"]
    assert dialog._set_busy.call_args.args[1] == "正在读取主题全部楼层..."
    thread.call_args.kwargs["target"]()
    dialog.client.fetch_all_thread_posts.assert_called_once()
    dialog.client.fetch.assert_not_called()
    dialog._finish_page.assert_called_once()


def test_all_thread_posts_toggle_keeps_selected_floor_when_switching_modes(monkeypatch):
    base = "https://www.zd.hk/thread/42"
    selected_url = base + "?page=2#post_meta_21"
    page = zdsr_forum.ForumPage("主题", "", base, (), (
        zdsr_forum.ForumPost("1楼 作者", "正文", (), web_url=base + "#post_meta_1"),
        zdsr_forum.ForumPost("21楼 作者", "正文", (), web_url=selected_url),
    ))
    setting = {"show_all_thread_posts": False}
    monkeypatch.setattr(zdsr_forum.config, "conf", {"zdsr_forum": setting})
    monkeypatch.setattr(zdsr_forum.config, "save", Mock())
    dialog = SimpleNamespace(
        _page=page, link_list=SimpleNamespace(GetSelection=lambda: 1),
        _load_page=Mock(),
    )

    zdsr_forum.ZdsrForumDialog._toggle_show_all_thread_posts(dialog)
    assert setting["show_all_thread_posts"] is True
    dialog._load_page.assert_called_with(base, add_history=False, focus_post_url=selected_url)

    zdsr_forum.ZdsrForumDialog._toggle_show_all_thread_posts(dialog)
    assert setting["show_all_thread_posts"] is False
    dialog._load_page.assert_called_with(base + "?page=2", add_history=False, focus_post_url=selected_url)


def test_all_thread_posts_finish_restores_selected_floor():
    base = "https://www.zd.hk/thread/42"
    selected_url = base + "?page=2#post_meta_21"
    page = zdsr_forum.ForumPage("主题", "", base, (), (
        zdsr_forum.ForumPost("1楼 作者", "正文", (), web_url=base + "#post_meta_1"),
        zdsr_forum.ForumPost("21楼 作者", "正文", (), web_url=selected_url),
    ))
    dialog = Mock(_history=[], _visited_pages={})
    dialog._is_current.return_value = True

    zdsr_forum.ZdsrForumDialog._finish_page(dialog, 1, page, None, focus_post_url=selected_url)

    assert dialog._loading_all_pages is False
    assert dialog._show_page.call_args.kwargs["selection"] == 1
    assert dialog._show_page.call_args.args[0].links == ()


def test_back_during_all_page_loading_returns_to_current_page():
    dialog = SimpleNamespace(
        _loading_all_pages=True, _next_operation=Mock(), _set_busy=Mock(),
        _focus_page_content=Mock(), _reading_full_post=False, _history=[("board", None, 0)],
    )

    zdsr_forum.ZdsrForumDialog._on_back(dialog, None)

    assert dialog._loading_all_pages is False
    dialog._next_operation.assert_called_once()
    dialog._set_busy.assert_called_once_with(False, "已返回当前页面。")
    dialog._focus_page_content.assert_called_once()
    assert len(dialog._history) == 1


def test_floor_context_menu_opens_selected_floor_in_default_browser(monkeypatch):
    labels = []
    handlers = {}

    class Menu:
        def Append(self, _id, label):
            labels.append(label)
            return label

        def AppendSeparator(self):
            labels.append("separator")

        def Bind(self, _event, handler, item):
            handlers[item] = handler

        def Destroy(self):
            pass

    monkeypatch.setattr(wx, "Menu", Menu)
    browser = Mock()
    monkeypatch.setattr(wx, "LaunchDefaultBrowser", browser)
    url = "https://www.zd.hk/thread/186095#post_meta_2902685"
    page = zdsr_forum.ForumPage("主题", "", "https://www.zd.hk/thread/186095", (), (
        zdsr_forum.ForumPost("1楼 聊哥邱秋", "正文", (), web_url=url),
    ))
    dialog = SimpleNamespace(
        _loading_from_list=False, _page=page, _favorites=[],
        link_list=SimpleNamespace(GetSelection=lambda: 0, PopupMenu=lambda menu: None),
        _open_selected_post_in_browser=None, _copy_text=Mock(),
        _on_reply_to_thread=Mock(), _toggle_favorite=Mock(),
    )
    dialog._open_selected_post_in_browser = lambda event: (
        zdsr_forum.ZdsrForumDialog._open_selected_post_in_browser(dialog, event)
    )
    zdsr_forum.ZdsrForumDialog._on_list_context_menu(dialog, None)

    assert labels[0] == "用默认浏览器打开网页"
    assert "打开所选内容\tEnter" not in labels
    assert "复制标题" not in labels
    assert "复制内容" in labels and "复制网址" in labels
    handlers["用默认浏览器打开网页"](None)
    browser.assert_called_once_with(url)


class FakeAudioResponse:
    def __init__(self, url, status=200, content_type="audio/mpeg", body=b"ID3audio"):
        self.url = url
        self.status_code = status
        self.headers = {"Content-Type": content_type}
        self.body = body

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"HTTP {self.status_code}")

    def iter_content(self, _size):
        yield self.body


def test_http_audio_embedded_in_post_downloads_for_shared_player(tmp_path, monkeypatch):
    monkeypatch.setattr(zdsr_forum.tempfile, "gettempdir", lambda: str(tmp_path))
    url = "http://car-er.kuwo.cn/temporary/track.mp3"
    html = ("<div id='body'><div class='post'><div class='message'>"
            f"<audio controls src='{url}'></audio></div></div></div>")
    page = zdsr_forum.ZdsrForumClient.parse_page(
        FakeResponse(html, "https://www.zd.hk/thread/186095")
    )
    audio = page.posts[0].links[0]
    assert audio.kind == "audio" and audio.url == url
    session = FakeSession(get_responses=[FakeAudioResponse(url)])
    client = zdsr_forum.ZdsrForumClient(session=session)

    path = client.download_post_audio(audio.url, page.url)

    assert path.read_bytes() == b"ID3audio"
    assert session.gets[0][0] == url
    assert session.gets[0][1]["headers"]["Referer"] == page.url


def test_expired_forum_audio_reports_source_link_instead_of_https_error(tmp_path, monkeypatch):
    monkeypatch.setattr(zdsr_forum.tempfile, "gettempdir", lambda: str(tmp_path))
    url = "http://car-er.kuwo.cn/temporary/track.mp3"
    client = zdsr_forum.ZdsrForumClient(
        session=FakeSession(get_responses=[FakeAudioResponse(url, status=410)])
    )
    with pytest.raises(zdsr_forum.ForumError, match="音乐链接已失效（HTTP 410）"):
        client.download_post_audio(url)
    assert not list(tmp_path.rglob("*.part"))


def test_forum_audio_still_rejects_non_web_and_non_audio_responses(tmp_path, monkeypatch):
    monkeypatch.setattr(zdsr_forum.tempfile, "gettempdir", lambda: str(tmp_path))
    url = "http://audio.example.org/track.mp3"
    session = FakeSession(get_responses=[FakeAudioResponse(url, content_type="text/html")])
    client = zdsr_forum.ZdsrForumClient(session=session)
    with pytest.raises(zdsr_forum.ForumError, match="不是音频文件"):
        client.download_post_audio(url)
    with pytest.raises(zdsr_forum.ForumError, match="HTTP 或 HTTPS"):
        client.download_post_audio("file:///tmp/track.mp3")


@pytest.mark.parametrize("answer,should_play", [(wx.ID_YES, True), (wx.ID_NO, False)])
def test_open_thread_offers_embedded_music_and_respects_answer(monkeypatch, answer, should_play):
    url = "https://audio.example.org/song.mp3"
    page = zdsr_forum.ForumPage("主题", "", "https://www.zd.hk/thread/42", (), (
        zdsr_forum.ForumPost("楼主", "正文", (
            zdsr_forum.ForumLink("音乐", url, "audio"),
            zdsr_forum.ForumLink("网页", "https://example.org/page"),
        )),
        zdsr_forum.ForumPost("二楼", "正文", (
            zdsr_forum.ForumLink("同一首音乐", url, "audio"),
        )),
    ))
    prompt = Mock()
    prompt.ShowModal.return_value = answer
    factory = Mock(return_value=prompt)
    monkeypatch.setattr(wx, "MessageDialog", factory)
    player = Mock()
    dialog = SimpleNamespace(_play_post_audio=player)

    zdsr_forum.ZdsrForumDialog._offer_post_audio(dialog, page)

    assert "帖子内含有1首音乐，是否播放？" in factory.call_args.args
    prompt.SetYesNoLabels.assert_called_once_with("是(&Y)", "否(&N)")
    prompt.Destroy.assert_called_once()
    if should_play:
        player.assert_called_once_with(url)
    else:
        player.assert_not_called()


def test_enter_in_post_body_plays_audio_before_opening_web(monkeypatch):
    dialog = SimpleNamespace(
        _page=zdsr_forum.ForumPage("主题", "", "https://www.zd.hk/thread/42", (), (
            zdsr_forum.ForumPost("楼主", "正文", (
                zdsr_forum.ForumLink("网页", "https://example.org/page"),
                zdsr_forum.ForumLink("音乐", "https://audio.example.org/song.mp3", "audio"),
            )),
        )),
        link_list=SimpleNamespace(GetSelection=lambda: 0),
        _play_post_audio=Mock(), status=SimpleNamespace(SetLabel=Mock()),
    )
    browser = Mock()
    monkeypatch.setattr(wx, "LaunchDefaultBrowser", browser)
    zdsr_forum.ZdsrForumDialog._open_post_content(dialog)
    dialog._play_post_audio.assert_called_once_with("https://audio.example.org/song.mp3")
    browser.assert_not_called()


def test_enter_in_post_body_opens_plain_link_in_default_browser(monkeypatch):
    dialog = SimpleNamespace(
        _page=zdsr_forum.ForumPage("主题", "", "https://www.zd.hk/thread/42", (), (
            zdsr_forum.ForumPost("楼主", "正文", (
                zdsr_forum.ForumLink("网页", "https://example.org/page"),
            )),
        )),
        link_list=SimpleNamespace(GetSelection=lambda: 0),
        _play_post_audio=Mock(), status=SimpleNamespace(SetLabel=Mock()),
    )
    browser = Mock()
    monkeypatch.setattr(wx, "LaunchDefaultBrowser", browser)
    zdsr_forum.ZdsrForumDialog._open_post_content(dialog)
    browser.assert_called_once_with("https://example.org/page")


def test_edit_post_checks_own_edit_form_before_submission():
    edit_url = "https://www.zd.hk/post-update.htm?fid=6&pid=99"
    form = ('<form action="post-update-fid-6-pid-99.htm" method="post">'
            '<input name="subject" value="旧标题"><textarea name="message">旧正文</textarea></form>')
    session = FakeSession(
        get_responses=[FakeResponse(form, edit_url)],
        post_response=FakeResponse('<title>新标题</title>', "https://www.zd.hk/thread/42"),
    )
    client = zdsr_forum.ZdsrForumClient(session=session)
    client.authenticated = True
    client.edit_post(edit_url, "新标题", "新正文")
    assert session.posts[0][1]["data"] == {"subject": "新标题", "message": "新正文"}


def test_check_in_matches_live_attendance_request():
    session = FakeSession(get_responses=[
        FakeResponse('<form method="post" action="attendance-post-uid-12-version-2.0.htm"></form>',
                     "https://www.zd.hk/attendance.htm"),
        FakeResponse('{"code":0,"data":{"basic_credits":5}}'),
    ])
    client = zdsr_forum.ZdsrForumClient(session=session)
    client.authenticated = True
    assert client.check_in() == "签到成功。"
    assert session.posts == []
    assert session.gets[1][0].endswith("attendance-post-uid-12-version-2.0.htm?format=json")
    assert session.gets[1][1]["headers"] == {"X-Requested-With": "XMLHttpRequest"}


def test_check_in_reports_already_signed_without_failure():
    session = FakeSession(get_responses=[
        FakeResponse('<form method="post" action="attendance-post-uid-12-version-2.0.htm"></form>',
                     "https://www.zd.hk/attendance.htm"),
        FakeResponse('{"code":1,"msg":"今天已经签到"}'),
    ])
    client = zdsr_forum.ZdsrForumClient(session=session)
    client.authenticated = True
    assert client.check_in() == "今天已签到。"


def test_follow_user_accepts_only_official_follow_route():
    session = FakeSession(get_responses=[FakeResponse('{"status":1}')])
    client = zdsr_forum.ZdsrForumClient(session=session)
    client.authenticated = True
    assert client.follow_user("https://www.zd.hk/follow-create-uid-12-ajax-1.htm") == "已关注该用户。"
    with pytest.raises(zdsr_forum.ForumError, match="无效"):
        client.follow_user("https://example.org/follow-create-uid-12-ajax-1.htm")


def test_personal_center_lists_own_topics_before_other_links():
    page = zdsr_forum.ForumPage("个人中心", "", "https://www.zd.hk/my.htm", (
        zdsr_forum.ForumLink("我的粉丝", "https://www.zd.hk/fans.htm"),
        zdsr_forum.ForumLink("我参与的主题", "https://www.zd.hk/my-post.htm"),
        zdsr_forum.ForumLink("我发表的主题", "https://www.zd.hk/my-thread.htm"),
    ))
    menu = zdsr_forum.make_personal_menu(page)
    assert [item.label for item in menu.links[:2]] == ["我发表的主题", "我参与的主题"]
    assert menu.links[0].url.endswith("my-thread.htm")


def test_dialog_enter_opens_focused_list_before_default_button(monkeypatch):
    dialog = SimpleNamespace(
        _loading_from_list=False,
        link_list=object(),
        browser_panel=SimpleNamespace(IsShown=lambda: False),
        _on_open_link=Mock(),
    )
    monkeypatch.setattr(wx.Window, "FindFocus", lambda: dialog.link_list)
    event = Mock()
    event.GetKeyCode.return_value = wx.WXK_RETURN
    event.HasAnyModifiers.return_value = False
    event.GetModifiers.return_value = 0
    zdsr_forum.ZdsrForumDialog._on_dialog_key(dialog, event)
    dialog._on_open_link.assert_called_once_with(event)
    event.Skip.assert_not_called()


def test_login_focuses_status_before_disabling_login_controls(monkeypatch):
    order = []
    status = Mock()
    status.SetFocusFromKbd.side_effect = lambda: order.append("status focus")
    dialog = SimpleNamespace(
        username=SimpleNamespace(GetValue=lambda: "member"),
        password=SimpleNamespace(GetValue=lambda: "saved password"),
        remember=SimpleNamespace(GetValue=lambda: True),
        status=status, _next_operation=lambda: 1,
        _set_busy=lambda busy, message: order.append("disable controls"),
    )
    worker = Mock()
    monkeypatch.setattr(zdsr_forum.threading, "Thread", worker)

    zdsr_forum.ZdsrForumDialog._start_login(dialog, True)

    assert order == ["status focus", "disable controls"]
    worker.assert_called_once()


def test_saved_login_marks_forum_for_immediate_status_focus(monkeypatch):
    monkeypatch.setattr(zdsr_forum, "load_saved_credentials", lambda: ("member", "saved password"))
    queued = []
    monkeypatch.setattr(wx, "CallAfter", lambda callback, *args: queued.append((callback, args)))
    dialog = SimpleNamespace(
        username=Mock(), password=Mock(), remember=Mock(), status=Mock(),
        _auto_login_pending=False, _start_login=Mock(),
    )

    zdsr_forum.ZdsrForumDialog._load_saved_login(dialog)

    assert dialog._auto_login_pending is True
    assert queued == [(dialog._start_login, (True,))]


def test_control_return_opens_specific_reply_for_selected_floor(monkeypatch):
    floor_list = SimpleNamespace(GetSelection=lambda: 1)
    dialog = SimpleNamespace(
        _loading_from_list=False,
        link_list=floor_list, page_text=object(),
        browser_panel=SimpleNamespace(IsShown=lambda: True),
        _page=SimpleNamespace(posts=(object(), object())),
        _reading_full_post=False,
        _on_reply_to_selected_post=Mock(),
    )
    monkeypatch.setattr(wx.Window, "FindFocus", lambda: floor_list)
    event = Mock()
    event.GetKeyCode.return_value = wx.WXK_RETURN
    event.GetModifiers.return_value = wx.MOD_CONTROL
    zdsr_forum.ZdsrForumDialog._on_dialog_key(dialog, event)
    dialog._on_reply_to_selected_post.assert_called_once_with(event)
    event.Skip.assert_not_called()


def test_thread_opens_floor_list_then_full_post_then_returns_to_same_floor(monkeypatch):
    monkeypatch.setattr(zdsr_forum.config, "conf", {"zdsr_forum": {
        "show_floor_labels": True,
        "list_author_and_content_only": False,
        "read_posts_without_quotes": False,
    }})
    class Control:
        def __init__(self):
            self.visible = True
            self.items = []
            self.selection = wx.NOT_FOUND
            self.value = ""
            self.focused = False

        def SetLabel(self, value): self.value = value
        def SetValue(self, value): self.value = value
        def SetName(self, value): self.name = value
        def SetInsertionPoint(self, value): pass
        def Set(self, values): self.items = list(values)
        def Clear(self): self.items = []
        def Show(self, shown=True): self.visible = shown
        def Hide(self): self.visible = False
        def SetSelection(self, value): self.selection = value
        def GetSelection(self): return self.selection
        def GetCount(self): return len(self.items)
        def SetFocus(self): self.focused = True
        def HasFocus(self): return self.focused
        def IsEnabled(self): return True
        def Enable(self, enabled): pass
        def Layout(self): self.layouts = getattr(self, "layouts", 0) + 1

    dialog = SimpleNamespace(
        page_title=Control(), menu_button=Control(), post_link_list=Control(),
        page_text=Control(), link_list=Control(), back_button=Control(),
        browser_panel=Control(), _content_panel=Control(), status=Control(),
        _post_view_mode="classic", _loading_from_list=False,
        _history=[("board", None, 2)], Layout=Mock(),
    )
    dialog._show_selected_post = lambda: zdsr_forum.ZdsrForumDialog._show_selected_post(dialog)
    dialog._return_to_post_list = lambda: zdsr_forum.ZdsrForumDialog._return_to_post_list(dialog)
    post1 = zdsr_forum.ForumPost("楼主", "第一楼完整内容。" * 30, ())
    post2 = zdsr_forum.ForumPost("二楼", "第二楼完整内容。" * 30, ())
    page = zdsr_forum.ForumPage("主题", "页面全文", "https://www.zd.hk/thread-42.htm", (), (post1, post2))

    zdsr_forum.ZdsrForumDialog._show_page(dialog, page)
    assert dialog.link_list.visible and not dialog.page_text.visible
    assert dialog.page_text.value == ""
    assert len(dialog.link_list.items) == 3
    assert "第一楼完整内容" in dialog.link_list.items[0]
    assert dialog.link_list.focused
    assert dialog.link_list.name == "帖子"
    assert dialog.link_list.items[0].startswith("1楼楼主：")
    assert dialog.link_list.items[-1] == "回复帖子"
    dialog.Layout.assert_called_once_with()
    assert dialog._content_panel.layouts == 1

    dialog.link_list.SetSelection(1)
    zdsr_forum.ZdsrForumDialog._on_open_link(dialog, None)
    assert dialog._reading_full_post
    assert dialog.page_text.visible and not dialog.link_list.visible
    assert post2.text in dialog.page_text.value
    assert dialog.page_text.focused

    zdsr_forum.ZdsrForumDialog._on_back(dialog, None)
    assert dialog.link_list.visible and not dialog.page_text.visible
    assert dialog.link_list.GetSelection() == 1
    assert len(dialog._history) == 1


def test_topic_list_does_not_expose_duplicate_site_text_with_page_numbers():
    page = zdsr_forum.ForumPage(
        "使用交流", "主题一\n6\n推广\n3", "https://www.zd.hk/forum/2",
        (zdsr_forum.ForumLink("主题一", "https://www.zd.hk/thread/184577",
                              list_label="主题一，点击588，回复21"),),
    )
    shown = {}

    class Text:
        def Show(self, value=True): shown["visible"] = value
        def SetName(self, value): pass
        def SetValue(self, value): shown["value"] = value
        def SetInsertionPoint(self, value): pass

    class List:
        def Show(self, value=True): pass
        def HasFocus(self): return False
        def IsEnabled(self): return True
        def SetName(self, value): pass
        def Set(self, values): shown["items"] = values
        def GetCount(self): return len(shown["items"])
        def SetSelection(self, value): pass
        def SetFocus(self): pass

    dialog = SimpleNamespace(
        page_title=SimpleNamespace(SetLabel=lambda value: None),
        menu_button=SimpleNamespace(SetLabel=lambda value: None),
        post_link_list=SimpleNamespace(Clear=lambda: None, Hide=lambda: None),
        page_text=Text(), link_list=List(),
        back_button=SimpleNamespace(Enable=lambda value: None),
        browser_panel=SimpleNamespace(Layout=lambda: None),
        _content_panel=SimpleNamespace(Layout=lambda: None),
        Layout=lambda: None, _post_view_mode="classic", _history=[],
    )

    zdsr_forum.ZdsrForumDialog._show_page(dialog, page)

    assert shown["visible"] is False
    assert shown["value"] == ""
    assert shown["items"] == ["主题一，点击588，回复21"]


def test_open_topic_keeps_list_focus_during_fetch_and_selects_first_floor(monkeypatch):
    monkeypatch.setattr(zdsr_forum.config, "conf", {"zdsr_forum": {
        "show_all_thread_posts": False,
        "show_floor_labels": True,
        "list_author_and_content_only": False,
        "read_posts_without_quotes": False,
    }})
    forum = zdsr_forum.ZdsrForumDialog
    url = "https://www.zd.hk/thread/42"
    board = zdsr_forum.ForumPage("最新主题", "", "https://www.zd.hk/forum/2",
                                (zdsr_forum.ForumLink("主题", url),))
    thread = zdsr_forum.ForumPage("主题", "", url, (), (zdsr_forum.ForumPost("作者", "正文", ()),))
    dialog = Mock(_page=board, _menu_kind=None, _history=[], _visited_pages={}, _post_view_mode="classic")
    dialog.link_list.HasFocus.return_value = True
    dialog.link_list.GetSelection.return_value = 0
    dialog.link_list.GetCount.return_value = 2
    dialog.client.fetch.return_value = thread
    dialog._is_current.return_value = True
    for name in ("_set_busy", "_show_page", "_focus_page_content", "_finish_page"):
        setattr(dialog, name, getattr(forum, name).__get__(dialog))
    worker = Mock()
    monkeypatch.setattr(zdsr_forum.threading, "Thread", worker)
    monkeypatch.setattr(wx, "CallAfter", lambda callback, *args: callback(*args))

    forum._load_page(dialog, url, add_history=True)
    assert dialog._loading_from_list
    dialog.link_list.Enable.assert_not_called()
    forum._on_open_link(dialog, None)
    dialog._load_page.assert_not_called()
    event = Mock()
    event.GetKeyCode.return_value = wx.WXK_RETURN
    event.GetModifiers.return_value = wx.MOD_CONTROL
    forum._on_dialog_key(dialog, event)
    dialog._on_reply_to_selected_post.assert_not_called()
    worker.call_args.kwargs["target"]()

    assert not dialog._loading_from_list
    dialog.link_list.Enable.assert_called_once_with(True)
    dialog.link_list.SetFocus.assert_not_called()
    dialog.link_list.SetSelection.assert_called_once_with(0)
    assert "正文" in dialog.link_list.Set.call_args.args[0][0]
    assert dialog._history == [(board, None, 0)]


def test_menu_opens_in_app_forum_dialog(monkeypatch):
    calls = []

    class FakeDialog:
        def __init__(self, parent):
            calls.append(("create", parent))

        def Show(self):
            calls.append(("show", None))

        def Raise(self):
            calls.append(("raise", None))

    monkeypatch.setattr(zdsr_forum, "ZdsrForumDialog", FakeDialog)
    view = SimpleNamespace(notify_user=Mock())
    handler = SimpleNamespace(view=view)

    FileMenu.onOpenZdsrForum(handler, None)

    assert [name for name, value in calls] == ["create", "show", "raise"]
    view.notify_user.assert_not_called()


def test_forum_opens_without_private_manifest(monkeypatch):
    dialog = Mock()
    monkeypatch.setattr(zdsr_forum, "ZdsrForumDialog", Mock(return_value=dialog))
    view = SimpleNamespace(notify_user=Mock())

    assert not hasattr(zdsr_forum, "APP_CONFIG")
    assert zdsr_forum.open_forum(view) is True
    dialog.Show.assert_called_once_with()
    dialog.Raise.assert_called_once_with()
    view.notify_user.assert_not_called()


def test_forum_focuses_loading_status_immediately_after_show(monkeypatch):
    dialog = Mock(_auto_login_pending=True)
    monkeypatch.setattr(zdsr_forum, "ZdsrForumDialog", Mock(return_value=dialog))
    view = SimpleNamespace(_forum_window=None)

    assert zdsr_forum.open_forum(view) is True

    assert dialog.mock_calls[:3] == [
        call.Show(), call.Raise(), call.status.SetFocusFromKbd(),
    ]
