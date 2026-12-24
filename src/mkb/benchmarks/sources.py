"""Freeze prepared documents from explicit Project IDs; never title matching."""
import hashlib
import uuid
from pathlib import Path

from mkb.exceptions import NotFoundError, ValidationError
from .inference import safe_path


def freeze_project(service, project_id):
    from mkb.db.models import ResearchProject, ProjectAsset, ProcessedAsset, ProcessingType
    identifier = uuid.UUID(str(project_id))
    documents, resources, sources = [], {}, []
    with service.owner.database.session() as session:
        project = session.query(ResearchProject).filter_by(project_id=identifier).first()
        if project is None or (project.source_path or "").startswith("bench://"):
            raise NotFoundError("Source Project not found")
        asset_ids = [a.asset_id for a in session.query(ProjectAsset).filter_by(project_id=identifier).all()]
        rows = session.query(ProcessedAsset).filter(ProcessedAsset.asset_id.in_(asset_ids),
            ProcessedAsset.processing_type == ProcessingType.MARKDOWN).order_by(ProcessedAsset.created_at.desc()).all()
        seen = set()
        for row in rows:
            if row.asset_id in seen:
                continue
            seen.add(row.asset_id)
            metadata = row.conversion_metadata or {}
            root = None
            if metadata.get("local_dir") and getattr(service.owner.object_store, "authoritative", False) is not True:
                root = Path(metadata["local_dir"]).resolve()
            primary = metadata.get("primary_relpath") or Path(row.s3_key).name
            safe_path(primary)
            prefix = row.s3_key.rsplit("/", 1)[0]

            def read(name):
                safe_path(name)
                if root:
                    path = (root / name).resolve()
                    if not path.is_relative_to(root):
                        raise ValidationError("Processed artifact escapes its registered folder")
                    if path.is_file():
                        return path.read_bytes()
                return service.owner.object_store.get_bytes(row.s3_bucket, row.s3_key if name == primary else f"{prefix}/{name}")

            data = read(primary)
            artifact_data = {str(safe_path(name)): read(name) for name in metadata.get("artifact_files", []) if name != primary}
            hashes = {"primary_content": hashlib.sha256(data).hexdigest()}
            for label, binary in (("processor_bundle", True), ("uploaded_bundle", False)):
                checksum = hashlib.sha256(data)
                for name, content in sorted(artifact_data.items()):
                    checksum.update(name.encode())
                    checksum.update(hashlib.sha256(content).digest() if binary else hashlib.sha256(content).hexdigest().encode())
                hashes[label] = checksum.hexdigest()
            strategies = [name for name, checksum in hashes.items() if checksum == row.sha256]
            if not strategies:
                raise ValidationError("Processed document differs from its registered artifact hash")
            sources.append({"processed_asset_id": str(row.processed_asset_id), "asset_id": str(row.asset_id),
                            "registered_sha256": row.sha256, "verified_hash_formats": strategies})
            documents.append({"name": f"document-{len(seen)}.md", "kind": "maintext" if len(seen) == 1 else "supplement",
                "media_type": "text/markdown", "object": service.add_document(data)})
            for name in metadata.get("artifact_files", []):
                if name == primary or Path(name).suffix.lower() not in (".png", ".jpg", ".jpeg", ".webp", ".gif"):
                    continue
                doc = {"name": str(safe_path(name)), "kind": "resource", "media_type": "application/octet-stream",
                    "object": service.add_document(artifact_data[name])}
                if name in resources and resources[name]["object"] != doc["object"]:
                    raise ValidationError("Different resources use the same path; rename before freezing")
                resources[name] = doc
    if not documents:
        raise ValidationError("Project has no prepared Markdown documents")
    return {"project_id": str(identifier), "documents": documents + list(resources.values()), "sources": sources}
