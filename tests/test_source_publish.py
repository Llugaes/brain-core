from __future__ import annotations

import hashlib
import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from source_publish import MAX_BYTES, parse_blog, parse_feed

HEX64_RE = re.compile(r"^[0-9a-f]{64}$")


class TestParseFeed(unittest.TestCase):
    BASE = "https://docs.example.com/feed.xml"

    def test_rss2_basic_normalization_cross_origin_and_dedup(self) -> None:
        xml = b"""<?xml version="1.0" encoding="UTF-8"?>
        <rss version="2.0" xmlns:content="http://purl.org/rss/1.0/modules/content/">
          <channel>
            <title>Docs</title>
            <lastBuildDate>Fri, 25 Dec 2026 00:00:00 GMT</lastBuildDate>
            <item>
              <title>Post 1</title>
              <link>HTTPS://Other.Example.ORG:443/posts/2026/../2026/a%2Db?utm_source=rss&amp;id=2&amp;UTM_MEDIUM=feed#top</link>
              <description>Summary A</description>
              <pubDate>Thu, 24 Dec 2026 10:00:00 GMT</pubDate>
            </item>
            <item>
              <title>Post 1</title>
              <link>https://other.example.org/posts/2026/a-b?id=2&amp;fbclid=xyz#comments</link>
              <description>Summary A</description>
              <pubDate>Thu, 24 Dec 2026 10:00:00 GMT</pubDate>
            </item>
            <item>
              <title>Relative Post</title>
              <link>/changelog/v2</link>
              <content:encoded><![CDATA[<p>Body &amp; <!DOCTYPE html> example</p>]]></content:encoded>
            </item>
          </channel>
        </rss>"""

        res = parse_feed(xml, self.BASE)
        self.assertEqual(
            set(res.keys()),
            {
                "https://other.example.org/posts/2026/a-b?id=2",
                "https://docs.example.com/changelog/v2",
            },
        )
        for digest in res.values():
            self.assertRegex(digest, HEX64_RE)

    def test_rss2_detects_title_body_and_date_changes_only(self) -> None:
        def make_feed(
            *,
            title: str = "Release 1",
            desc: str = "Body 1",
            encoded: str = "<p>Full 1</p>",
            pub: str = "Fri, 25 Dec 2026 01:00:00 GMT",
            last_build: str = "Fri, 25 Dec 2026 02:00:00 GMT",
            link: str = "https://docs.example.com/p1?utm_source=a#sec",
        ) -> bytes:
            return f"""<rss version="2.0" xmlns:content="http://purl.org/rss/1.0/modules/content/">
              <channel>
                <title>Docs</title>
                <lastBuildDate>{last_build}</lastBuildDate>
                <item>
                  <title>{title}</title>
                  <link>{link}</link>
                  <description>{desc}</description>
                  <content:encoded><![CDATA[{encoded}]]></content:encoded>
                  <pubDate>{pub}</pubDate>
                </item>
              </channel>
            </rss>""".encode()

        key = "https://docs.example.com/p1"
        base_digest = parse_feed(make_feed(), self.BASE)[key]

        # Stable against feed-level timestamp and tracking/fragment churn
        self.assertEqual(
            base_digest,
            parse_feed(
                make_feed(
                    last_build="Sat, 26 Dec 2026 09:00:00 GMT",
                    link="https://DOCS.EXAMPLE.COM:443/p1?utm_campaign=b#other",
                ),
                self.BASE,
            )[key],
        )

        # Detects title, description, content:encoded, and pubDate updates
        self.assertNotEqual(
            base_digest, parse_feed(make_feed(title="Release 1.1"), self.BASE)[key]
        )
        self.assertNotEqual(
            base_digest, parse_feed(make_feed(desc="Body 2"), self.BASE)[key]
        )
        self.assertNotEqual(
            base_digest, parse_feed(make_feed(encoded="<p>Full 2</p>"), self.BASE)[key]
        )
        self.assertNotEqual(
            base_digest,
            parse_feed(make_feed(pub="Fri, 25 Dec 2026 03:00:00 GMT"), self.BASE)[key],
        )

    def test_atom_link_selection_xml_base_and_xhtml_content(self) -> None:
        atom1 = b"""<?xml version="1.0" encoding="utf-8"?>
        <feed xmlns="http://www.w3.org/2005/Atom" xml:base="https://docs.example.com/v2/">
          <title>Docs Atom</title>
          <updated>2026-12-25T00:00:00Z</updated>
          <entry>
            <title>Guide</title>
            <link rel="enclosure" type="application/pdf" href="guide.pdf"/>
            <link rel="self" href="entries/1.xml"/>
            <link rel="alternate" type="text/html" href="http://docs.example.com/v2/guide"/>
            <link rel="alternate" type="text/html" href="guide?b=2&amp;a=1&amp;utm_term=x"/>
            <updated>2026-12-25T01:00:00Z</updated>
            <content type="xhtml"><div xmlns="http://www.w3.org/1999/xhtml"><p>Hello <b>v1</b></p></div></content>
          </entry>
          <entry>
            <title>Enclosure Only</title>
            <link rel="enclosure" type="audio/mpeg" href="https://docs.example.com/ep1.mp3"/>
            <updated>2026-12-25T01:00:00Z</updated>
          </entry>
        </feed>"""

        res1 = parse_feed(atom1, self.BASE)
        key = "https://docs.example.com/v2/guide?a=1&b=2"
        self.assertEqual(list(res1.keys()), [key])

        atom2 = atom1.replace(b"<b>v1</b>", b"<b>v2</b>")
        res2 = parse_feed(atom2, self.BASE)
        self.assertNotEqual(res1[key], res2[key])

        atom3 = atom1.replace(b"2026-12-25T01:00:00Z", b"2026-12-25T02:00:00Z")
        res3 = parse_feed(atom3, self.BASE)
        self.assertNotEqual(res1[key], res3[key])

        atom_ws = atom1.replace(
            b'<content type="xhtml"><div xmlns="http://www.w3.org/1999/xhtml"><p>Hello <b>v1</b></p></div></content>',
            b'<content type="xhtml">\n  <div xmlns="http://www.w3.org/1999/xhtml"><p>Hello <b>v1</b></p></div>\n</content>',
        )
        self.assertEqual(res1[key], parse_feed(atom_ws, self.BASE)[key])

    def test_feed_utf16_and_ipv6_host(self) -> None:
        xml = (
            '<?xml version="1.0" encoding="utf-16"?>'
            '<rss version="2.0"><channel><title>T</title>'
            "<item><title>IPv6</title><link>https://[2001:db8::1]:443/docs/p1</link></item>"
            "<item><title>BadBracket</title><link>https://[docs.example.com]/p2</link></item>"
            "<item><title>BadHost</title><link>https://bad!host/p3</link></item>"
            "</channel></rss>"
        ).encode("utf-16")
        res = parse_feed(xml, self.BASE)
        self.assertEqual(list(res.keys()), ["https://[2001:db8::1]/docs/p1"])

    def test_feed_filters_insecure_userinfo_and_non_permalink_guid(self) -> None:
        xml = b"""<rss version="2.0"><channel><title>T</title>
          <item><title>HTTP</title><link>http://docs.example.com/a</link></item>
          <item><title>Userinfo</title><link>https://user:pass@docs.example.com/b</link></item>
          <item><title>Spoof</title><link>https://docs.example.com@evil.com/c</link></item>
          <item><title>JS</title><link>javascript:alert(1)</link></item>
          <item><title>Backslash</title><link>https://docs.example.com\\evil.com/d</link></item>
          <item><title>Fragment</title><link>#only-frag</link></item>
          <item><title>NonPermaGuid</title><guid isPermaLink="false">https://docs.example.com/e</guid></item>
          <item><title>OpaqueGuid</title><guid>post-123</guid></item>
          <item><title>ValidGuid</title><guid>https://docs.example.com/valid-guid</guid></item>
        </channel></rss>"""

        res = parse_feed(xml, self.BASE)
        self.assertEqual(list(res.keys()), ["https://docs.example.com/valid-guid"])

    def test_feed_duplicate_url_different_content_is_order_independent(self) -> None:
        xml_ab = b"""<rss version="2.0"><channel><title>T</title>
          <item><title>A</title><link>https://docs.example.com/dup?utm_source=1</link></item>
          <item><title>B</title><link>https://docs.example.com/dup#h2</link></item>
        </channel></rss>"""
        xml_ba = b"""<rss version="2.0"><channel><title>T</title>
          <item><title>B</title><link>https://docs.example.com/dup#h2</link></item>
          <item><title>A</title><link>https://docs.example.com/dup?utm_source=1</link></item>
        </channel></rss>"""
        self.assertEqual(parse_feed(xml_ab, self.BASE), parse_feed(xml_ba, self.BASE))

    def test_feed_rejects_dtd_entities_malformed_empty_and_unsupported(self) -> None:
        bad_payloads = [
            b"",
            b"   \r\n\t ",
            b"<!DOCTYPE rss><rss version='2.0'><channel/></rss>",
            b"<!DOCTYPE rss [<!ENTITY xxe SYSTEM 'file:///etc/passwd'>]><rss version='2.0'><channel><item><title>&xxe;</title><link>https://docs.example.com/a</link></item></channel></rss>",
            b"<!DOCTYPE rss [<!ENTITY a 'aaaa'><!ENTITY b '&a;&a;'>]><rss version='2.0'><channel><item><title>&b;</title><link>https://docs.example.com/a</link></item></channel></rss>",
            "<?xml version='1.0' encoding='utf-16'?><!DOCTYPE rss><rss version='2.0'><channel/></rss>".encode(
                "utf-16"
            ),
            b"<rss version='2.0'><channel><item><title>Unclosed</channel></rss>",
            b"<rss version='2.0'><channel><item><title>&nbsp;</title></item></channel></rss>",
            b"<rss version='1.0'><channel/></rss>",
            b"<rss version='0.91'><channel/></rss>",
            b"<rss><channel/></rss>",
            b"<rss version='2.0'/>",
            b"<rss version='2.0'><channel/><channel/></rss>",
            b"<feed xmlns='http://purl.org/atom/ns#'><entry/></feed>",
            b"<feed><entry/></feed>",
            b"<rdf:RDF xmlns:rdf='http://www.w3.org/1999/02/22-rdf-syntax-ns#' xmlns='http://purl.org/rss/1.0/'/>",
            b"<!DOCTYPE html><html><body><a href='/blog/1'>1</a></body></html>",
            b'{"version": "https://jsonfeed.org/version/1.1", "items": []}',
            b"x" * (MAX_BYTES + 1),
        ]
        for payload in bad_payloads:
            with self.subTest(payload=payload[:60]), self.assertRaises(ValueError):
                parse_feed(payload, self.BASE)

    def test_feed_rejects_bad_base_url(self) -> None:
        valid_xml = b'<rss version="2.0"><channel><title>T</title></channel></rss>'
        for bad_url in [
            "",
            "http://docs.example.com/feed.xml",
            "/feed.xml",
            "https://user:pass@docs.example.com/feed.xml",
            "https://docs.example.com:0/feed.xml",
            "https://docs.example.com:99999/feed.xml",
            "https://docs.example.com/feed.xml ",
        ]:
            with self.subTest(bad_url=bad_url), self.assertRaises(ValueError):
                parse_feed(valid_xml, bad_url)


