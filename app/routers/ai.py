from fastapi import APIRouter
from pydantic import BaseModel
import http.client
import json

router = APIRouter(prefix="/v1/ai", tags=["ai"])

OLLAMA_HOST = "172.17.0.1"
OLLAMA_PORT = 11434
OLLAMA_MODEL = "qwen2.5:7b-instruct"


class ExplainItemRequest(BaseModel):
    sku_name: str | None = None
    current_stock: float | None = None
    avg_daily_sales: float | None = None
    stock_days: float | None = None
    target_stock_days: float | None = None
    recommended_qty: float | None = None
    purchase_action: str | None = None
    stock_risk: str | None = None
    demand_status: str | None = None
    seasonality_status: str | None = None
    seasonality_factor: float | None = None
    abc_class: str | None = None
    xyz_class: str | None = None
    ai_explanation: str | None = None


@router.post("/explain_item")
def explain_item(item: ExplainItemRequest):
    prompt = f"""
Ты аналитик закупок строительного магазина.
Отвечай только на русском языке.
Ответ максимум 5 предложений.
Без списков.
Без английского и китайского языка.
Объясни простым языком, почему система дала такую рекомендацию.
Не выдумывай данные, используй только значения ниже.

Товар: {item.sku_name}
Остаток: {item.current_stock}
Средние продажи в день: {item.avg_daily_sales}
Дней запаса: {item.stock_days}
Целевой запас дней: {item.target_stock_days}
К заказу: {item.recommended_qty}
Действие: {item.purchase_action}
Риск дефицита: {item.stock_risk}
Статус спроса: {item.demand_status}
Сезонность: {item.seasonality_status}
Коэффициент сезонности: {item.seasonality_factor}
ABC: {item.abc_class}
XYZ: {item.xyz_class}
Базовое объяснение системы: {item.ai_explanation}
"""

    body = json.dumps(
        {
            "model": OLLAMA_MODEL,
            "prompt": prompt,
            "stream": False,
            "options": {
                "temperature": 0.2,
                "num_predict": 180
            },
        },
        ensure_ascii=False,
    )

    conn = http.client.HTTPConnection(OLLAMA_HOST, OLLAMA_PORT, timeout=120)
    conn.request(
        "POST",
        "/api/generate",
        body=body.encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    resp = conn.getresponse()
    data = resp.read().decode("utf-8")
    conn.close()

    if resp.status != 200:
        return {
            "status": "error",
            "http_status": resp.status,
            "message": data,
        }

    parsed = json.loads(data)

    return {
        "status": "ok",
        "model": OLLAMA_MODEL,
        "explanation": parsed.get("response", "").strip(),
    }
