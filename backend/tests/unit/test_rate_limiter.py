from app.core.rate_limiter import TokenBucketLimiter


def test_token_bucket_limiter_blocks_when_exceeded():
    limiter = TokenBucketLimiter(requests_per_minute=2)

    allowed_1, _ = limiter.allow("client-a")
    allowed_2, _ = limiter.allow("client-a")
    allowed_3, retry_after = limiter.allow("client-a")

    assert allowed_1 is True
    assert allowed_2 is True
    assert allowed_3 is False
    assert retry_after >= 1