class TestParseBlog(unittest.TestCase):
    URL = "https://docs.example.com/blog/"
    PREFIX = "/blog/"

    def test_blog_extracts_articles_and_excludes_self_nav_cross_origin_attachments(
        self,
    ) -> None:
        html = b"""<!DOCTYPE html>
        <html>
          <body>
            <header>
              <a href="/blog/">Home</a>
              <a href="/blog/header-link">Header Link</a>
            </header>
            <nav>
              <a href="/blog/nav-item">Nav Item</a>
            </nav>
            <main>
              <article>
                <header><h2><a href="/blog/2026/release-v2?utm_source=web#intro">Release v2</a></h2></header>
                <a href="python-3.12-notes.html">Python 3.12</a>
                <a href="https://DOCS.EXAMPLE.COM:443/blog/2026/release-v2#dup">Dup</a>
                <a href="/blog/whitepaper.pdf">PDF</a>
                <a href="/blog/diagram.PNG">Image</a>
                <a href="/blog/archive.tar.gz">Archive</a>
                <a href="/blog/feed.xml">RSS</a>
                <a href="/blog/raw-spec" download>Download</a>
                <a href="/blog/doc-link" type="application/pdf">Typed PDF</a>
              </article>
              <a href="/blog/">Self trailing</a>
              <a href="/blog">Self bare</a>
              <a href="/blog/index.html">Self index</a>
              <a href="/blog/?sort=new">Self query</a>
              <a href="">Empty href</a>
              <a href="#top">Hash</a>
              <a href="/blog/page/2/">Page 2</a>
              <a href="/blog/page-3.html">Page 3</a>
              <a href="/blog/tags/python/">Tag</a>
              <a href="/blog/categories/news">Category</a>
              <a href="/blog/author/alice">Author</a>
              <a href="/blog/2026/">Year archive</a>
              <a href="/blog/2026/12/">Month archive</a>
              <a href="/blog/about">About</a>
              <a href="/blog/feed/atom/">Feed Atom</a>
              <a href="/blog/post-next" rel="next">Next</a>
              <a href="/blog/current-item" aria-current="page">Current</a>
              <a href="/blog/../secret-post">Traversal</a>
              <a href="/blog/%2e%2e/secret-post-2">Encoded traversal</a>
              <a href="/blogger/fake-prefix">Prefix spoof</a>
              <a href="https://other.example.com/blog/cross-origin">Cross origin</a>
              <a href="https://docs.example.com:8443/blog/other-port">Other port</a>
              <a href="http://docs.example.com/blog/insecure">HTTP</a>
              <a href="https://user@docs.example.com/blog/userinfo">Userinfo</a>
              <a href="https://[broken/blog/bad">Malformed IPv6</a>
              <div class="pagination"><a href="/blog/older-posts">Older</a></div>
              <template><a href="/blog/template-placeholder">Placeholder</a></template>
              <script>const html = '<a href="/blog/from-script">Script</a>';</script>
            </main>
            <footer><a href="/blog/footer-link">Footer</a></footer>
          </body>
        </html>"""

        res = parse_blog(html, self.URL, self.PREFIX)
        expected_urls = {
            "https://docs.example.com/blog/2026/release-v2",
            "https://docs.example.com/blog/python-3.12-notes.html",
        }
        self.assertEqual(set(res.keys()), expected_urls)
        for u, digest in res.items():
            self.assertEqual(digest, hashlib.sha256(u.encode("utf-8")).hexdigest())

    def test_blog_prefix_without_trailing_slash_and_root_prefix(self) -> None:
        html = b"""<!doctype html><html><body>
          <a href="/blog/post-1">P1</a>
          <a href="/blogger/post-2">P2</a>
          <a href="/blog">Self</a>
          <a href="/post-root">Root Post</a>
          <a href="/">Home</a>
          <a href="/about">About</a>
        </body></html>"""

        res_blog = parse_blog(html, "https://docs.example.com/blog", "/blog")
        self.assertEqual(
            list(res_blog.keys()), ["https://docs.example.com/blog/post-1"]
        )

        res_root = parse_blog(html, "https://docs.example.com/", "/")
        self.assertEqual(
            set(res_root.keys()),
            {
                "https://docs.example.com/blog/post-1",
                "https://docs.example.com/blogger/post-2",
                "https://docs.example.com/blog",
                "https://docs.example.com/post-root",
            },
        )

    def test_blog_respects_first_base_href_and_same_origin(self) -> None:
        html = b"""<!doctype html><html>
          <head>
            <base href="/docs/blog/">
            <base href="https://evil.example/docs/blog/">
          </head>
          <body><a href="entry-1">Entry 1</a></body>
        </html>"""
        res = parse_blog(html, "https://docs.example.com/index.html", "/docs/blog/")
        self.assertEqual(
            list(res.keys()), ["https://docs.example.com/docs/blog/entry-1"]
        )

    def test_blog_digest_invariant_to_text_and_layout_changes(self) -> None:
        html1 = b'<html><body><a href="/blog/p1?utm_source=a">Title A</a></body></html>'
        html2 = b'<html><body><main><article><a href="https://docs.example.com/blog/p1#x">Title B</a></article></main></body></html>'
        self.assertEqual(
            parse_blog(html1, self.URL, self.PREFIX),
            parse_blog(html2, self.URL, self.PREFIX),
        )

    def test_blog_rejects_bad_docs_and_bad_args(self) -> None:
        bad_docs = [
            b"",
            b"   \n\t ",
            b"<!DOCTYPE html>",
            b"<!-- only a comment -->",
            b"<html><body>\x80\x81</body></html>",
            b"\xff\xfe\x00\x00bad",
            b"plain text https://docs.example.com/blog/p1",
            b'{"html": "<a href=\'/blog/p1\'>P1</a>"}',
            b'<?xml version="1.0"?><rss version="2.0"><channel><item><link>https://docs.example.com/blog/p1</link></item></channel></rss>',
            b'<feed xmlns="http://www.w3.org/2005/Atom"><entry><link href="/blog/p1"/></entry></feed>',
            b'<svg xmlns="http://www.w3.org/2000/svg"><a href="/blog/p1">x</a></svg>',
            b'<!DOCTYPE html [<!ENTITY x "y">]><html><body><a href="/blog/p1">&x;</a></body></html>',
            b'<?xml version="1.0"?><!DOCTYPE html><html><body><a href="/blog/p1">1</a></body></html>',
            b'<html><body><a href="/blog/p1',
            b"<html><body><!-- unclosed comment",
            b'<html><body>\x00<a href="/blog/p1">1</a></body></html>',
            b"x" * (MAX_BYTES + 1),
        ]
        for doc in bad_docs:
            with self.subTest(doc=doc[:60]), self.assertRaises(ValueError):
                parse_blog(doc, self.URL, self.PREFIX)

        valid_html = (
            b'<!doctype html><html><body><a href="/blog/p1">P1</a></body></html>'
        )
        for bad_prefix in [
            "",
            "blog/",
            "//evil.com/blog/",
            "/blog?x=1",
            "/blog#h",
            "/blog/../a",
            "/blog/ ",
        ]:
            with self.subTest(bad_prefix=bad_prefix), self.assertRaises(ValueError):
                parse_blog(valid_html, self.URL, bad_prefix)


if __name__ == "__main__":
    unittest.main()
