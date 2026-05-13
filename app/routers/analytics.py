from fastapi import APIRouter, Depends, Query
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from db import get_db

router = APIRouter(prefix="/v1/analytics", tags=["analytics"])


@router.get("/stock_days")
async def stock_days(
    days: int = Query(default=180, ge=1, le=730),
    limit: int = Query(default=500, ge=1, le=5000),
    warehouse_id: str | None = Query(default=None),
    parent_id: str | None = Query(default=None),
    manager_id: str | None = Query(default=None),
    supplier_id: str | None = Query(default=None),
    only_recommended: bool = Query(default=False),
    action: str | None = Query(default=None),
    sort: str = Query(default="most_needed"),
    db: AsyncSession = Depends(get_db),
):
    sql = text("""
        WITH sales AS (
            SELECT
                sku,
                warehouse_id,
                SUM(qty) AS total_sales,
                COUNT(DISTINCT date) AS sales_days_count,
                MAX(date) AS last_sale_date,
                (SUM(qty) / CAST(:days AS numeric)) AS avg_daily_sales
            FROM sales_daily
            WHERE date >= CURRENT_DATE - (:days * INTERVAL '1 day')
              AND (CAST(:warehouse_id AS text) IS NULL OR warehouse_id = CAST(:warehouse_id AS text))
            GROUP BY sku, warehouse_id
        ),


        abc AS (
            SELECT
                sku,
                CASE
                    WHEN cumulative_total / NULLIF(grand_total, 0) <= 0.80 THEN 'A'
                    WHEN cumulative_total / NULLIF(grand_total, 0) <= 0.95 THEN 'B'
                    ELSE 'C'
                END AS abc_class
            FROM (
                SELECT
                    sku,
                    total_sales,
                    SUM(total_sales) OVER () AS grand_total,
                    SUM(total_sales) OVER (
                        ORDER BY total_sales DESC
                        ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW
                    ) AS cumulative_total
                FROM (
                    SELECT
                        sku,
                        SUM(qty) AS total_sales
                    FROM sales_daily
                    WHERE date >= CURRENT_DATE - (:days * INTERVAL '1 day')
                    GROUP BY sku
                ) s
            ) t
        ),


        abc AS (
            SELECT
                sku,
                CASE
                    WHEN cumulative_total / NULLIF(grand_total, 0) <= 0.80 THEN 'A'
                    WHEN cumulative_total / NULLIF(grand_total, 0) <= 0.95 THEN 'B'
                    ELSE 'C'
                END AS abc_class
            FROM (
                SELECT
                    sku,
                    total_sales,
                    SUM(total_sales) OVER () AS grand_total,
                    SUM(total_sales) OVER (
                        ORDER BY total_sales DESC
                        ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW
                    ) AS cumulative_total
                FROM (
                    SELECT
                        sku,
                        SUM(qty) AS total_sales
                    FROM sales_daily
                    WHERE date >= CURRENT_DATE - (:days * INTERVAL '1 day')
                    GROUP BY sku
                ) s
            ) t
        ),

        xyz AS (
            SELECT
                sku,
                CASE
                    WHEN COUNT(*) <= 2 THEN 'Z'
                    WHEN STDDEV_POP(qty) / NULLIF(AVG(qty), 0) <= 0.5 THEN 'X'
                    WHEN STDDEV_POP(qty) / NULLIF(AVG(qty), 0) <= 1.0 THEN 'Y'
                    ELSE 'Z'
                END AS xyz_class
            FROM (
                SELECT
                    sku,
                    date,
                    SUM(qty) AS qty
                FROM sales_daily
                WHERE date >= CURRENT_DATE - (:days * INTERVAL '1 day')
                GROUP BY sku, date
            ) d
            GROUP BY sku
        ),
        season_recent AS (
            SELECT
                sku,
                warehouse_id,
                SUM(qty) AS season_current_qty,
                SUM(qty) / CAST(:season_recent_days AS numeric) AS season_current_avg_daily
            FROM sales_daily
            WHERE date >= CURRENT_DATE - (:season_recent_days * INTERVAL '1 day')
              AND (CAST(:warehouse_id AS text) IS NULL OR warehouse_id = CAST(:warehouse_id AS text))
            GROUP BY sku, warehouse_id
        ),
        stock AS (
            SELECT DISTINCT ON (sku, warehouse_id)
                sku,
                warehouse_id,
                sku_name,
                warehouse_name,
                qty AS current_stock,
                snapshot_date
            FROM inventory_daily
            WHERE (CAST(:warehouse_id AS text) IS NULL OR warehouse_id = CAST(:warehouse_id AS text))
            ORDER BY sku, warehouse_id, snapshot_date DESC
        ),
        calc AS (
            SELECT
                stock.sku,
                COALESCE(products.sku_name, stock.sku_name) AS sku_name,
                stock.warehouse_id,
                stock.warehouse_name,
                products.parent_id,
                products.parent_name,
                products.parent_path,
                products.parent_path_ids,
                products.manager_id,
                products.manager_name,
                products.supplier_id,
                products.supplier_name,
                abc.abc_class,
                xyz.xyz_class,
                abc.abc_class || xyz.xyz_class AS abc_xyz_class,
                stock.current_stock,
                ROUND(COALESCE(sales.avg_daily_sales, 0)::numeric, 2) AS avg_daily_sales,
                ROUND(COALESCE(sales.total_sales, 0)::numeric, 3) AS total_sales,
                COALESCE(sales.sales_days_count, 0) AS sales_days_count,
                sales.last_sale_date,
                CASE
                    WHEN sales.avg_daily_sales IS NULL OR sales.avg_daily_sales = 0 THEN NULL
                    ELSE ROUND((stock.current_stock / sales.avg_daily_sales)::numeric, 2)
                END AS stock_days,
                CASE
                    WHEN sales.avg_daily_sales IS NULL OR sales.avg_daily_sales = 0 THEN FALSE
                    WHEN (stock.current_stock / sales.avg_daily_sales) > (CAST(:target_stock_days AS numeric) * CAST(:overstock_factor AS numeric)) THEN TRUE
                    ELSE FALSE
                END AS is_overstock,

                CASE
                    WHEN stock.current_stock > 0
                     AND (
                        sales.last_sale_date IS NULL
                        OR sales.last_sale_date < CURRENT_DATE - (:dead_stock_days * INTERVAL '1 day')
                     )
                    THEN TRUE
                    ELSE FALSE
                END AS is_dead_stock,

                ROUND(COALESCE(season_recent.season_current_qty, 0)::numeric, 3) AS season_current_qty,
                ROUND(COALESCE(season_recent.season_current_avg_daily, 0)::numeric, 3) AS season_current_avg_daily,

                CASE
                    WHEN sales.avg_daily_sales IS NULL OR sales.avg_daily_sales = 0 THEN NULL
                    ELSE ROUND((COALESCE(season_recent.season_current_avg_daily, 0) / sales.avg_daily_sales)::numeric, 3)
                END AS seasonality_factor,

                CASE
                    WHEN sales.avg_daily_sales IS NULL OR sales.avg_daily_sales = 0 THEN 'no_sales'
                    WHEN (COALESCE(season_recent.season_current_avg_daily, 0) / sales.avg_daily_sales) >= 1.5 THEN 'season_peak'
                    WHEN (COALESCE(season_recent.season_current_avg_daily, 0) / sales.avg_daily_sales) <= 0.6 THEN 'season_low'
                    ELSE 'normal'
                END AS seasonality_status,

                stock.snapshot_date
            FROM stock
            LEFT JOIN sales
                ON sales.sku = stock.sku
               AND sales.warehouse_id = stock.warehouse_id
            LEFT JOIN season_recent
                ON season_recent.sku = stock.sku
               AND season_recent.warehouse_id = stock.warehouse_id
            LEFT JOIN products
                ON products.sku = stock.sku
            LEFT JOIN xyz
                ON xyz.sku = stock.sku
            LEFT JOIN abc
                ON abc.sku = stock.sku
            WHERE (CAST(:manager_id AS text) IS NULL OR products.manager_id = CAST(:manager_id AS text))
              AND (CAST(:supplier_id AS text) IS NULL OR products.supplier_id = CAST(:supplier_id AS text))
              AND (
                    CAST(:parent_id AS text) IS NULL
                    OR products.parent_id = CAST(:parent_id AS text)
                    OR products.parent_path_ids = CAST(:parent_id AS text)
                    OR products.parent_path_ids LIKE CAST(:parent_id AS text) || '/%'
                    OR products.parent_path_ids LIKE '%/' || CAST(:parent_id AS text) || '/%'
                    OR products.parent_path_ids LIKE '%/' || CAST(:parent_id AS text)
                  )
        )
        SELECT *
        FROM calc
        ORDER BY stock_days ASC NULLS LAST
        LIMIT :limit
    """)

    result = await db.execute(
        sql,
        {
            "days": days,
            "limit": limit,
            "warehouse_id": warehouse_id,
            "parent_id": parent_id,
            "manager_id": manager_id,
            "supplier_id": supplier_id,
            "only_recommended": only_recommended,
            "action": action,
            "sort": sort,
        },
    )

    return [dict(row._mapping) for row in result]



