from mkb.agent_traces import redact


def test_trace_redaction_covers_provider_tokens_and_bearer_headers():
    payload = {
        "mineru_api_token": "secret-token",
        "headers": {"Authorization": "Bearer secret-token"},
        "url": "https://example.org/file?api_key=secret-token&format=xml",
        "evidence": "ACGFEAQ",
    }

    result = redact(payload)

    assert result["mineru_api_token"] == "[REDACTED]"
    assert result["headers"]["Authorization"] == "[REDACTED]"
    assert result["url"] == "https://example.org/file?api_key=[REDACTED]&format=xml"
    assert result["evidence"] == "ACGFEAQ"


def test_trace_groups_hide_removed_projects_without_losing_shared_or_direct_traces(monkeypatch):
    from types import SimpleNamespace
    import uuid
    from mkb.web.routers import traces as routes

    present, removed = str(uuid.uuid4()), str(uuid.uuid4())
    saved = [
        {'trace_id': 'shared', 'project_ids': [present, removed], 'stage': 'project'},
        {'trace_id': 'retired-only', 'project_ids': [removed], 'stage': 'post_process'},
        {'trace_id': 'unassigned', 'project_ids': [], 'stage': 'project'},
    ]
    kb = SimpleNamespace(collections=SimpleNamespace(get=lambda identifier: SimpleNamespace(
        name='Current Bench case', source_path='bench://current') if str(identifier) == present else None))
    monkeypatch.setattr(routes, 'get_knowledge_base', lambda: kb)
    monkeypatch.setattr(routes, 'list_traces', lambda: saved)
    monkeypatch.setattr(routes, '_saved_jobs', lambda *args, **kwargs: [])
    current = routes.trace_projects(q='', limit=100, offset=0)
    assert {row['project_id'] for row in current['items']} == {present, '__unassigned__'}
    assert current['trace_total'] == 2
    assert not any(row['removed_project'] for row in current['items'])
    history = routes.trace_projects(q='', limit=100, offset=0, include_removed=True)
    group = next(row for row in history['items'] if row['project_id'] == removed)
    assert group['removed_project'] and group['trace_count'] == 2
    assert history['trace_total'] == 3
    explicit = routes.traces(project_id=removed, limit=100, offset=0)
    assert {row['trace_id'] for row in explicit['items']} == {'shared', 'retired-only'}
    assert len(saved) == 3 and saved[0]['project_ids'] == [present, removed]
