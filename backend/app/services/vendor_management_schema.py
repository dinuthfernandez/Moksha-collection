import logging

from postgrest.exceptions import APIError

logger = logging.getLogger(__name__)
_missing_logged = False


def vendor_management_ready(db) -> bool:
    global _missing_logged
    try:
        result = db.rpc("vendor_store_management_revision").execute().data
    except APIError as exc:
        if exc.code != "PGRST202":
            raise
        if not _missing_logged:
            logger.warning("Vendor store controls are disabled until migration 039 is applied")
            _missing_logged = True
        return False
    if result != "20261211-039-v1":
        if not _missing_logged:
            logger.warning("Vendor store controls are disabled until migration 039 is updated")
            _missing_logged = True
        return False
    return True
