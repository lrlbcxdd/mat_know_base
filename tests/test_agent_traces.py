from mkb.agent_traces import redact


def test_trace_redaction_covers_provider_tokens_and_bearer_headers():
    payload = {
        "mineru_api_token": "secret-token",
        "headers": {"Authorization": "Bearer secret-token"},
        "url": "https://example.org/file?api_key=secret-token&format=xml",
        "evidence": "QQRFEWEFEQQ",
    }

    result = redact(payload)

    assert result["mineru_api_token"] == "[REDACTED]"
    assert result["headers"]["Authorization"] == "[REDACTED]"
    assert result["url"] == "https://example.org/file?api_key=[REDACTED]&format=xml"
    assert result["evidence"] == "QQRFEWEFEQQ"
