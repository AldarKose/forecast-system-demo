from fastapi import APIRouter, Depends
from pydantic import BaseModel
from typing import List, Optional

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from db import get_db

router = APIRouter(prefix="/v1/ingest", tags=["products"])


class ProductItem(BaseModel):
    sku: str
    sku_name: str

    parent_id: Optional[str] = None
    parent_name: Optional[str] = None
    parent_path: Optional[str] = None
    parent_path_ids: Optional[str] = None

    manager_id: Optional[str] = None
    manager_name: Optional[str] = None

    supplier_id: Optional[str] = None
    supplier_name: Optional[str] = None


@router.post("/products")
async def ingest_products(
    items: List[ProductItem],
    db: AsyncSession = Depends(get_db),
):
    for item in items:

        await db.execute(
            text("""
                INSERT INTO products (
                    sku,
                    sku_name,

                    parent_id,
                    parent_name,
                    parent_path,
                    parent_path_ids,

                    manager_id,
                    manager_name,

                    supplier_id,
                    supplier_name,

                    updated_at
                )
                VALUES (
                    :sku,
                    :sku_name,

                    :parent_id,
                    :parent_name,
                    :parent_path,
                    :parent_path_ids,

                    :manager_id,
                    :manager_name,

                    :supplier_id,
                    :supplier_name,

                    NOW()
                )
                ON CONFLICT (sku)
                DO UPDATE SET
                    sku_name = EXCLUDED.sku_name,

                    parent_id = EXCLUDED.parent_id,
                    parent_name = EXCLUDED.parent_name,
                    parent_path = EXCLUDED.parent_path,
                    parent_path_ids = EXCLUDED.parent_path_ids,

                    manager_id = EXCLUDED.manager_id,
                    manager_name = EXCLUDED.manager_name,

                    supplier_id = EXCLUDED.supplier_id,
                    supplier_name = EXCLUDED.supplier_name,

                    updated_at = NOW()
            """),
            item.model_dump()
        )

    await db.commit()

    return {
        "status": "ok",
        "count": len(items)
    }