@router.get("/reorder")
async def reorder(
    days: int = Query(default=180, ge=1, le=730),
    lead_time_days: int = Query(default=3, ge=0, le=365),
    safety_days: int = Query(default=7, ge=0, le=365),
    overstock_factor: float = Query(default=1.5, ge=1, le=10),
    dead_stock_days: int = Query(default=60, ge=1, le=3650),
    season_recent_days: int = Query(default=30, ge=7, le=180),
    limit: int = Query(default=500, ge=1, le=5000),
    warehouse_id: str | None = Query(default=None),
    parent_id: str | None = Query(default=None),
    manager_id: str | None = Query(default=None),
    supplier_id: str | None = Query(default=None),
    only_recommended: bool = Query(default=False),
    action: str | None = Query(default=None),
    sort: str = Query(default="most_needed"),
    db: AsyncSession = Depends(get_db),
):
    target_stock_days = lead_time_days + safety_days

    sql = text("""
        WITH sales AS (
            SELECT
                sku,
                warehouse_id,
                SUM(qty) AS total_sales,
                COUNT(DISTINCT date) AS sales_days_count,
                MAX(date) AS last_sale_date,
                SUM(qty) / CAST(:days AS numeric) AS avg_daily_sales
            FROM sales_daily
            WHERE date >= CURRENT_DATE - (:days * INTERVAL '1 day')
              AND (CAST(:warehouse_id AS text) IS NULL OR warehouse_id = CAST(:warehouse_id AS text))
            GROUP BY sku, warehouse_id
        ),
        season_recent AS (
            SELECT
                sku,
                warehouse_id,
                SUM(qty) AS season_current_qty,
                SUM(qty) / CAST(:season_recent_days AS numeric) AS season_current_avg_daily
            FROM sales_daily
            WHERE date >= CURRENT_DATE - (:season_recent_days * INTERVAL '1 day')
              AND (CAST(:warehouse_id AS text) IS NULL OR warehouse_id = CAST(:warehouse_id AS text))
            GROUP BY sku, warehouse_id
        ),
        stock AS (
            SELECT DISTINCT ON (sku, warehouse_id)
                sku,
                warehouse_id,
                sku_name,
                warehouse_name,
                qty AS current_stock,
                snapshot_date
            FROM inventory_daily
            WHERE (CAST(:warehouse_id AS text) IS NULL OR warehouse_id = CAST(:warehouse_id AS text))
            ORDER BY sku, warehouse_id, snapshot_date DESC
        ),
        abc_source AS (
            SELECT
                sku,
                SUM(qty) AS total_sales
            FROM sales_daily
            WHERE date >= CURRENT_DATE - (:days * INTERVAL '1 day')
            GROUP BY sku
        ),
        abc_ranked AS (
            SELECT
                sku,
                total_sales,
                SUM(total_sales) OVER () AS grand_total,
                SUM(total_sales) OVER (
                    ORDER BY total_sales DESC
                    ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW
                ) AS cumulative_total
            FROM abc_source
        ),
        abc AS (
            SELECT
                sku,
                CASE
                    WHEN cumulative_total / NULLIF(grand_total, 0) <= 0.80 THEN 'A'
                    WHEN cumulative_total / NULLIF(grand_total, 0) <= 0.95 THEN 'B'
                    ELSE 'C'
                END AS abc_class
            FROM abc_ranked
        ),
        xyz AS (
            SELECT
                sku,
                CASE
                    WHEN COUNT(*) <= 2 THEN 'Z'
                    WHEN STDDEV_POP(qty) / NULLIF(AVG(qty), 0) <= 0.5 THEN 'X'
                    WHEN STDDEV_POP(qty) / NULLIF(AVG(qty), 0) <= 1.0 THEN 'Y'
                    ELSE 'Z'
                END AS xyz_class
            FROM (
                SELECT
                    sku,
                    date,
                    SUM(qty) AS qty
                FROM sales_daily
                WHERE date >= CURRENT_DATE - (:days * INTERVAL '1 day')
                GROUP BY sku, date
            ) d
            GROUP BY sku
        ),
        calc AS (
            SELECT
                stock.sku,
                COALESCE(products.sku_name, stock.sku_name) AS sku_name,
                stock.warehouse_id,
                stock.warehouse_name,

                products.parent_id,
                products.parent_name,
                products.parent_path,
                products.parent_path_ids,
                products.manager_id,
                products.manager_name,
                products.supplier_id,
                products.supplier_name,

                abc.abc_class,
                xyz.xyz_class,
                COALESCE(abc.abc_class, '') || COALESCE(xyz.xyz_class, '') AS abc_xyz_class,

                stock.current_stock,
                ROUND(COALESCE(sales.avg_daily_sales, 0)::numeric, 2) AS avg_daily_sales,
                ROUND(COALESCE(sales.total_sales, 0)::numeric, 3) AS total_sales,
                COALESCE(sales.sales_days_count, 0) AS sales_days_count,
                sales.last_sale_date,

                CASE
                    WHEN sales.avg_daily_sales IS NULL OR sales.avg_daily_sales = 0 THEN NULL
                    ELSE ROUND((stock.current_stock / sales.avg_daily_sales)::numeric, 2)
                END AS stock_days,

                CAST(:target_stock_days AS numeric) AS target_stock_days,

                CASE
                    WHEN sales.avg_daily_sales IS NULL OR sales.avg_daily_sales = 0 THEN 0
                    WHEN COALESCE(sales.sales_days_count, 0) <= 2 THEN 0
                    ELSE CEIL(
                        GREATEST(
                            0,
                            (
                                CAST(:target_stock_days AS numeric)
                                * sales.avg_daily_sales
                                * LEAST(
                                    1.5,
                                    GREATEST(
                                        0.7,
                                        COALESCE(season_recent.season_current_avg_daily, sales.avg_daily_sales)
                                        / NULLIF(sales.avg_daily_sales, 0)
                                    )
                                )
                            ) - stock.current_stock
                        )
                    )
                END AS recommended_qty,

                CASE
                    WHEN COALESCE(sales.total_sales, 0) = 0 THEN 'dead'
                    WHEN COALESCE(sales.sales_days_count, 0) <= 2 THEN 'rare'
                    WHEN COALESCE(sales.sales_days_count, 0) >= 30 THEN 'fast'
                    ELSE 'regular'
                END AS demand_status,

                CASE
                    WHEN sales.avg_daily_sales IS NULL OR sales.avg_daily_sales = 0 THEN 'no_sales'
                    WHEN (stock.current_stock / sales.avg_daily_sales) < 3 THEN 'critical'
                    WHEN (stock.current_stock / sales.avg_daily_sales) < CAST(:target_stock_days AS numeric) THEN 'warning'
                    ELSE 'normal'
                END AS stock_risk,

                CASE
                    WHEN sales.avg_daily_sales IS NULL OR sales.avg_daily_sales = 0
                        THEN 'no_sales_do_not_order'
                    WHEN COALESCE(sales.sales_days_count, 0) <= 2
                         AND (stock.current_stock / sales.avg_daily_sales) < CAST(:target_stock_days AS numeric)
                        THEN 'rare_demand_check_manually'
                    WHEN COALESCE(sales.sales_days_count, 0) >= 30
                         AND (stock.current_stock / sales.avg_daily_sales) < CAST(:target_stock_days AS numeric)
                        THEN 'low_stock_fast_demand'
                    WHEN (stock.current_stock / sales.avg_daily_sales) < CAST(:target_stock_days AS numeric)
                        THEN 'low_stock_regular_demand'
                    ELSE 'normal_stock'
                END AS recommendation_reason,

                CASE
                    WHEN sales.avg_daily_sales IS NULL OR sales.avg_daily_sales = 0 THEN FALSE
                    WHEN (stock.current_stock / sales.avg_daily_sales) > (CAST(:target_stock_days AS numeric) * CAST(:overstock_factor AS numeric)) THEN TRUE
                    ELSE FALSE
                END AS is_overstock,

                CASE
                    WHEN stock.current_stock > 0
                     AND (
                        sales.last_sale_date IS NULL
                        OR sales.last_sale_date < CURRENT_DATE - (:dead_stock_days * INTERVAL '1 day')
                     )
                    THEN TRUE
                    ELSE FALSE
                END AS is_dead_stock,

                ROUND(COALESCE(season_recent.season_current_qty, 0)::numeric, 3) AS season_current_qty,
                ROUND(COALESCE(season_recent.season_current_avg_daily, 0)::numeric, 3) AS season_current_avg_daily,

                CASE
                    WHEN sales.avg_daily_sales IS NULL OR sales.avg_daily_sales = 0 THEN NULL
                    ELSE ROUND((COALESCE(season_recent.season_current_avg_daily, 0) / sales.avg_daily_sales)::numeric, 3)
                END AS seasonality_factor,

                CASE
                    WHEN sales.avg_daily_sales IS NULL OR sales.avg_daily_sales = 0 THEN 1
                    ELSE ROUND(
                        LEAST(
                            1.5,
                            GREATEST(
                                0.7,
                                COALESCE(season_recent.season_current_avg_daily, sales.avg_daily_sales)
                                / NULLIF(sales.avg_daily_sales, 0)
                            )
                        )::numeric,
                        3
                    )
                END AS seasonality_order_factor,

                CASE
                    WHEN sales.avg_daily_sales IS NULL OR sales.avg_daily_sales = 0 THEN 0
                    ELSE ROUND(
                        (
                            sales.avg_daily_sales
                            * LEAST(
                                1.5,
                                GREATEST(
                                    0.7,
                                    COALESCE(season_recent.season_current_avg_daily, sales.avg_daily_sales)
                                    / NULLIF(sales.avg_daily_sales, 0)
                                )
                            )
                        )::numeric,
                        3
                    )
                END AS adjusted_avg_daily_sales,

                CASE
                    WHEN sales.avg_daily_sales IS NULL OR sales.avg_daily_sales = 0 THEN 'no_sales'
                    WHEN (COALESCE(season_recent.season_current_avg_daily, 0) / sales.avg_daily_sales) >= 1.5 THEN 'season_peak'
                    WHEN (COALESCE(season_recent.season_current_avg_daily, 0) / sales.avg_daily_sales) <= 0.6 THEN 'season_low'
                    ELSE 'normal'
                END AS seasonality_status,

                stock.snapshot_date

            FROM stock
            LEFT JOIN sales
                ON sales.sku = stock.sku
               AND sales.warehouse_id = stock.warehouse_id
            LEFT JOIN season_recent
                ON season_recent.sku = stock.sku
               AND season_recent.warehouse_id = stock.warehouse_id
            LEFT JOIN products
                ON products.sku = stock.sku
            LEFT JOIN abc
                ON abc.sku = stock.sku
            LEFT JOIN xyz
                ON xyz.sku = stock.sku
            WHERE (CAST(:manager_id AS text) IS NULL OR products.manager_id = CAST(:manager_id AS text))
              AND (CAST(:supplier_id AS text) IS NULL OR products.supplier_id = CAST(:supplier_id AS text))
              AND (
                    CAST(:parent_id AS text) IS NULL
                    OR products.parent_id = CAST(:parent_id AS text)
                    OR products.parent_path_ids = CAST(:parent_id AS text)
                    OR products.parent_path_ids LIKE CAST(:parent_id AS text) || '/%'
                    OR products.parent_path_ids LIKE '%/' || CAST(:parent_id AS text) || '/%'
                    OR products.parent_path_ids LIKE '%/' || CAST(:parent_id AS text)
                  )
        ),
        final AS (
            SELECT
                calc.*,
                CASE
                    WHEN is_dead_stock THEN 'DEAD_STOCK'
                    WHEN is_overstock THEN 'OVERSTOCK'
                    WHEN recommended_qty > 0 THEN 'BUY'
                    ELSE 'HOLD'
                END AS purchase_action,

            CASE
                WHEN is_dead_stock
                    THEN 'Продаж давно не было, при этом остаток есть. Товар похож на мертвый остаток, закупку делать не нужно.'

                WHEN is_overstock
                    THEN 'Остаток значительно выше целевого запаса относительно текущих продаж. Закупку лучше остановить и проверить излишек.'

                WHEN recommended_qty > 0 AND stock_risk = 'critical' AND seasonality_status = 'season_peak'
                    THEN 'Критический остаток и сезонный рост спроса. Заказ увеличен с учетом сезонности, рекомендуется срочная закупка.'

                WHEN recommended_qty > 0 AND stock_risk = 'critical' AND seasonality_status = 'season_low'
                    THEN 'Остаток критически низкий, но текущий спрос ниже среднего. Заказ снижен сезонным коэффициентом, закупку стоит проверить вручную.'

                WHEN recommended_qty > 0 AND stock_risk = 'critical'
                    THEN 'Остаток критически низкий. Рекомендуется пополнить запас.'

                WHEN recommended_qty > 0 AND seasonality_status = 'season_peak'
                    THEN 'Спрос за последние дни выше обычного. Заказ увеличен с учетом сезонного роста.'

                WHEN recommended_qty > 0 AND seasonality_status = 'season_low'
                    THEN 'Текущий спрос ниже среднего. Заказ снижен сезонным коэффициентом, но запас ниже целевого уровня.'

                WHEN recommended_qty > 0 AND abc_class = 'A'
                    THEN 'Товар класса A с недостаточным запасом. Рекомендуется пополнение, так как товар важен по объему продаж.'

                WHEN recommended_qty > 0
                    THEN 'Запас ниже целевого уровня. Рекомендуется закупка.'

                WHEN seasonality_status = 'season_low'
                    THEN 'Текущий спрос ниже среднего. Срочная закупка не требуется.'

                ELSE 'Запас достаточный, срочная закупка не требуется.'
            END AS ai_explanation
            FROM calc
        )
        SELECT *
        FROM final
        WHERE (CAST(:only_recommended AS boolean) = false OR recommended_qty > 0)
          AND (CAST(:action AS text) IS NULL OR purchase_action = CAST(:action AS text))
        ORDER BY recommended_qty DESC, stock_days ASC NULLS LAST
        LIMIT :limit
    """)

    result = await db.execute(
        sql,
        {
            "days": days,
            "target_stock_days": target_stock_days,
            "overstock_factor": overstock_factor,
            "dead_stock_days": dead_stock_days,
            "season_recent_days": season_recent_days,
            "limit": limit,
            "warehouse_id": warehouse_id,
            "parent_id": parent_id,
            "manager_id": manager_id,
            "supplier_id": supplier_id,
            "only_recommended": only_recommended,
            "action": action,
            "sort": sort,
        },
    )

    return [dict(row._mapping) for row in result]


