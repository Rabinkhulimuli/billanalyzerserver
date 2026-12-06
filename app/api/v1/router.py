"""v1 router aggregation."""

from __future__ import annotations

from fastapi import APIRouter

from app.api.v1 import documents, duplicates, items, merges, reports, settings, uploads
from app.api.v1.auth import router as auth_router

router = APIRouter()
router.include_router(auth_router)
router.include_router(settings.router)
router.include_router(uploads.router)
router.include_router(documents.router)
router.include_router(duplicates.router)
router.include_router(merges.router)
router.include_router(items.router)
router.include_router(reports.router)
