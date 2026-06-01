from app.core.security import is_safe_crawl_url, normalize_url, sanitize_text_input


def test_sanitize_text_input_removes_control_chars():
    source = "hello\x00 world\n\nsecond"
    result = sanitize_text_input(source, max_len=100)
    assert "\x00" not in result
    assert "\n" not in result
    assert result == "hello world second"


def test_normalize_url_rejects_non_http_scheme():
    try:
        normalize_url("ftp://example.com")
        assert False, "Expected ValueError"
    except ValueError:
        assert True


def test_is_safe_crawl_url_blocks_private_networks():
    assert is_safe_crawl_url("http://127.0.0.1") is False
    assert is_safe_crawl_url("http://localhost") is False