@router.get("/reorder_total")
async def reorder_total(
    days: int = Query(default=180, ge=1, le=730),
    lead_time_days: int = Query(default=3, ge=0, le=365),
    safety_days: int = Query(default=7, ge=0, le=365),
    overstock_factor: float = Query(default=1.5, ge=1, le=10),
    dead_stock_days: int = Query(default=60, ge=1, le=3650),
    season_recent_days: int = Query(default=30, ge=7, le=180),
    limit: int = Query(default=500, ge=1, le=5000),
    parent_id: str | None = Query(default=None),
    manager_id: str | None = Query(default=None),
    supplier_id: str | None = Query(default=None),
    only_recommended: bool = Query(default=False),
    action: str | None = Query(default=None),
    sort: str = Query(default="most_needed"),
    db: AsyncSession = Depends(get_db),
):
    target_stock_days = lead_time_days + safety_days

    sql = text("""
        WITH sales AS (
            SELECT
                sku,
                SUM(qty) AS total_sales,
                COUNT(DISTINCT date) AS sales_days_count,
                MAX(date) AS last_sale_date,
                SUM(qty) / CAST(:days AS numeric) AS avg_daily_sales
            FROM sales_daily
            WHERE date >= CURRENT_DATE - (:days * INTERVAL '1 day')
            GROUP BY sku
        ),
        season_recent AS (
            SELECT
                sku,
                SUM(qty) AS season_current_qty,
                SUM(qty) / CAST(:season_recent_days AS numeric) AS season_current_avg_daily
            FROM sales_daily
            WHERE date >= CURRENT_DATE - (:season_recent_days * INTERVAL '1 day')
            GROUP BY sku
        ),
        stock AS (
            SELECT
                sku,
                MAX(sku_name) AS sku_name,
                SUM(qty) AS current_stock,
                MAX(snapshot_date) AS snapshot_date
            FROM (
                SELECT DISTINCT ON (sku, warehouse_id)
                    sku,
                    warehouse_id,
                    sku_name,
                    qty,
                    snapshot_date
                FROM inventory_daily
                ORDER BY sku, warehouse_id, snapshot_date DESC
            ) s
            GROUP BY sku
        ),
        abc_source AS (
            SELECT
                sku,
                SUM(qty) AS total_sales
            FROM sales_daily
            WHERE date >= CURRENT_DATE - (:days * INTERVAL '1 day')
            GROUP BY sku
        ),
        abc_ranked AS (
            SELECT
                sku,
                total_sales,
                SUM(total_sales) OVER () AS grand_total,
                SUM(total_sales) OVER (
                    ORDER BY total_sales DESC
                    ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW
                ) AS cumulative_total
            FROM abc_source
        ),
        abc AS (
            SELECT
                sku,
                CASE
                    WHEN cumulative_total / NULLIF(grand_total, 0) <= 0.80 THEN 'A'
                    WHEN cumulative_total / NULLIF(grand_total, 0) <= 0.95 THEN 'B'
                    ELSE 'C'
                END AS abc_class
            FROM abc_ranked
        ),
        xyz AS (
            SELECT
                sku,
                CASE
                    WHEN COUNT(*) <= 2 THEN 'Z'
                    WHEN STDDEV_POP(qty) / NULLIF(AVG(qty), 0) <= 0.5 THEN 'X'
                    WHEN STDDEV_POP(qty) / NULLIF(AVG(qty), 0) <= 1.0 THEN 'Y'
                    ELSE 'Z'
                END AS xyz_class
            FROM (
                SELECT
                    sku,
                    date,
                    SUM(qty) AS qty
                FROM sales_daily
                WHERE date >= CURRENT_DATE - (:days * INTERVAL '1 day')
                GROUP BY sku, date
            ) d
            GROUP BY sku
        ),
        calc AS (
            SELECT
                stock.sku,
                COALESCE(products.sku_name, stock.sku_name) AS sku_name,
                products.parent_id,
                products.parent_name,
                products.parent_path,
                products.parent_path_ids,
                products.manager_id,
                products.manager_name,
                products.supplier_id,
                products.supplier_name,

                abc.abc_class,
                xyz.xyz_class,
                COALESCE(abc.abc_class, '') || COALESCE(xyz.xyz_class, '') AS abc_xyz_class,

                stock.current_stock,
                ROUND(COALESCE(sales.avg_daily_sales, 0)::numeric, 2) AS avg_daily_sales,
                ROUND(COALESCE(sales.total_sales, 0)::numeric, 3) AS total_sales,
                COALESCE(sales.sales_days_count, 0) AS sales_days_count,
                sales.last_sale_date,

                CASE
                    WHEN sales.avg_daily_sales IS NULL OR sales.avg_daily_sales = 0 THEN NULL
                    ELSE ROUND((stock.current_stock / sales.avg_daily_sales)::numeric, 2)
                END AS stock_days,

                CAST(:target_stock_days AS numeric) AS target_stock_days,

                CASE
                    WHEN sales.avg_daily_sales IS NULL OR sales.avg_daily_sales = 0 THEN 0
                    WHEN COALESCE(sales.sales_days_count, 0) <= 2 THEN 0
                    ELSE CEIL(
                        GREATEST(
                            0,
                            (
                                CAST(:target_stock_days AS numeric)
                                * sales.avg_daily_sales
                                * LEAST(
                                    1.5,
                                    GREATEST(
                                        0.7,
                                        COALESCE(season_recent.season_current_avg_daily, sales.avg_daily_sales)
                                        / NULLIF(sales.avg_daily_sales, 0)
                                    )
                                )
                            ) - stock.current_stock
                        )
                    )
                END AS recommended_qty,

                CASE
                    WHEN COALESCE(sales.total_sales, 0) = 0 THEN 'dead'
                    WHEN COALESCE(sales.sales_days_count, 0) <= 2 THEN 'rare'
                    WHEN COALESCE(sales.sales_days_count, 0) >= 30 THEN 'fast'
                    ELSE 'regular'
                END AS demand_status,

                CASE
                    WHEN sales.avg_daily_sales IS NULL OR sales.avg_daily_sales = 0 THEN 'no_sales'
                    WHEN (stock.current_stock / sales.avg_daily_sales) < 3 THEN 'critical'
                    WHEN (stock.current_stock / sales.avg_daily_sales) < CAST(:target_stock_days AS numeric) THEN 'warning'
                    ELSE 'normal'
                END AS stock_risk,

                CASE
                    WHEN sales.avg_daily_sales IS NULL OR sales.avg_daily_sales = 0
                        THEN 'no_sales_do_not_order'
                    WHEN COALESCE(sales.sales_days_count, 0) <= 2
                         AND (stock.current_stock / sales.avg_daily_sales) < CAST(:target_stock_days AS numeric)
                        THEN 'rare_demand_check_manually'
                    WHEN COALESCE(sales.sales_days_count, 0) >= 30
                         AND (stock.current_stock / sales.avg_daily_sales) < CAST(:target_stock_days AS numeric)
                        THEN 'low_stock_fast_demand'
                    WHEN (stock.current_stock / sales.avg_daily_sales) < CAST(:target_stock_days AS numeric)
                        THEN 'low_stock_regular_demand'
                    ELSE 'normal_stock'
                END AS recommendation_reason,

                CASE
                    WHEN sales.avg_daily_sales IS NULL OR sales.avg_daily_sales = 0 THEN FALSE
                    WHEN (stock.current_stock / sales.avg_daily_sales) > (CAST(:target_stock_days AS numeric) * CAST(:overstock_factor AS numeric)) THEN TRUE
                    ELSE FALSE
                END AS is_overstock,

                CASE
                    WHEN stock.current_stock > 0
                     AND (
                        sales.last_sale_date IS NULL
                        OR sales.last_sale_date < CURRENT_DATE - (:dead_stock_days * INTERVAL '1 day')
                     )
                    THEN TRUE
                    ELSE FALSE
                END AS is_dead_stock,

                ROUND(COALESCE(season_recent.season_current_qty, 0)::numeric, 3) AS season_current_qty,
                ROUND(COALESCE(season_recent.season_current_avg_daily, 0)::numeric, 3) AS season_current_avg_daily,

                CASE
                    WHEN sales.avg_daily_sales IS NULL OR sales.avg_daily_sales = 0 THEN NULL
                    ELSE ROUND((COALESCE(season_recent.season_current_avg_daily, 0) / sales.avg_daily_sales)::numeric, 3)
                END AS seasonality_factor,

                CASE
                    WHEN sales.avg_daily_sales IS NULL OR sales.avg_daily_sales = 0 THEN 1
                    ELSE ROUND(
                        LEAST(
                            1.5,
                            GREATEST(
                                0.7,
                                COALESCE(season_recent.season_current_avg_daily, sales.avg_daily_sales)
                                / NULLIF(sales.avg_daily_sales, 0)
                            )
                        )::numeric,
                        3
                    )
                END AS seasonality_order_factor,

                CASE
                    WHEN sales.avg_daily_sales IS NULL OR sales.avg_daily_sales = 0 THEN 0
                    ELSE ROUND(
                        (
                            sales.avg_daily_sales
                            * LEAST(
                                1.5,
                                GREATEST(
                                    0.7,
                                    COALESCE(season_recent.season_current_avg_daily, sales.avg_daily_sales)
                                    / NULLIF(sales.avg_daily_sales, 0)
                                )
                            )
                        )::numeric,
                        3
                    )
                END AS adjusted_avg_daily_sales,

                CASE
                    WHEN sales.avg_daily_sales IS NULL OR sales.avg_daily_sales = 0 THEN 'no_sales'
                    WHEN (COALESCE(season_recent.season_current_avg_daily, 0) / sales.avg_daily_sales) >= 1.5 THEN 'season_peak'
                    WHEN (COALESCE(season_recent.season_current_avg_daily, 0) / sales.avg_daily_sales) <= 0.6 THEN 'season_low'
                    ELSE 'normal'
                END AS seasonality_status,

                stock.snapshot_date

            FROM stock
            LEFT JOIN sales ON sales.sku = stock.sku
            LEFT JOIN season_recent ON season_recent.sku = stock.sku
            LEFT JOIN products ON products.sku = stock.sku
            LEFT JOIN abc ON abc.sku = stock.sku
            LEFT JOIN xyz ON xyz.sku = stock.sku
            WHERE (CAST(:manager_id AS text) IS NULL OR products.manager_id = CAST(:manager_id AS text))
              AND (CAST(:supplier_id AS text) IS NULL OR products.supplier_id = CAST(:supplier_id AS text))
              AND (
                    CAST(:parent_id AS text) IS NULL
                    OR products.parent_id = CAST(:parent_id AS text)
                    OR products.parent_path_ids = CAST(:parent_id AS text)
                    OR products.parent_path_ids LIKE CAST(:parent_id AS text) || '/%'
                    OR products.parent_path_ids LIKE '%/' || CAST(:parent_id AS text) || '/%'
                    OR products.parent_path_ids LIKE '%/' || CAST(:parent_id AS text)
                  )
        ),
        final AS (
            SELECT
                calc.*,
                CASE
                    WHEN is_dead_stock THEN 'DEAD_STOCK'
                    WHEN is_overstock THEN 'OVERSTOCK'
                    WHEN recommended_qty > 0 THEN 'BUY'
                    ELSE 'HOLD'
                END AS purchase_action,

            CASE
                WHEN is_dead_stock
                    THEN 'Продаж давно не было, при этом остаток есть. Товар похож на мертвый остаток, закупку делать не нужно.'

                WHEN is_overstock
                    THEN 'Остаток значительно выше целевого запаса относительно текущих продаж. Закупку лучше остановить и проверить излишек.'

                WHEN recommended_qty > 0 AND stock_risk = 'critical' AND seasonality_status = 'season_peak'
                    THEN 'Критический остаток и сезонный рост спроса. Заказ увеличен с учетом сезонности, рекомендуется срочная закупка.'

                WHEN recommended_qty > 0 AND stock_risk = 'critical' AND seasonality_status = 'season_low'
                    THEN 'Остаток критически низкий, но текущий спрос ниже среднего. Заказ снижен сезонным коэффициентом, закупку стоит проверить вручную.'

                WHEN recommended_qty > 0 AND stock_risk = 'critical'
                    THEN 'Остаток критически низкий. Рекомендуется пополнить запас.'

                WHEN recommended_qty > 0 AND seasonality_status = 'season_peak'
                    THEN 'Спрос за последние дни выше обычного. Заказ увеличен с учетом сезонного роста.'

                WHEN recommended_qty > 0 AND seasonality_status = 'season_low'
                    THEN 'Текущий спрос ниже среднего. Заказ снижен сезонным коэффициентом, но запас ниже целевого уровня.'

                WHEN recommended_qty > 0 AND abc_class = 'A'
                    THEN 'Товар класса A с недостаточным запасом. Рекомендуется пополнение, так как товар важен по объему продаж.'

                WHEN recommended_qty > 0
                    THEN 'Запас ниже целевого уровня. Рекомендуется закупка.'

                WHEN seasonality_status = 'season_low'
                    THEN 'Текущий спрос ниже среднего. Срочная закупка не требуется.'

                ELSE 'Запас достаточный, срочная закупка не требуется.'
            END AS ai_explanation
            FROM calc
        )
        SELECT *
        FROM final
        WHERE (CAST(:only_recommended AS boolean) = false OR recommended_qty > 0)
          AND (CAST(:action AS text) IS NULL OR purchase_action = CAST(:action AS text))
        ORDER BY recommended_qty DESC
        LIMIT :limit
    """)

    result = await db.execute(
        sql,
        {
            "days": days,
            "target_stock_days": target_stock_days,
            "overstock_factor": overstock_factor,
            "dead_stock_days": dead_stock_days,
            "season_recent_days": season_recent_days,
            "limit": limit,
            "parent_id": parent_id,
            "manager_id": manager_id,
            "supplier_id": supplier_id,
            "only_recommended": only_recommended,
            "action": action,
            "sort": sort,
        },
    )

    return [dict(row._mapping) for row in result]




