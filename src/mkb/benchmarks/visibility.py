"""Hide validation workspaces from ordinary dataset lists, before pagination."""
from sqlalchemy import or_


def production_projects():
    from mkb.db.models import ResearchProject
    return or_(ResearchProject.source_path.is_(None), ~ResearchProject.source_path.startswith("bench://"))


def production_project_ids():
    from sqlalchemy import select
    from mkb.db.models import ResearchProject
    return select(ResearchProject.project_id).where(production_projects())
