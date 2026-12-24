# -*- coding: utf-8 -*-
"""v5.2.9 增强版 修订 11（六审问题修复）定向回归测试。"""
import gzip
import inspect
import json
import os

import auth_profiles
import automation
import download_confirm
import postprocess
import proxy_transport
import safe_stream_gateway as sgw
import ssrf_guard
import uninstall_core
import vc_api
import vc_mcp


def test_ipv6_embedded_and_nat64_prefixes_blocked():
    for u in (
        "http://[64:ff9b::7f00:1]/",
        "http://[64:ff9b::a9fe:a9fe]/",
        "http://[::ffff:127.0.0.1]/",
        "http://[::127.0.0.1]/",
        "http://[64:ff9b:1::7f00:1]/",
    ):
        err, _info = ssrf_guard.validate_target(u, allow_private=False, strict_dns=True)
        assert err, u
    import ipaddress
    assert ssrf_guard._ip_blocked(ipaddress.ip_address("64:ff9b::127.0.0.1")) is True
    assert ssrf_guard._ip_blocked(ipaddress.ip_address("64:ff9b::808:808")) is False


def test_backslash_and_percent_authority_rejected():
    for u in (
        "http://example.com\\@127.0.0.1/",
        "http://127.0.0.1\\evil.com/",
        "http://exa mple.com/",
    ):
        assert ssrf_guard.url_error(u, allow_private=False, strict_dns=True) == "invalid url"
    assert ssrf_guard.url_error("http://example.com%2f@127.0.0.1/", allow_private=False, strict_dns=True)


def test_gateway_gzip_manifest_sniff_decompress_and_limits():
    hls = b"#EXTM3U\n#EXT-X-VERSION:3\n#EXTINF:1,\nseg1.ts\n"
    gz = gzip.compress(hls)
    out, err = sgw._gzip_decompress_limited(gz)
    assert err == "" and out == hls
    assert sgw._gzip_sniff_manifest_kind("https://x/a.m3u8", "https://x/a.m3u8", "", gz) == "hls"
    bad, err2 = sgw._gzip_decompress_limited(b"notgzip")
    assert bad == b"" and err2 == "invalid gzip manifest"
    too_big = gzip.compress(b"#EXTM3U\n" + b"a" * (sgw._MAX_MANIFEST_BYTES + 64))
    assert sgw._gzip_decompress_limited(too_big)[1] == "manifest too large"


def test_manifest_encoding_normalized_to_utf8():
    raw = b"\xff\xfe" + '<?xml version="1.0" encoding="UTF-16"?><MPD></MPD>'.encode("utf-16-le")
    text = sgw._decode_manifest_text(raw)
    out = sgw._normalize_manifest_encoding(text)
    assert 'encoding="UTF-8"' in out
    assert out.encode("utf-8").startswith(b"<?xml")
    assert sgw._normalize_manifest_encoding("<?xml version=\"1.0\"?><MPD/>").startswith(
        '<?xml version="1.0" encoding="UTF-8"?>')


def test_strict_bool_parsing_mcp_and_api():
    assert vc_mcp._as_bool("false") is False
    assert vc_mcp._as_bool("0") is False
    assert vc_mcp._as_bool("true") is True
    assert vc_mcp._as_bool(1) is True
    assert vc_mcp._as_bool(None, True) is True
    assert vc_mcp._arg_bool({"reveal": "false"}, "reveal") is False
    assert vc_api._as_bool("false") is False
    assert vc_api._as_bool("yes") is True


def test_csv_export_formula_injection_mitigated(tmp_path):
    p = tmp_path / "links.csv"
    automation.export_links_csv(str(p), [{"url": "=cmd|calc", "title": "+1+1", "priority": "@x"}])
    txt = p.read_text(encoding="utf-8-sig")
    assert "'=cmd|calc" in txt and "'+1+1" in txt and "'@x" in txt
    p2 = tmp_path / "recs.csv"
    automation.export_records_csv(str(p2), [{"url": "-2+3", "title": "正常标题", "ts": 1700000000}])
    txt2 = p2.read_text(encoding="utf-8-sig")
    assert "'-2+3" in txt2 and "正常标题" in txt2


def test_download_confirm_fail_closed_and_rid_validation(tmp_path, monkeypatch):
    monkeypatch.setenv("DY_LARGE_CONFIRM_BYTES", "1")
    monkeypatch.delenv("DY_AUTO_CONFIRM_LARGE", raising=False)
    monkeypatch.setattr(download_confirm, "confirm_dir", lambda: (_ for _ in ()).throw(OSError("boom")))
    allowed, reason = download_confirm.request_confirmation(10)
    assert allowed is False and reason == "unavailable"

    req = tmp_path / "req.json"
    req.write_text(json.dumps({"id": "../evil"}), encoding="utf-8")
    assert download_confirm.write_answer(str(tmp_path), str(req), True) is False
    req.write_text(json.dumps({"id": "dead"}), encoding="utf-8")
    assert download_confirm.write_answer(str(tmp_path), str(req), True) is True
    assert (tmp_path / "ans-dead.json").is_file()


def test_auth_profiles_temp_cookie_tracking_and_cleanup():
    profile = {"id": "p", "cookie_header": "a=1; b=2", "domains": ["example.com"], "headers": {}}
    cf = auth_profiles.cookie_file_for(profile)
    assert cf and cf in auth_profiles._TEMP_COOKIE_FILES
    auth_profiles.cleanup_cookie_file(cf)
    assert cf not in auth_profiles._TEMP_COOKIE_FILES and not os.path.exists(cf)
    cf2 = auth_profiles.cookie_file_for(profile)
    assert cf2
    auth_profiles._cleanup_all_temp_cookie_files()
    assert not os.path.exists(cf2)


def test_uninstaller_restore_uses_isolated_python():
    src = inspect.getsource(uninstall_core.restore_network_via_engine)
    assert '"-I", "-B", "-c"' in src
    assert "tempfile.gettempdir()" in src
    assert 'startswith("PYTHON")' in src


def test_postprocess_http_get_bytes_uses_strict_egress(monkeypatch):
    calls = {}

    class _Resp:
        headers = {"Content-Encoding": ""}

        def read(self):
            return b"hello"

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    class _Opener:
        def open(self, req, timeout=15):
            calls["opened"] = req.full_url
            return _Resp()

    def _build(proxy, cookie_jar=None, handlers=None, strict=True, use_bridge=False):
        calls["proxy"] = proxy
        calls["strict"] = strict
        calls["bridge"] = use_bridge
        return _Opener()

    monkeypatch.setattr(proxy_transport, "current_strict_egress_url", lambda: "http://127.0.0.1:9")
    monkeypatch.setattr(proxy_transport, "build_opener", _build)
    monkeypatch.setattr(ssrf_guard, "is_active", lambda: True)
    monkeypatch.setattr(ssrf_guard, "assert_url_allowed",
                        lambda u, *a, **k: calls.setdefault("checked", u))
    body = postprocess._http_get_bytes("https://example.com/a.xml")
    assert body == b"hello"
    assert calls["checked"] == "https://example.com/a.xml"
    assert calls["proxy"] == "http://127.0.0.1:9"
    assert calls["strict"] is True and calls["bridge"] is False