@router.get("/overstock")
async def overstock_analysis(
    days: int = Query(default=180, ge=1, le=730),
    lead_time_days: int = Query(default=3, ge=0, le=365),
    safety_days: int = Query(default=7, ge=0, le=365),
    overstock_factor: float = Query(default=1.5, ge=1, le=10),
    limit: int = Query(default=500, ge=1, le=5000),
    warehouse_id: str | None = Query(default=None),
    parent_id: str | None = Query(default=None),
    manager_id: str | None = Query(default=None),
    supplier_id: str | None = Query(default=None),
    db: AsyncSession = Depends(get_db),
):
    target_stock_days = lead_time_days + safety_days

    sql = text("""
        WITH sales AS (
            SELECT
                sku,
                warehouse_id,
                SUM(qty) AS total_sales,
                COUNT(DISTINCT date) AS sales_days_count,
                MAX(date) AS last_sale_date,
                SUM(qty) / CAST(:days AS numeric) AS avg_daily_sales
            FROM sales_daily
            WHERE date >= CURRENT_DATE - (:days * INTERVAL '1 day')
              AND (CAST(:warehouse_id AS text) IS NULL OR warehouse_id = CAST(:warehouse_id AS text))
            GROUP BY sku, warehouse_id
        ),
        stock AS (
            SELECT DISTINCT ON (sku, warehouse_id)
                sku,
                warehouse_id,
                sku_name,
                warehouse_name,
                qty AS current_stock,
                snapshot_date
            FROM inventory_daily
            WHERE (CAST(:warehouse_id AS text) IS NULL OR warehouse_id = CAST(:warehouse_id AS text))
            ORDER BY sku, warehouse_id, snapshot_date DESC
        ),
        calc AS (
            SELECT
                stock.sku,
                COALESCE(products.sku_name, stock.sku_name) AS sku_name,
                stock.warehouse_id,
                stock.warehouse_name,

                products.parent_id,
                products.parent_name,
                products.parent_path,
                products.parent_path_ids,
                products.manager_id,
                products.manager_name,
                products.supplier_id,
                products.supplier_name,

                stock.current_stock,
                ROUND(COALESCE(sales.avg_daily_sales, 0)::numeric, 2) AS avg_daily_sales,
                ROUND(COALESCE(sales.total_sales, 0)::numeric, 3) AS total_sales,
                COALESCE(sales.sales_days_count, 0) AS sales_days_count,
                sales.last_sale_date,

                CASE
                    WHEN sales.avg_daily_sales IS NULL OR sales.avg_daily_sales = 0 THEN NULL
                    ELSE ROUND((stock.current_stock / sales.avg_daily_sales)::numeric, 2)
                END AS stock_days,

                CAST(:target_stock_days AS numeric) AS target_stock_days,

                TRUE AS is_overstock,
                FALSE AS is_dead_stock,
                'OVERSTOCK' AS purchase_action,

                'Остаток значительно выше целевого запаса относительно текущих продаж. Закупку лучше остановить и проверить излишек.' AS ai_explanation,

                stock.snapshot_date

            FROM stock
            JOIN sales
                ON sales.sku = stock.sku
               AND sales.warehouse_id = stock.warehouse_id
            LEFT JOIN products
                ON products.sku = stock.sku
            WHERE stock.current_stock > 0
              AND sales.avg_daily_sales > 0
              AND (stock.current_stock / sales.avg_daily_sales) > (CAST(:target_stock_days AS numeric) * CAST(:overstock_factor AS numeric))
              AND (CAST(:manager_id AS text) IS NULL OR products.manager_id = CAST(:manager_id AS text))
              AND (CAST(:supplier_id AS text) IS NULL OR products.supplier_id = CAST(:supplier_id AS text))
              AND (
                    CAST(:parent_id AS text) IS NULL
                    OR products.parent_id = CAST(:parent_id AS text)
                    OR products.parent_path_ids = CAST(:parent_id AS text)
                    OR products.parent_path_ids LIKE CAST(:parent_id AS text) || '/%'
                    OR products.parent_path_ids LIKE '%/' || CAST(:parent_id AS text) || '/%'
                    OR products.parent_path_ids LIKE '%/' || CAST(:parent_id AS text)
                  )
        )
        SELECT *
        FROM calc
        ORDER BY stock_days DESC NULLS LAST
        LIMIT :limit
    """)

    result = await db.execute(
        sql,
        {
            "days": days,
            "target_stock_days": target_stock_days,
            "overstock_factor": overstock_factor,
            "limit": limit,
            "warehouse_id": warehouse_id,
            "parent_id": parent_id,
            "manager_id": manager_id,
            "supplier_id": supplier_id,
        },
    )

    return [dict(row._mapping) for row in result]


