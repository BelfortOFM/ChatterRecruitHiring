import datetime
import os

from sqlalchemy import delete, select

from . import db, models
from .logging_setup import get_logger

logger = get_logger("maintenance")


def purge_expired(cfg) -> int:
    days = cfg.get("retention", "days", default=30)
    cutoff = datetime.datetime.utcnow() - datetime.timedelta(days=days)

    with db.session_scope() as session:
        candidates = session.scalars(
            select(models.Candidate).where(models.Candidate.created_at < cutoff)
        ).all()

        candidate_ids = [c.id for c in candidates]
        if not candidate_ids:
            return 0

        uploads = session.scalars(
            select(models.Upload).where(models.Upload.candidate_id.in_(candidate_ids))
        ).all()
        for upload in uploads:
            try:
                path = upload.path
                if path and os.path.exists(path):
                    os.remove(path)
            except Exception as exc:  # noqa: BLE001
                logger.warning("purge_file_failed", extra={"extra_fields": {"err": str(exc)}})

        session.execute(delete(models.Answer).where(models.Answer.candidate_id.in_(candidate_ids)))
        session.execute(delete(models.Upload).where(models.Upload.candidate_id.in_(candidate_ids)))
        session.execute(delete(models.Score).where(models.Score.candidate_id.in_(candidate_ids)))
        session.execute(delete(models.Log).where(models.Log.candidate_id.in_(candidate_ids)))
        session.execute(delete(models.Candidate).where(models.Candidate.id.in_(candidate_ids)))

    logger.info("purge_done", extra={"extra_fields": {"count": len(candidate_ids)}})
    return len(candidate_ids)
