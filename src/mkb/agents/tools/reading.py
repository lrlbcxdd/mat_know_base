"""
Reading tools for the LLM agent to explore project data.

Includes tools for reading processed markdown, dataframes, images,
and searching across project files.
"""

from __future__ import annotations

import base64
import logging
import re
import uuid
from pathlib import Path

import pandas as pd

from mkb.agents.tools._ids import invalid_identifier_message, parse_uuidish
from mkb.agents.runtime import AgentRuntime, bind_tools
from mkb.db.models import (
    Asset,
    ProcessedAsset,
    ProcessingType,
    ProjectAsset,
)

logger = logging.getLogger(__name__)


def _require_object_store(runtime: AgentRuntime):
    if runtime.object_store is None:
        raise RuntimeError("This agent tool requires an object-store resource")
    return runtime.object_store


def _resolve_asset_id(session, asset_ref: str) -> tuple[uuid.UUID | None, str | None]:
    """Resolve an asset reference from a UUID, embedded UUID, or filename."""
    asset_id = parse_uuidish(asset_ref)
    if asset_id:
        return asset_id, None

    candidate = str(asset_ref).strip().strip("\"'")
    filename_like = bool(candidate and (Path(candidate).suffix or "/" in candidate or "\\" in candidate))
    if filename_like:
        asset = (
            session.query(Asset)
            .filter(Asset.filename == candidate)
            .order_by(Asset.created_at.desc())
            .first()
        )
        if asset:
            return asset.asset_id, None

    return None, invalid_identifier_message("asset_id", asset_ref)


def _select_processed_asset(
    session,
    asset_id: uuid.UUID,
    processing_type: ProcessingType,
    runtime: AgentRuntime,
) -> ProcessedAsset | None:
    rows = (
        session.query(ProcessedAsset)
        .filter_by(asset_id=asset_id, processing_type=processing_type)
        .order_by(ProcessedAsset.created_at.desc())
        .all()
    )
    if not rows:
        return None
    for row in rows:
        if _require_object_store(runtime).exists(row.s3_bucket, row.s3_key):
            return row
    return rows[0]


def _read_processed_bytes(pa: ProcessedAsset, runtime: AgentRuntime) -> bytes:
    try:
        return _require_object_store(runtime).get_bytes(pa.s3_bucket, pa.s3_key)
    except Exception:
        if getattr(runtime.object_store, "authoritative", False) is True:
            raise
        metadata = pa.conversion_metadata or {}
        local_dir = metadata.get("local_dir")
        primary_relpath = metadata.get("primary_relpath")
        if local_dir and primary_relpath:
            local_path = Path(local_dir) / primary_relpath
            if local_path.exists():
                return local_path.read_bytes()
        raise


# =====================================================================
# Reading tools
# =====================================================================


def list_project_files(project_id: str, *, runtime: AgentRuntime) -> list[dict]:
    """List every file in a research project with its processing status."""
    pid = parse_uuidish(project_id)
    if not pid:
        return [{"error": invalid_identifier_message("project_id", project_id)}]

    with runtime.database.session() as session:
        links = session.query(ProjectAsset).filter_by(project_id=pid).all()
        asset_ids = [link.asset_id for link in links]
        if not asset_ids:
            return []
        assets = session.query(Asset).filter(Asset.asset_id.in_(asset_ids)).all()
        result = []
        for a in assets:
            pa = session.query(ProcessedAsset).filter_by(asset_id=a.asset_id).first()
            result.append({
                "asset_id": str(a.asset_id),
                "filename": a.filename,
                "mime_type": a.mime_type,
                "size_bytes": a.size_bytes,
                "processing_type": pa.processing_type.value if pa else None,
                "has_processed_output": pa is not None,
            })
        return result


_MAX_MARKDOWN_CHARS = 80_000  # leave headroom for conversation history