@router.get("/abc")
async def abc_analysis(
    days: int = Query(default=180, ge=1, le=730),
    limit: int = Query(default=5000, ge=1, le=50000),
    parent_id: str | None = Query(default=None),
    manager_id: str | None = Query(default=None),
    supplier_id: str | None = Query(default=None),
    db: AsyncSession = Depends(get_db),
):
    sql = text("""
        WITH sales AS (
            SELECT
                sku,
                SUM(qty) AS total_sales
            FROM sales_daily
            WHERE date >= CURRENT_DATE - (:days * INTERVAL '1 day')
            GROUP BY sku
        ),
        joined AS (
            SELECT
                sales.sku,
                products.sku_name,
                products.parent_id,
                products.parent_name,
                products.parent_path,
                products.parent_path_ids,
                products.manager_id,
                products.manager_name,
                products.supplier_id,
                products.supplier_name,
                sales.total_sales
            FROM sales
            LEFT JOIN products
                ON products.sku = sales.sku
            WHERE (CAST(:manager_id AS text) IS NULL OR products.manager_id = CAST(:manager_id AS text))
              AND (CAST(:supplier_id AS text) IS NULL OR products.supplier_id = CAST(:supplier_id AS text))
              AND (
                    CAST(:parent_id AS text) IS NULL
                    OR products.parent_id = CAST(:parent_id AS text)
                    OR products.parent_path_ids = CAST(:parent_id AS text)
                    OR products.parent_path_ids LIKE CAST(:parent_id AS text) || '/%'
                    OR products.parent_path_ids LIKE '%/' || CAST(:parent_id AS text) || '/%'
                    OR products.parent_path_ids LIKE '%/' || CAST(:parent_id AS text)
                  )
        ),
        ranked AS (
            SELECT
                *,
                SUM(total_sales) OVER () AS grand_total,
                SUM(total_sales) OVER (
                    ORDER BY total_sales DESC
                    ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW
                ) AS cumulative_total
            FROM joined
        )
        SELECT
            sku,
            sku_name,
            parent_id,
            parent_name,
            parent_path,
            manager_id,
            manager_name,
            supplier_id,
            supplier_name,
            ROUND(total_sales::numeric, 3) AS total_sales,
            ROUND((total_sales / NULLIF(grand_total, 0) * 100)::numeric, 2) AS sales_share_percent,
            ROUND((cumulative_total / NULLIF(grand_total, 0) * 100)::numeric, 2) AS cumulative_percent,
            CASE
                WHEN cumulative_total / NULLIF(grand_total, 0) <= 0.80 THEN 'A'
                WHEN cumulative_total / NULLIF(grand_total, 0) <= 0.95 THEN 'B'
                ELSE 'C'
            END AS abc_class
        FROM ranked
        ORDER BY total_sales DESC
        LIMIT :limit
    """)

    result = await db.execute(
        sql,
        {
            "days": days,
            "limit": limit,
            "parent_id": parent_id,
            "manager_id": manager_id,
            "supplier_id": supplier_id,
        },
    )

    return [dict(row._mapping) for row in result]


