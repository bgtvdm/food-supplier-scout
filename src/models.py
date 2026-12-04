from __future__ import annotations

import re
from typing import Dict, List, Literal, Optional
from pydantic import BaseModel, Field


class ContactInfo(BaseModel):
    phone: Optional[str] = Field(default=None, description="Телефон отдела продаж")
    email: Optional[str] = Field(default=None, description="Email для заявок")
    messenger: Optional[str] = Field(default=None, description="Telegram / WhatsApp / ЛК")
    website: Optional[str] = Field(default=None, description="Официальный сайт")
    source_url: Optional[str] = Field(default=None, description="URL источника данных")
    source_name: str = Field(default="Веб-поиск", description="Название источника")


class DaDataCheck(BaseModel):
    inn: str
    legal_name: Optional[str] = None
    status: Optional[str] = Field(default=None, description="ACTIVE / LIQUIDATING / LIQUIDATED / BANKRUPT")
    ogrn: Optional[str] = None
    address: Optional[str] = None
    okved: Optional[str] = None
    reg_year: Optional[int] = None


class CatalogItem(BaseModel):
    model: str
    name: str
    url: str
    manufacturer: str
    manufacturer_code: str = ""
    seller_code: str = ""
    pack_qty: Optional[int] = Field(default=None, gt=0)
    minimum_qty: Optional[int] = Field(default=None, gt=0)
    kopecks_per_piece: Optional[int] = Field(default=None, gt=0)
    compatible_model: str = ""
    compatibility_url: str = ""
    private_price: bool = False
    declaration_numbers: List[str] = Field(default_factory=list)


class DeliveryThreshold(BaseModel):
    region: str
    rubles: int = Field(ge=0)
    label: str
    url: str


class SupplierProfile(BaseModel):
    id: str
    name: str
    inn: Optional[str] = Field(default=None, description="ИНН компании (если найден)")
    legal_name: Optional[str] = None
    warehouse: Optional[str] = None
    category: str
    subcategories: List[str] = Field(default_factory=list)
    kitchen_formats: List[str] = Field(
        default_factory=list,
        description="Подходящие форматы: Пицца / Суши и роллы / WOK / Кофейня / Бургеры",
    )
    city: str
    regions_served: List[str] = Field(default_factory=list)
    supplier_type: str = Field(
        default="Поставщик",
        description="Федеральный дистрибьютор / Производитель / Импортёр / Оптовая база / Оптовый поставщик",
    )
    summary: str = Field(default="", description="Краткое описание специализации")
    contacts: ContactInfo = Field(default_factory=ContactInfo)

    # Дополнительные параметры из ТЗ
    moq_text: Optional[str] = Field(default=None, description="Минимальный объём заказа (текст)")
    moq_rub_estimate: Optional[int] = Field(default=None, description="Примерный порог MOQ в рублях")
    price_range: Optional[str] = Field(default=None, description="Ориентировочная цена")
    certificates: List[str] = Field(
        default_factory=list,
        description="Документы (ТР ТС 021/2011, ТР ТС 005/2011, ХАССП, ФГИС Меркурий, Честный Знак, ЭДО)",
    )
    delivery_terms: Optional[str] = Field(default=None, description="Условия доставки")
    free_delivery_from_rub: Optional[int] = Field(default=None, ge=0)
    delivery_thresholds: List[DeliveryThreshold] = Field(default_factory=list)
    catalog_items: List[CatalogItem] = Field(default_factory=list)
    has_cold_chain: Optional[bool] = Field(
        default=None, description="Наличие рефрижератора / мультитемпературной логистики"
    )
    payment_terms: Optional[str] = Field(default=None, description="Условия оплаты / отсрочка")

    # Проверка юрлица (опционально DaData)
    dadata: Optional[DaDataCheck] = Field(default=None)

    # Аналитика, заметки и метаданные
    pros: List[str] = Field(default_factory=list)
    risks: List[str] = Field(default_factory=list)
    user_notes: str = Field(default="")
    status: str = Field(default="Новый")
    data_origin: str = Field(
        default="verified_catalog",
        description="verified_catalog | public_catalog | url_parser | osm_map | live_ai",
    )
    verified_date: Optional[str] = Field(default=None)
    sources: Dict[str, str] = Field(default_factory=dict)
    source_evidence: Dict[str, str] = Field(default_factory=dict)
    source_stale: bool = False

    def conflicting_delivery_thresholds(self, region: str = "") -> List[DeliveryThreshold]:
        observations = [item for item in self.delivery_thresholds if not region or item.region.casefold() == region.casefold()]
        conflicting_regions = {
            item.region.casefold() for item in observations
            if any(other.region.casefold() == item.region.casefold() and other.rubles != item.rubles
                   and other.url != item.url for other in observations)
        }
        return [item for item in observations if item.region.casefold() in conflicting_regions]

    @property
    def tax_terms(self) -> Optional[str]:
        terms = self.payment_terms or ""
        if re.search(r"уточн|по запросу|неизвест", terms, re.I):
            return None
        matches = {match.lower() for match in re.findall(r"\b(?:без|с)\s+НДС\b", terms, re.I)}
        if len(matches) == 1:
            return "Без НДС" if "без" in next(iter(matches)) else "С НДС"
        return None


class ScoringWeights(BaseModel):
    relevance: float = Field(default=0.30, ge=0.0, le=1.0)
    commercial: float = Field(default=0.25, ge=0.0, le=1.0)
    compliance: float = Field(default=0.20, ge=0.0, le=1.0)
    logistics: float = Field(default=0.15, ge=0.0, le=1.0)
    contacts: float = Field(default=0.10, ge=0.0, le=1.0)


class ScoredSupplier(BaseModel):
    supplier: SupplierProfile
    total_score: int
    data_coverage_pct: int
    data_coverage_total: int = 6
    evaluated_criteria_count: int
    total_criteria_count: int
    tier: str  # "Связаться первым" | "Запасной вариант" | "Требует уточнений"
    tier_color: str  # "green" | "amber" | "orange"
    breakdown: Dict[str, Optional[int]]
    contact_weights: Dict[str, float] = Field(default_factory=dict)
    product_match: Literal["article", "catalog", "category"] = "category"
    missing_fields: List[str]
    expected_compliance: List[str]
    decision_reason: str