def get_markdown_length(asset_id: str, *, runtime: AgentRuntime) -> dict:
    """Return the total character length of a processed-Markdown asset.

    Useful for planning paged reads with `read_processed_markdown` without
    first pulling the whole text into context. Also reports how many
    `read_processed_markdown` calls (chunks of up to 80,000 characters) are
    needed to cover the entire file.
    """
    with runtime.database.session() as session:
        aid, error = _resolve_asset_id(session, asset_id)
        if not aid:
            return {"error": error or invalid_identifier_message("asset_id", asset_id)}

        pa = _select_processed_asset(session, aid, ProcessingType.MARKDOWN, runtime)
        if not pa:
            return {"error": f"No processed markdown found for asset {asset_id}."}
        try:
            data = _read_processed_bytes(pa, runtime)
        except Exception as exc:
            return {"error": f"Cannot read markdown for asset {asset_id}: {exc}"}

    text = data.decode("utf-8", errors="replace")
    total = len(text)
    chunk_size = _MAX_MARKDOWN_CHARS
    num_chunks = max(1, (total + chunk_size - 1) // chunk_size) if total else 0
    return {
        "asset_id": str(aid),
        "total_chars": total,
        "chunk_size": chunk_size,
        "num_chunks": num_chunks,
    }


def read_processed_markdown(
    asset_id: str,
    start_char: int = 0,
    *,
    runtime: AgentRuntime,
) -> str:
    """Read processed Markdown content for a given asset.

    Returns up to 80,000 characters starting at *start_char*.  If the content
    was truncated a trailing notice is appended with the total length and the
    next start_char to use for a subsequent call.
    """
    with runtime.database.session() as session:
        aid, error = _resolve_asset_id(session, asset_id)
        if not aid:
            return error or invalid_identifier_message("asset_id", asset_id)

        pa = _select_processed_asset(session, aid, ProcessingType.MARKDOWN, runtime)
        if not pa:
            return f"No processed markdown found for asset {asset_id}."
        try:
            data = _read_processed_bytes(pa, runtime)
        except Exception as exc:
            return f"Cannot read markdown for asset {asset_id}: {exc}"

    text = data.decode("utf-8", errors="replace")
    total = len(text)
    chunk = text[start_char : start_char + _MAX_MARKDOWN_CHARS]
    end = start_char + len(chunk)
    if end < total:
        chunk += (
            f"\n\n[TRUNCATED — showing chars {start_char}–{end} of {total}. "
            f"Call read_processed_markdown(asset_id, start_char={end}) for the next chunk.]"
        )
    return chunk


def read_markdown_section(
    asset_id: str,
    section_heading: str,
    *,
    runtime: AgentRuntime,
) -> str:
    """Read a specific section from a processed Markdown file."""
    full_md = read_processed_markdown(asset_id, runtime=runtime)
    if full_md.startswith("No processed markdown"):
        return full_md

    lines = full_md.splitlines(keepends=True)
    pattern = re.compile(r"^(#{1,6})\s+" + re.escape(section_heading), re.IGNORECASE)

    start_idx = None
    start_level = 0
    for i, line in enumerate(lines):
        m = pattern.match(line)
        if m:
            start_idx = i
            start_level = len(m.group(1))
            break

    if start_idx is None:
        for i, line in enumerate(lines):
            m2 = re.match(r"^(#{1,6})\s+(.+)", line)
            if m2 and section_heading.lower() in m2.group(2).lower():
                start_idx = i
                start_level = len(m2.group(1))
                break

    if start_idx is None:
        return (
            f"Section '{section_heading}' not found. "
            f"Available headings: {_list_headings(lines)}"
        )

    end_idx = len(lines)
    for j in range(start_idx + 1, len(lines)):
        m3 = re.match(r"^(#{1,6})\s+", lines[j])
        if m3 and len(m3.group(1)) <= start_level:
            end_idx = j
            break

    return "".join(lines[start_idx:end_idx])


def list_markdown_headings(asset_id: str, *, runtime: AgentRuntime) -> list[str]:
    """List all headings in a processed Markdown file."""
    full_md = read_processed_markdown(asset_id, runtime=runtime)
    if full_md.startswith("No processed markdown"):
        return [full_md]
    return _list_headings(full_md.splitlines())


def _list_headings(lines: list[str]) -> list[str]:
    headings = []
    for line in lines:
        m = re.match(r"^(#{1,6})\s+(.+)", line)
        if m:
            headings.append(f"{'#' * len(m.group(1))} {m.group(2).strip()}")
    return headings


def read_raw_text(asset_id: str, *, runtime: AgentRuntime) -> str:
    """Read the raw text content of an asset directly from object storage."""
    with runtime.database.session() as session:
        aid, error = _resolve_asset_id(session, asset_id)
        if not aid:
            return error or invalid_identifier_message("asset_id", asset_id)

        asset = session.query(Asset).filter_by(asset_id=aid).first()
        if not asset:
            return f"Asset {asset_id} not found."
        if not (
            asset.mime_type.startswith("text/")
            or asset.mime_type in ("application/json", "application/xml")
        ):
            return f"Asset is binary ({asset.mime_type}). Use a processed output instead."
        data = _require_object_store(runtime).get_bytes(asset.s3_bucket, asset.s3_key)
        return data.decode("utf-8", errors="replace")


def read_dataframe_summary(asset_id: str, *, runtime: AgentRuntime) -> str:
    """Read a summary of a processed dataframe (Parquet) for an asset."""
    with runtime.database.session() as session:
        aid, error = _resolve_asset_id(session, asset_id)
        if not aid:
            return error or invalid_identifier_message("asset_id", asset_id)

        pa = _select_processed_asset(session, aid, ProcessingType.DATAFRAME, runtime)
        if not pa:
            return f"No processed dataframe found for asset {asset_id}."
        try:
            data = _read_processed_bytes(pa, runtime)
        except Exception as exc:
            return f"Cannot read dataframe for asset {asset_id}: {exc}"

    import io
    df = pd.read_parquet(io.BytesIO(data))
    parts = [
        f"Shape: {df.shape[0]} rows × {df.shape[1]} columns",
        f"\nColumns and dtypes:\n{df.dtypes.to_string()}",
        f"\nFirst 5 rows:\n{df.head().to_string()}",
    ]
    if df.shape[1] <= 30:
        parts.append(f"\nStatistics:\n{df.describe(include='all').to_string()}")
    return "\n".join(parts)


def read_dataframe_rows(
    asset_id: str,
    start_row: int = 0,
    end_row: int = 20,
    *,
    runtime: AgentRuntime,
) -> str:
    """Read specific rows from a processed dataframe (capped at 100)."""
    end_row = min(end_row, start_row + 100)
    with runtime.database.session() as session:
        aid, error = _resolve_asset_id(session, asset_id)
        if not aid:
            return error or invalid_identifier_message("asset_id", asset_id)

        pa = _select_processed_asset(session, aid, ProcessingType.DATAFRAME, runtime)
        if not pa:
            return f"No processed dataframe found for asset {asset_id}."
        try:
            data = _read_processed_bytes(pa, runtime)
        except Exception as exc:
            return f"Cannot read dataframe for asset {asset_id}: {exc}"

    import io
    df = pd.read_parquet(io.BytesIO(data))
    subset = df.iloc[start_row:end_row]
    return f"Rows {start_row}–{min(end_row, len(df))} of {len(df)}:\n{subset.to_string()}"


def read_image_metadata(asset_id: str, *, runtime: AgentRuntime) -> str:
    """Read the processed image metadata JSON for an image asset."""
    with runtime.database.session() as session:
        aid, error = _resolve_asset_id(session, asset_id)
        if not aid:
            return error or invalid_identifier_message("asset_id", asset_id)

        pa = _select_processed_asset(session, aid, ProcessingType.IMAGE, runtime)
        if not pa:
            return f"No processed image metadata found for asset {asset_id}."
        try:
            data = _read_processed_bytes(pa, runtime)
        except Exception as exc:
            return f"Cannot read image metadata for asset {asset_id}: {exc}"
        return data.decode("utf-8", errors="replace")


def get_image_base64(asset_id: str, *, runtime: AgentRuntime) -> dict:
    """Get the raw image bytes as a base64-encoded string."""
    with runtime.database.session() as session:
        aid, error = _resolve_asset_id(session, asset_id)
        if not aid:
            return {"error": error or invalid_identifier_message("asset_id", asset_id)}

        asset = session.query(Asset).filter_by(asset_id=aid).first()
        if not asset:
            return {"error": f"Asset {asset_id} not found."}
        if not asset.mime_type.startswith("image/"):
            return {"error": f"Asset is not an image ({asset.mime_type})."}
        data = _require_object_store(runtime).get_bytes(asset.s3_bucket, asset.s3_key)
        return {
            "mime_type": asset.mime_type,
            "base64_data": base64.b64encode(data).decode("ascii"),
            "filename": asset.filename,
        }


def search_in_project(
    project_id: str,
    query: str,
    *,
    runtime: AgentRuntime,
) -> list[dict]:
    """Search for a text pattern across all processed Markdown files in a project."""
    pid = parse_uuidish(project_id)
    if not pid:
        return [{"error": invalid_identifier_message("project_id", project_id)}]

    query_lower = query.lower()

    with runtime.database.session() as session:
        links = session.query(ProjectAsset).filter_by(project_id=pid).all()
        asset_ids = [link.asset_id for link in links]
        if not asset_ids:
            return []

        processed = (
            session.query(ProcessedAsset)
            .filter(
                ProcessedAsset.asset_id.in_(asset_ids),
                ProcessedAsset.processing_type == ProcessingType.MARKDOWN,
            )
            .all()
        )

        results = []
        for pa in processed:
            asset = session.query(Asset).filter_by(asset_id=pa.asset_id).first()
            try:
                data = _read_processed_bytes(pa, runtime)
                text = data.decode("utf-8", errors="replace")
            except Exception:
                continue

            all_lines = text.splitlines()
            snippets = []
            for i, line in enumerate(all_lines):
                if query_lower in line.lower():
                    start = max(0, i - 1)
                    end = min(len(all_lines), i + 2)
                    snippets.append("\n".join(all_lines[start:end]))
                    if len(snippets) >= 5:
                        break

            if snippets:
                results.append({
                    "asset_id": str(pa.asset_id),
                    "filename": asset.filename if asset else "unknown",
                    "matches": snippets,
                })
        return results


READING_OPERATIONS = [
    list_project_files,
    read_processed_markdown,
    read_markdown_section,
    list_markdown_headings,
    get_markdown_length,
    read_raw_text,
    read_dataframe_summary,
    read_dataframe_rows,
    read_image_metadata,
    get_image_base64,
    search_in_project,
]


def reading_tools(runtime: AgentRuntime):
    """Return reading tools bound to one client's persistence resources."""

    return bind_tools(READING_OPERATIONS, runtime)


# See ``FRAME_TOOLS`` for why this is intentionally unbound compatibility
# metadata. New agent factories must call ``reading_tools(runtime)``.
READING_TOOLS = READING_OPERATIONS