@router.get("/xyz")
async def xyz_analysis(
    days: int = Query(default=180, ge=30, le=730),
    limit: int = Query(default=5000, ge=1, le=50000),
    parent_id: str | None = Query(default=None),
    manager_id: str | None = Query(default=None),
    supplier_id: str | None = Query(default=None),
    db: AsyncSession = Depends(get_db),
):
    sql = text("""
        WITH daily AS (
            SELECT
                sku,
                date,
                SUM(qty) AS qty
            FROM sales_daily
            WHERE date >= CURRENT_DATE - (:days * INTERVAL '1 day')
            GROUP BY sku, date
        ),
        stats AS (
            SELECT
                sku,
                AVG(qty) AS avg_qty,
                STDDEV_POP(qty) AS stddev_qty,
                SUM(qty) AS total_sales,
                COUNT(*) AS sales_days_count,
                MAX(date) AS last_sale_date
            FROM daily
            GROUP BY sku
        ),
        joined AS (
            SELECT
                stats.sku,
                products.sku_name,
                products.parent_id,
                products.parent_name,
                products.parent_path,
                products.parent_path_ids,
                products.manager_id,
                products.manager_name,
                products.supplier_id,
                products.supplier_name,
                stats.total_sales,
                stats.sales_days_count,
                stats.last_sale_date,
                stats.avg_qty,
                stats.stddev_qty,
                CASE
                    WHEN stats.avg_qty IS NULL OR stats.avg_qty = 0 THEN NULL
                    ELSE stats.stddev_qty / stats.avg_qty
                END AS variation_coeff
            FROM stats
            LEFT JOIN products
                ON products.sku = stats.sku
            WHERE (CAST(:manager_id AS text) IS NULL OR products.manager_id = CAST(:manager_id AS text))
              AND (CAST(:supplier_id AS text) IS NULL OR products.supplier_id = CAST(:supplier_id AS text))
              AND (
                    CAST(:parent_id AS text) IS NULL
                    OR products.parent_id = CAST(:parent_id AS text)
                    OR products.parent_path_ids = CAST(:parent_id AS text)
                    OR products.parent_path_ids LIKE CAST(:parent_id AS text) || '/%'
                    OR products.parent_path_ids LIKE '%/' || CAST(:parent_id AS text) || '/%'
                    OR products.parent_path_ids LIKE '%/' || CAST(:parent_id AS text)
                  )
        )
        SELECT
            sku,
            sku_name,
            parent_id,
            parent_name,
            parent_path,
            manager_id,
            manager_name,
            supplier_id,
            supplier_name,
            ROUND(total_sales::numeric, 3) AS total_sales,
            sales_days_count,
            last_sale_date,
            ROUND(avg_qty::numeric, 3) AS avg_qty,
            ROUND(stddev_qty::numeric, 3) AS stddev_qty,
            ROUND(variation_coeff::numeric, 3) AS variation_coeff,
            CASE
                WHEN sales_days_count <= 2 THEN 'Z'
                WHEN variation_coeff <= 0.5 THEN 'X'
                WHEN variation_coeff <= 1.0 THEN 'Y'
                ELSE 'Z'
            END AS xyz_class
        FROM joined
        ORDER BY xyz_class, total_sales DESC
        LIMIT :limit
    """)

    result = await db.execute(
        sql,
        {
            "days": days,
            "limit": limit,
            "parent_id": parent_id,
            "manager_id": manager_id,
            "supplier_id": supplier_id,
        },
    )

    return [dict(row._mapping) for row in result]


@router.get("/abc_xyz")
async def abc_xyz_analysis(
    days: int = Query(default=180, ge=30, le=730),
    limit: int = Query(default=5000, ge=1, le=50000),
    parent_id: str | None = Query(default=None),
    manager_id: str | None = Query(default=None),
    supplier_id: str | None = Query(default=None),
    db: AsyncSession = Depends(get_db),
):
    sql = text("""
        WITH sales_total AS (
            SELECT
                sku,
                SUM(qty) AS total_sales
            FROM sales_daily
            WHERE date >= CURRENT_DATE - (:days * INTERVAL '1 day')
            GROUP BY sku
        ),
        abc_ranked AS (
            SELECT
                sku,
                total_sales,
                SUM(total_sales) OVER () AS grand_total,
                SUM(total_sales) OVER (
                    ORDER BY total_sales DESC
                    ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW
                ) AS cumulative_total
            FROM sales_total
        ),
        abc AS (
            SELECT
                sku,
                total_sales,
                CASE
                    WHEN cumulative_total / NULLIF(grand_total, 0) <= 0.80 THEN 'A'
                    WHEN cumulative_total / NULLIF(grand_total, 0) <= 0.95 THEN 'B'
                    ELSE 'C'
                END AS abc_class
            FROM abc_ranked
        ),
        daily AS (
            SELECT
                sku,
                date,
                SUM(qty) AS qty
            FROM sales_daily
            WHERE date >= CURRENT_DATE - (:days * INTERVAL '1 day')
            GROUP BY sku, date
        ),
        xyz AS (
            SELECT
                sku,
                CASE
                    WHEN COUNT(*) <= 2 THEN 'Z'
                    WHEN STDDEV_POP(qty) / NULLIF(AVG(qty), 0) <= 0.5 THEN 'X'
                    WHEN STDDEV_POP(qty) / NULLIF(AVG(qty), 0) <= 1.0 THEN 'Y'
                    ELSE 'Z'
                END AS xyz_class
            FROM daily
            GROUP BY sku
        )
        SELECT
            abc.sku,
            products.sku_name,
            products.parent_id,
            products.parent_name,
            products.parent_path,
            products.manager_id,
            products.manager_name,
            products.supplier_id,
            products.supplier_name,
            ROUND(abc.total_sales::numeric, 3) AS total_sales,
            abc.abc_class,
            xyz.xyz_class,
            abc.abc_class || xyz.xyz_class AS abc_xyz_class
        FROM abc
        LEFT JOIN xyz
            ON xyz.sku = abc.sku
        LEFT JOIN products
            ON products.sku = abc.sku
        WHERE (CAST(:manager_id AS text) IS NULL OR products.manager_id = CAST(:manager_id AS text))
          AND (CAST(:supplier_id AS text) IS NULL OR products.supplier_id = CAST(:supplier_id AS text))
          AND (
                CAST(:parent_id AS text) IS NULL
                OR products.parent_id = CAST(:parent_id AS text)
                OR products.parent_path_ids = CAST(:parent_id AS text)
                OR products.parent_path_ids LIKE CAST(:parent_id AS text) || '/%'
                OR products.parent_path_ids LIKE '%/' || CAST(:parent_id AS text) || '/%'
                OR products.parent_path_ids LIKE '%/' || CAST(:parent_id AS text)
              )
        ORDER BY abc.abc_class, xyz.xyz_class, abc.total_sales DESC
        LIMIT :limit
    """)

    result = await db.execute(
        sql,
        {
            "days": days,
            "limit": limit,
            "parent_id": parent_id,
            "manager_id": manager_id,
            "supplier_id": supplier_id,
        },
    )

    return [dict(row._mapping) for row in result]

@router.get("/dead_stock")
async def dead_stock(
    days: int = Query(default=180, ge=1, le=730),
    dead_stock_days: int = Query(default=60, ge=1, le=3650),
    limit: int = Query(default=500, ge=1, le=5000),
    warehouse_id: str | None = Query(default=None),
    parent_id: str | None = Query(default=None),
    manager_id: str | None = Query(default=None),
    supplier_id: str | None = Query(default=None),
    db: AsyncSession = Depends(get_db),
):
    sql = text("""
        WITH sales AS (
            SELECT
                sku,
                warehouse_id,
                MAX(date) AS last_sale_date
            FROM sales_daily
            WHERE date >= CURRENT_DATE - (:days * INTERVAL '1 day')
              AND (CAST(:warehouse_id AS text) IS NULL OR warehouse_id = CAST(:warehouse_id AS text))
            GROUP BY sku, warehouse_id
        ),
        stock AS (
            SELECT DISTINCT ON (sku, warehouse_id)
                sku,
                warehouse_id,
                sku_name,
                warehouse_name,
                qty AS current_stock,
                snapshot_date
            FROM inventory_daily
            WHERE qty > 0
              AND (CAST(:warehouse_id AS text) IS NULL OR warehouse_id = CAST(:warehouse_id AS text))
            ORDER BY sku, warehouse_id, snapshot_date DESC
        )
        SELECT
            stock.sku,
            stock.sku_name,
            stock.warehouse_id,
            stock.warehouse_name,
            stock.current_stock,
            sales.last_sale_date,
            stock.snapshot_date,

            'DEAD_STOCK' AS purchase_action,

            CASE
                WHEN sales.last_sale_date IS NULL
                    THEN 'Продаж за выбранный период не было. Товар является неликвидом.'
                ELSE 'Продаж давно не было, остаток заморожен в запасах.'
            END AS ai_explanation

        FROM stock
        LEFT JOIN sales
            ON sales.sku = stock.sku
           AND sales.warehouse_id = stock.warehouse_id

        LEFT JOIN products
            ON products.sku = stock.sku

        WHERE (
                sales.last_sale_date IS NULL
                OR sales.last_sale_date < CURRENT_DATE - (:dead_stock_days * INTERVAL '1 day')
              )

          AND (CAST(:manager_id AS text) IS NULL OR products.manager_id = CAST(:manager_id AS text))
          AND (CAST(:supplier_id AS text) IS NULL OR products.supplier_id = CAST(:supplier_id AS text))

          AND (
                CAST(:parent_id AS text) IS NULL
                OR products.parent_id = CAST(:parent_id AS text)
                OR products.parent_path_ids = CAST(:parent_id AS text)
                OR products.parent_path_ids LIKE CAST(:parent_id AS text) || '/%'
                OR products.parent_path_ids LIKE '%/' || CAST(:parent_id AS text) || '/%'
                OR products.parent_path_ids LIKE '%/' || CAST(:parent_id AS text)
              )

        ORDER BY stock.current_stock DESC
        LIMIT :limit
    """)

    result = await db.execute(
        sql,
        {
            "days": days,
            "dead_stock_days": dead_stock_days,
            "limit": limit,
            "warehouse_id": warehouse_id,
            "parent_id": parent_id,
            "manager_id": manager_id,
            "supplier_id": supplier_id,
        },
    )

    return [dict(row._mapping) for row in result]


