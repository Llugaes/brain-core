"""Read public, explicitly selected sources. No ambient API tokens, proxies or redirects."""

import hashlib
import http.client
import ipaddress
import json
import re
import socket
import ssl
from urllib.parse import quote, urlsplit

LIMIT = 4 * 1024 * 1024


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def public_url(url):
    p = urlsplit(url)
    if (
        p.scheme != "https"
        or not p.hostname
        or p.username is not None
        or p.port not in (443, None)
        or not re.fullmatch("[a-z0-9.-]+", p.hostname)
        or p.fragment
        or "\\" in url
        or not url.isprintable()
    ):
        raise ValueError("public HTTPS required")
    return p


class RateLimited(OSError):
    """The public origin refused requests until its rate window resets."""


def download(url):
    p = public_url(url)
    addresses = socket.getaddrinfo(p.hostname, 443, type=socket.SOCK_STREAM)
    ips = [ipaddress.ip_address(a[4][0]) for a in addresses]
    if not ips or any(not ip.is_global or ip.is_multicast for ip in ips):
        raise ValueError("non-public host")
    # Pin the validated address for this connection, preserving hostname TLS checks.
    conn = http.client.HTTPSConnection(p.hostname, timeout=15)
    for ip in ips:
        try:
            conn.sock = socket.create_connection((str(ip), 443), timeout=8)
            break
        except OSError:
            if ip == ips[-1]:
                raise
    try:
        conn.sock = ssl.create_default_context().wrap_socket(
            conn.sock, server_hostname=p.hostname
        )
        conn.sock.settimeout(15)
        path = (p.path or "/") + ("?" + p.query if p.query else "")
        conn.request(
            "GET",
            path,
            headers={
                "User-Agent": "ExternalBrain-review/1.0",
                "Accept-Encoding": "identity",
            },
        )
        response = conn.getresponse()
        if response.status == 429 or (
            response.status == 403
            and (
                response.getheader("X-RateLimit-Remaining") == "0"
                or response.getheader("Retry-After")
            )
        ):
            raise RateLimited("defer to next check")
        if (
            response.status != 200
            or response.getheader("Content-Encoding", "identity") != "identity"
        ):
            raise ValueError(f"expected direct HTTP 200, got {response.status}")
        data = response.read(LIMIT + 1)
        if len(data) > LIMIT or (response.length is not None and response.length != 0):
            raise ValueError("incomplete or oversized response")
        return data
    finally:
        conn.close()


def github(config, previous, fetch):
    repo, branch = config["repo"], config["branch"]
    if not re.fullmatch(r"[\w-]+/[\w.-]+", repo, re.ASCII) or repo.split("/")[1] in (
        ".",
        "..",
    ):
        raise ValueError("owner/repo required")
    if not branch or any(x in ("", ".", "..") for x in branch.split("/")):
        raise ValueError("invalid branch")

    def api(path):
        return json.loads(fetch("https://api.github.com/repos/" + repo + "/" + path))

    ref = api("git/ref/heads/" + quote(branch, safe="/"))
    head = ref["object"]["sha"]
    if not re.fullmatch("[0-9a-f]{40}", head) or ref["ref"] != "refs/heads/" + branch:
        raise ValueError("ref changed")
    if previous == head:
        return head, None
    if previous:
        if not re.fullmatch("[0-9a-f]{40}", previous):
            raise ValueError("invalid previous revision")
        compare = api(f"compare/{previous}...{head}?per_page=1")
        if compare["merge_base_commit"]["sha"] != previous:
            raise ValueError("branch history changed")
    tree = api(f"git/trees/{head}?recursive=1")
    if tree["truncated"] is not False or not isinstance(tree["tree"], list):
        raise ValueError("partial tree")
    docs = {}
    for item in tree["tree"]:
        name = item["path"]
        if (
            item["type"] == "blob"
            and item["mode"] in ("100644", "100755")
            and name.lower().endswith((".md", ".mdx", ".markdown"))
        ):
            if (
                name in docs
                or not name.isprintable()
                or not re.fullmatch("[0-9a-f]{40}", item["sha"])
            ):
                raise ValueError("invalid document")
            docs[name] = item["sha"]
    return head, docs


def publication(config, fetch):
    from source_publish import parse_blog, parse_feed

    url = config["url"]
    origin = public_url(url)
    data = fetch(url)
    if config["kind"] == "blog":
        prefix = config["prefix"]
        if not prefix.startswith("/") or prefix.startswith("//"):
            raise ValueError("invalid article path")
        entries = parse_blog(data, url, prefix)
    else:
        entries = parse_feed(data, url)
    # Hosts from a feed are not grants to visit unrelated domains.
    allowed = {origin.hostname, *config.get("article_hosts", [])}
    selected = {}
    for link, digest in entries.items():
        target = public_url(link)
        if any(
            target.path.startswith(path) for path in config.get("exclude_prefixes", [])
        ):
            continue
        if target.hostname in allowed:
            selected[link] = digest
    if not selected:
        raise ValueError("empty or unsupported list")
    return fingerprint(selected), selected
