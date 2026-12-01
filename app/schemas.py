"""请求/响应模型。"""
from __future__ import annotations

from typing import List, Optional

from pydantic import BaseModel, Field, field_validator


class FeatureIn(BaseModel):
    category: str = Field(..., min_length=1, examples=["color"])
    value: str = Field(..., min_length=1, examples=["black"])

    @field_validator("category", "value")
    @classmethod
    def _strip(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("must not be blank")
        return v


class ItemIn(BaseModel):
    description: str = Field(
        ..., min_length=1, description="失物描述（非核对特征，仅便于管理）",
        examples=["黑色双肩包"],
    )
    features: List[FeatureIn] = Field(
        ..., min_length=1, description="登记的全部分类特征（类别不可重复）",
    )

    @field_validator("description")
    @classmethod
    def _strip_desc(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("must not be blank")
        return v


class ClaimIn(BaseModel):
    claimant: str = Field(..., min_length=1, examples=["张三"])
    contact: Optional[str] = Field(None, examples=["13800000000"])
    note: Optional[str] = Field(None, examples=["上周三在售票厅遗失"])
    features: List[FeatureIn] = Field(
        default_factory=list, description="初次申报的特征，可留空，之后补报"
    )


class ClaimFeatureIn(BaseModel):
    features: List[FeatureIn] = Field(..., min_length=1)


class ReturnRequest(BaseModel):
    claim_id: int = Field(..., description="拟交还的认领 id")


class FeatureView(BaseModel):
    category: str
    value: str
    ever_published: bool
    is_public: bool


class PublicFeatureView(BaseModel):
    category: str
    value: str


class ClaimFeatureView(BaseModel):
    category: str
    value: str


class ClaimView(BaseModel):
    id: int
    item_id: int
    claimant: str
    contact: Optional[str]
    note: Optional[str]
    created_at: str
    features: List[ClaimFeatureView]
    matched_never_published: int
    return_eligible: bool
    required_matches: int


class ItemView(BaseModel):
    id: int
    description: str
    registered_at: str
    returned_at: Optional[str]
    public_features: List[PublicFeatureView]


class ItemDetailView(ItemView):
    """保管员视角：含全部特征的公开状态。"""

    all_features: List[FeatureView]
    claims: List[ClaimView]


class AnnouncementView(BaseModel):
    id: int
    description: str
    registered_at: str
    returned_at: Optional[str]
    public_features: List[PublicFeatureView]


class ReturnView(BaseModel):
    return_id: int
    item_id: int
    claim_id: int
    claimant: str
    matched_count: int
    required_count: int
    returned_at: str
    replayed: bool = Field(description="True 表示同一认领重报，返回的是原交还记录")


# ---------- 报失与提醒 ----------

class ReportIn(BaseModel):
    """旅客不知道失物号时的报失登记：两类特征，均需与公告类别、值相符。"""

    claimant: str = Field(..., min_length=1, examples=["张三"])
    contact: Optional[str] = Field(None, examples=["13800000000"])
    features: List[FeatureIn] = Field(
        ..., min_length=2, max_length=2,
        description="恰好两类特征，类别必须不同",
    )


class ReportFeatureView(BaseModel):
    category: str
    value: str


class AlertView(BaseModel):
    alert_no: str = Field(description="提醒号，用于逐条确认已读")
    item_id: int = Field(description="失物号")
    created_at: str
    read_at: Optional[str] = Field(None, description="None 表示未读")
    public_features: List[PublicFeatureView] = Field(
        description="该失物当前公开的特征（实时取自公告）"
    )


class ReportView(BaseModel):
    report_no: str = Field(description="报失号，凭此查看提醒")
    claimant: str
    contact: Optional[str]
    created_at: str
    features: List[ReportFeatureView]
    unread_alerts: int
    alerts: List[AlertView]


class AlertReadView(BaseModel):
    report_no: str
    alert_no: str
    item_id: int
    read_at: str
    already_read: bool = Field(description="True 表示该提醒此前已确认过")