@router.get("/seasonality")
async def seasonality_analysis(
    days: int = Query(default=180, ge=30, le=730),
    season_recent_days: int = Query(default=30, ge=7, le=180),
    limit: int = Query(default=500, ge=1, le=5000),
    warehouse_id: str | None = Query(default=None),
    parent_id: str | None = Query(default=None),
    manager_id: str | None = Query(default=None),
    supplier_id: str | None = Query(default=None),
    db: AsyncSession = Depends(get_db),
):
    sql = text("""
        WITH base_sales AS (
            SELECT
                sku,
                warehouse_id,
                SUM(qty) AS total_sales,
                COUNT(DISTINCT date) AS sales_days_count,
                MAX(date) AS last_sale_date,
                SUM(qty) / CAST(:days AS numeric) AS avg_daily_sales
            FROM sales_daily
            WHERE date >= CURRENT_DATE - (:days * INTERVAL '1 day')
              AND (CAST(:warehouse_id AS text) IS NULL OR warehouse_id = CAST(:warehouse_id AS text))
            GROUP BY sku, warehouse_id
        ),
        recent_sales AS (
            SELECT
                sku,
                warehouse_id,
                SUM(qty) AS season_current_qty,
                SUM(qty) / CAST(:season_recent_days AS numeric) AS season_current_avg_daily
            FROM sales_daily
            WHERE date >= CURRENT_DATE - (:season_recent_days * INTERVAL '1 day')
              AND (CAST(:warehouse_id AS text) IS NULL OR warehouse_id = CAST(:warehouse_id AS text))
            GROUP BY sku, warehouse_id
        ),
        stock AS (
            SELECT DISTINCT ON (sku, warehouse_id)
                sku,
                warehouse_id,
                sku_name,
                warehouse_name,
                qty AS current_stock,
                snapshot_date
            FROM inventory_daily
            WHERE (CAST(:warehouse_id AS text) IS NULL OR warehouse_id = CAST(:warehouse_id AS text))
            ORDER BY sku, warehouse_id, snapshot_date DESC
        )
        SELECT
            stock.sku,
            COALESCE(products.sku_name, stock.sku_name) AS sku_name,
            stock.warehouse_id,
            stock.warehouse_name,
            products.parent_id,
            products.parent_name,
            products.parent_path,
            products.parent_path_ids,
            products.manager_id,
            products.manager_name,
            products.supplier_id,
            products.supplier_name,

            stock.current_stock,
            ROUND(COALESCE(base_sales.avg_daily_sales, 0)::numeric, 3) AS avg_daily_sales,
            ROUND(COALESCE(base_sales.total_sales, 0)::numeric, 3) AS total_sales,
            COALESCE(base_sales.sales_days_count, 0) AS sales_days_count,
            base_sales.last_sale_date,

            ROUND(COALESCE(recent_sales.season_current_qty, 0)::numeric, 3) AS season_current_qty,
            ROUND(COALESCE(recent_sales.season_current_avg_daily, 0)::numeric, 3) AS season_current_avg_daily,

            CASE
                WHEN base_sales.avg_daily_sales IS NULL OR base_sales.avg_daily_sales = 0 THEN NULL
                ELSE ROUND((COALESCE(recent_sales.season_current_avg_daily, 0) / base_sales.avg_daily_sales)::numeric, 3)
            END AS seasonality_factor,

            CASE
                WHEN base_sales.avg_daily_sales IS NULL OR base_sales.avg_daily_sales = 0 THEN 'no_sales'
                WHEN (COALESCE(recent_sales.season_current_avg_daily, 0) / base_sales.avg_daily_sales) >= 1.5 THEN 'season_peak'
                WHEN (COALESCE(recent_sales.season_current_avg_daily, 0) / base_sales.avg_daily_sales) <= 0.6 THEN 'season_low'
                ELSE 'normal'
            END AS seasonality_status,

            CASE
                WHEN base_sales.avg_daily_sales IS NULL OR base_sales.avg_daily_sales = 0 THEN 'Нет базовых продаж для расчета сезонности.'
                WHEN (COALESCE(recent_sales.season_current_avg_daily, 0) / base_sales.avg_daily_sales) >= 1.5 THEN 'Спрос за последние дни заметно выше среднего. Возможен сезонный рост.'
                WHEN (COALESCE(recent_sales.season_current_avg_daily, 0) / base_sales.avg_daily_sales) <= 0.6 THEN 'Спрос за последние дни ниже среднего. Возможен сезонный спад.'
                ELSE 'Спрос находится в обычном диапазоне.'
            END AS ai_explanation,

            stock.snapshot_date

        FROM stock
        JOIN base_sales
            ON base_sales.sku = stock.sku
           AND base_sales.warehouse_id = stock.warehouse_id
        LEFT JOIN recent_sales
            ON recent_sales.sku = stock.sku
           AND recent_sales.warehouse_id = stock.warehouse_id
        LEFT JOIN products
            ON products.sku = stock.sku

        WHERE (
                (COALESCE(recent_sales.season_current_avg_daily, 0) / NULLIF(base_sales.avg_daily_sales, 0)) >= 1.5
                OR
                (COALESCE(recent_sales.season_current_avg_daily, 0) / NULLIF(base_sales.avg_daily_sales, 0)) <= 0.6
              )
          AND (CAST(:manager_id AS text) IS NULL OR products.manager_id = CAST(:manager_id AS text))
          AND (CAST(:supplier_id AS text) IS NULL OR products.supplier_id = CAST(:supplier_id AS text))
          AND (
                CAST(:parent_id AS text) IS NULL
                OR products.parent_id = CAST(:parent_id AS text)
                OR products.parent_path_ids = CAST(:parent_id AS text)
                OR products.parent_path_ids LIKE CAST(:parent_id AS text) || '/%'
                OR products.parent_path_ids LIKE '%/' || CAST(:parent_id AS text) || '/%'
                OR products.parent_path_ids LIKE '%/' || CAST(:parent_id AS text)
              )

        ORDER BY ABS((COALESCE(recent_sales.season_current_avg_daily, 0) / NULLIF(base_sales.avg_daily_sales, 0)) - 1) DESC NULLS LAST
        LIMIT :limit
    """)

    result = await db.execute(
        sql,
        {
            "days": days,
            "season_recent_days": season_recent_days,
            "limit": limit,
            "warehouse_id": warehouse_id,
            "parent_id": parent_id,
            "manager_id": manager_id,
            "supplier_id": supplier_id,
        },
    )

    return [dict(row._mapping) for row in result]


@router.get("/stock_risk")
async def stock_risk_analysis(
    days: int = Query(default=180, ge=1, le=730),
    lead_time_days: int = Query(default=3, ge=0, le=365),
    safety_days: int = Query(default=7, ge=0, le=365),
    limit: int = Query(default=500, ge=1, le=5000),
    warehouse_id: str | None = Query(default=None),
    parent_id: str | None = Query(default=None),
    manager_id: str | None = Query(default=None),
    supplier_id: str | None = Query(default=None),
    db: AsyncSession = Depends(get_db),
):
    target_stock_days = lead_time_days + safety_days

    sql = text("""
        WITH sales AS (
            SELECT
                sku,
                warehouse_id,
                SUM(qty) AS total_sales,
                COUNT(DISTINCT date) AS sales_days_count,
                MAX(date) AS last_sale_date,
                SUM(qty) / CAST(:days AS numeric) AS avg_daily_sales
            FROM sales_daily
            WHERE date >= CURRENT_DATE - (:days * INTERVAL '1 day')
              AND (CAST(:warehouse_id AS text) IS NULL OR warehouse_id = CAST(:warehouse_id AS text))
            GROUP BY sku, warehouse_id
        ),
        stock AS (
            SELECT DISTINCT ON (sku, warehouse_id)
                sku,
                warehouse_id,
                sku_name,
                warehouse_name,
                qty AS current_stock,
                snapshot_date
            FROM inventory_daily
            WHERE (CAST(:warehouse_id AS text) IS NULL OR warehouse_id = CAST(:warehouse_id AS text))
            ORDER BY sku, warehouse_id, snapshot_date DESC
        ),
        calc AS (
            SELECT
                stock.sku,
                COALESCE(products.sku_name, stock.sku_name) AS sku_name,
                stock.warehouse_id,
                stock.warehouse_name,

                products.parent_id,
                products.parent_name,
                products.parent_path,
                products.parent_path_ids,
                products.manager_id,
                products.manager_name,
                products.supplier_id,
                products.supplier_name,

                stock.current_stock,
                ROUND(COALESCE(sales.avg_daily_sales, 0)::numeric, 3) AS avg_daily_sales,
                ROUND(COALESCE(sales.total_sales, 0)::numeric, 3) AS total_sales,
                COALESCE(sales.sales_days_count, 0) AS sales_days_count,
                sales.last_sale_date,

                CASE
                    WHEN sales.avg_daily_sales IS NULL OR sales.avg_daily_sales = 0 THEN NULL
                    ELSE ROUND((stock.current_stock / sales.avg_daily_sales)::numeric, 2)
                END AS stock_days,

                CAST(:target_stock_days AS numeric) AS target_stock_days,

                CASE
                    WHEN sales.avg_daily_sales IS NULL OR sales.avg_daily_sales = 0 THEN 'no_sales'
                    WHEN (stock.current_stock / sales.avg_daily_sales) < 3 THEN 'critical'
                    WHEN (stock.current_stock / sales.avg_daily_sales) < CAST(:target_stock_days AS numeric) THEN 'warning'
                    ELSE 'normal'
                END AS stock_risk,

                CASE
                    WHEN sales.avg_daily_sales IS NULL OR sales.avg_daily_sales = 0 THEN 'Продаж нет, риск дефицита не рассчитывается.'
                    WHEN (stock.current_stock / sales.avg_daily_sales) < 3 THEN 'Критический риск дефицита: запас меньше чем на 3 дня продаж.'
                    WHEN (stock.current_stock / sales.avg_daily_sales) < CAST(:target_stock_days AS numeric) THEN 'Есть риск дефицита: запас ниже целевого уровня.'
                    ELSE 'Запас достаточный, риск дефицита низкий.'
                END AS ai_explanation,

                stock.snapshot_date

            FROM stock
            LEFT JOIN sales
                ON sales.sku = stock.sku
               AND sales.warehouse_id = stock.warehouse_id
            LEFT JOIN products
                ON products.sku = stock.sku
            WHERE sales.avg_daily_sales IS NOT NULL
              AND sales.avg_daily_sales > 0
              AND (stock.current_stock / sales.avg_daily_sales) < CAST(:target_stock_days AS numeric)
              AND (CAST(:manager_id AS text) IS NULL OR products.manager_id = CAST(:manager_id AS text))
              AND (CAST(:supplier_id AS text) IS NULL OR products.supplier_id = CAST(:supplier_id AS text))
              AND (
                    CAST(:parent_id AS text) IS NULL
                    OR products.parent_id = CAST(:parent_id AS text)
                    OR products.parent_path_ids = CAST(:parent_id AS text)
                    OR products.parent_path_ids LIKE CAST(:parent_id AS text) || '/%'
                    OR products.parent_path_ids LIKE '%/' || CAST(:parent_id AS text) || '/%'
                    OR products.parent_path_ids LIKE '%/' || CAST(:parent_id AS text)
                  )
        )
        SELECT *
        FROM calc
        ORDER BY
            CASE stock_risk
                WHEN 'critical' THEN 1
                WHEN 'warning' THEN 2
                ELSE 3
            END,
            stock_days ASC NULLS LAST
        LIMIT :limit
    """)

    result = await db.execute(
        sql,
        {
            "days": days,
            "target_stock_days": target_stock_days,
            "limit": limit,
            "warehouse_id": warehouse_id,
            "parent_id": parent_id,
            "manager_id": manager_id,
            "supplier_id": supplier_id,
        },
    )

    return [dict(row._mapping) for row in result]


@router.get("/reorder_cached")
async def reorder_cached(
    days: int = Query(default=180, ge=1, le=730),
    lead_time_days: int = Query(default=3, ge=0, le=365),
    safety_days: int = Query(default=7, ge=0, le=365),
    overstock_factor: float = Query(default=1.5, ge=1, le=10),
    dead_stock_days: int = Query(default=60, ge=1, le=3650),
    season_recent_days: int = Query(default=30, ge=7, le=180),
    limit: int = Query(default=500, ge=1, le=5000),
    warehouse_id: str | None = Query(default=None),
    parent_id: str | None = Query(default=None),
    manager_id: str | None = Query(default=None),
    supplier_id: str | None = Query(default=None),
    only_recommended: bool = Query(default=False),
    sort: str = Query(default="most_needed"),
    cache_ttl_minutes: int = Query(default=30, ge=1, le=1440),
    force_refresh: bool = Query(default=False),
    db: AsyncSession = Depends(get_db),
):
    import json

    cache_key = json.dumps(
        {
            "endpoint": "reorder",
            "days": days,
            "lead_time_days": lead_time_days,
            "safety_days": safety_days,
            "overstock_factor": overstock_factor,
            "dead_stock_days": dead_stock_days,
            "season_recent_days": season_recent_days,
            "limit": limit,
            "warehouse_id": warehouse_id,
            "parent_id": parent_id,
            "manager_id": manager_id,
            "supplier_id": supplier_id,
            "only_recommended": only_recommended,
            "sort": sort,
        },
        sort_keys=True,
        ensure_ascii=False,
    )

    if not force_refresh:
        cached = await db.execute(
            text("""
                SELECT payload
                FROM analytics_reorder_cache
                WHERE cache_key = :cache_key
                  AND created_at >= now() - (:cache_ttl_minutes * INTERVAL '1 minute')
                ORDER BY created_at DESC
                LIMIT 1
            """),
            {
                "cache_key": cache_key,
                "cache_ttl_minutes": cache_ttl_minutes,
            },
        )

        row = cached.first()
        if row is not None:
            return row._mapping["payload"]

    payload = await reorder(
        days=days,
        lead_time_days=lead_time_days,
        safety_days=safety_days,
        overstock_factor=overstock_factor,
        dead_stock_days=dead_stock_days,
        season_recent_days=season_recent_days,
        limit=limit,
        warehouse_id=warehouse_id,
        parent_id=parent_id,
        manager_id=manager_id,
        supplier_id=supplier_id,
        only_recommended=only_recommended,
        action=None,
        sort=sort,
        db=db,
    )

    await db.execute(
        text("""
            INSERT INTO analytics_reorder_cache (cache_key, payload)
            VALUES (:cache_key, CAST(:payload AS jsonb))
        """),
        {
            "cache_key": cache_key,
            "payload": json.dumps(payload, ensure_ascii=False, default=str),
        },
    )

    await db.commit()

    return payload


@router.get("/reorder_total_cached")
async def reorder_total_cached(
    days: int = Query(default=180, ge=1, le=730),
    lead_time_days: int = Query(default=3, ge=0, le=365),
    safety_days: int = Query(default=7, ge=0, le=365),
    overstock_factor: float = Query(default=1.5, ge=1, le=10),
    dead_stock_days: int = Query(default=60, ge=1, le=3650),
    season_recent_days: int = Query(default=30, ge=7, le=180),
    limit: int = Query(default=500, ge=1, le=5000),
    parent_id: str | None = Query(default=None),
    manager_id: str | None = Query(default=None),
    supplier_id: str | None = Query(default=None),
    only_recommended: bool = Query(default=False),
    sort: str = Query(default="most_needed"),
    cache_ttl_minutes: int = Query(default=30, ge=1, le=1440),
    force_refresh: bool = Query(default=False),
    db: AsyncSession = Depends(get_db),
):
    import json

    cache_key = json.dumps(
        {
            "endpoint": "reorder_total",
            "days": days,
            "lead_time_days": lead_time_days,
            "safety_days": safety_days,
            "overstock_factor": overstock_factor,
            "dead_stock_days": dead_stock_days,
            "season_recent_days": season_recent_days,
            "limit": limit,
            "parent_id": parent_id,
            "manager_id": manager_id,
            "supplier_id": supplier_id,
            "only_recommended": only_recommended,
            "sort": sort,
        },
        sort_keys=True,
        ensure_ascii=False,
    )

    if not force_refresh:
        cached = await db.execute(
            text("""
                SELECT payload
                FROM analytics_reorder_cache
                WHERE cache_key = :cache_key
                  AND created_at >= now() - (:cache_ttl_minutes * INTERVAL '1 minute')
                ORDER BY created_at DESC
                LIMIT 1
            """),
            {
                "cache_key": cache_key,
                "cache_ttl_minutes": cache_ttl_minutes,
            },
        )

        row = cached.first()
        if row is not None:
            return row._mapping["payload"]

    payload = await reorder_total(
        days=days,
        lead_time_days=lead_time_days,
        safety_days=safety_days,
        overstock_factor=overstock_factor,
        dead_stock_days=dead_stock_days,
        season_recent_days=season_recent_days,
        limit=limit,
        parent_id=parent_id,
        manager_id=manager_id,
        supplier_id=supplier_id,
        only_recommended=only_recommended,
        action=None,
        sort=sort,
        db=db,
    )

    await db.execute(
        text("""
            INSERT INTO analytics_reorder_cache (cache_key, payload)
            VALUES (:cache_key, CAST(:payload AS jsonb))
        """),
        {
            "cache_key": cache_key,
            "payload": json.dumps(payload, ensure_ascii=False, default=str),
        },
    )

    await db.commit()

    return payload


@router.get("/cache_cleanup")
async def cache_cleanup(
    days: int = Query(default=7, ge=1, le=365),
    db: AsyncSession = Depends(get_db),
):
    result = await db.execute(
        text("""
            DELETE FROM analytics_reorder_cache
            WHERE created_at < now() - (:days * INTERVAL '1 day')
        """),
        {"days": days},
    )

    await db.commit()

    return {
        "status": "ok",
        "days": days,
        "deleted": result.rowcount,
    }

