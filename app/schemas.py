from datetime import datetime
import math
from typing import Annotated, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid",allow_inf_nan=False)


class LocalLogin(Strict):
    username: str = Field(min_length=1, max_length=255)
    password: str = Field(min_length=1, max_length=255, repr=False)


class AuthConfig(BaseModel):
    mode: Literal["keycloak", "local"]
    token_endpoint: str | None = None
    client_id: str | None = None


class LocalToken(BaseModel):
    access_token: str
    token_type: Literal["bearer"]
    expires_in: int
    provider: Literal["local"]


class AggregationCreate(Strict):
    name: str = Field(min_length=1,max_length=160)


class MemberCreate(Strict):
    subject: str = Field(min_length=1,max_length=255)
    role: Literal["aggregator","prosumer"] = "prosumer"


class ResourceCreate(Strict):
    aggregation_id: str
    kind: Literal["prosumer","device","profile","tariff","forecast"]
    name: str = Field(min_length=1,max_length=160)
    payload: dict


class OfferCreate(Strict):
    aggregation_id: str
    prosumer: str = Field(min_length=1,max_length=255)
    slot: AwareDatetime
    direction: Literal["buy","sell"]
    minimum: float = Field(ge=0)
    maximum: float = Field(gt=0)
    price: float = Field(ge=0)

    @model_validator(mode="after")
    def bounds(self):
        if self.minimum > self.maximum:
            raise ValueError("Quantità minima maggiore della massima")
        if self.slot.minute or self.slot.second or self.slot.microsecond:
            raise ValueError("L'offerta deve riferirsi all'inizio di un'ora")
        return self


class PriceConfig(Strict):
    mean: float = .22
    sigma: float = Field(default=.05,ge=0)
    betas: list[Annotated[float,Field(ge=0,le=1)]] = Field(default_factory=lambda:[.2,.4,.6,.8,1.],min_length=1,max_length=100)
    scenarios: int = Field(default=50,ge=1,le=1000)


class ScenarioConfig(Strict):
    count: int = Field(default=50, ge=1, le=1000)
    probabilities: list[Annotated[float, Field(ge=0, le=1)]] | None = None
    demand_sigma: float = Field(default=.1, ge=0)
    renewable_sigma: float = Field(default=.1, ge=0)

    @model_validator(mode="after")
    def probability_sum(self):
        if self.probabilities is not None and (len(self.probabilities) != self.count or
                not math.isclose(sum(self.probabilities), 1, abs_tol=1e-8)):
            raise ValueError("Le probabilità devono corrispondere agli scenari e sommare a uno")
        return self


class NativeOffer(Strict):
    id: str = Field(min_length=1, max_length=255)
    prosumer: str = Field(min_length=1, max_length=255)
    direction: Literal["buy", "sell"]
    minimum: float = Field(default=0, ge=0)
    maximum: float = Field(gt=0)
    price: float = Field(ge=0)

    @model_validator(mode="after")
    def bounds(self):
        if self.minimum > self.maximum:
            raise ValueError("Quantità minima maggiore della massima")
        return self


class NonInterruptibleLoad(Strict):
    id: str = Field(pattern=r"^[A-Za-z_][A-Za-z0-9_]*$")
    hourly_energy: float = Field(ge=0)
    duration: int = Field(ge=1)
    earliest: int = Field(ge=1)
    latest: int = Field(ge=1)


class InterruptibleLoad(Strict):
    id: str = Field(pattern=r"^[A-Za-z_][A-Za-z0-9_]*$")
    energy: float = Field(ge=0)
    max_hourly_energy: float = Field(ge=0)
    min_hourly_energy: float = Field(default=0, ge=0)
    earliest: int = Field(ge=1)
    latest: int = Field(ge=1)


class StorageSpec(Strict):
    id: str = Field(pattern=r"^[A-Za-z_][A-Za-z0-9_]*$")
    capacity: float = Field(ge=0)
    initial: float = Field(default=0, ge=0)
    retention: float = Field(default=1, gt=0, le=1)
    input_efficiency: float = Field(default=1, gt=0, le=1)
    output_efficiency: float = Field(default=1, gt=0, le=1)
    minimum_fraction: float = Field(default=0, ge=0, le=1)
    maximum_fraction: float = Field(default=1, ge=0, le=1)
    charge_fraction: float = Field(default=1, ge=0)
    discharge_fraction: float = Field(default=1, ge=0)


Profile = list[float] | list[list[float]]


class EnergyData(Strict):
    demand: Profile
    renewable: Profile
    purchase_tariffs: Profile
    sale_tariffs: Profile
    non_interruptible: list[NonInterruptibleLoad] = Field(default_factory=list)
    interruptible: list[InterruptibleLoad] = Field(default_factory=list)
    storages: list[StorageSpec] = Field(default_factory=list)


class PriceData(Strict):
    mean: float = .22
    sigma: float = Field(default=.05, ge=0)
    tariff: float = .15
    betas: list[Annotated[float, Field(ge=0, le=1)]] = Field(default_factory=lambda: [.2,.4,.6,.8,1.], min_length=1, max_length=100)
    probabilities: list[Annotated[float, Field(ge=0, le=1)]] | None = None
    direction: Literal["buy", "sell"] = "sell"


class PrepareInput(Strict):
    aggregation_id: str
    name: str = Field(default="Nuovo input", min_length=1, max_length=200)
    model: Literal["wdp", "bgp1", "bgp2"]
    offers: list[NativeOffer] | None = None
    energy: EnergyData | None = None
    prices: PriceData | None = None
    scenarios: ScenarioConfig = Field(default_factory=ScenarioConfig)
    seed: int = Field(default=0, ge=0, le=2**32-1)
    deterministic: bool = False

    @model_validator(mode="after")
    def model_data(self):
        inputs = {"wdp": self.offers, "bgp1": self.energy, "bgp2": self.prices}
        if inputs[self.model] is None or sum(v is not None for v in inputs.values()) != 1:
            raise ValueError("Specificare i dati corrispondenti al modello: offers, energy o prices")
        return self


class Parameters(Strict):
    alfa: float = Field(default=10,ge=0)
    delta: float = Field(default=.05,ge=0)
    day: int | None = Field(default=None,ge=1)
    storage: int | None = Field(default=None,ge=0)
    pv_size: float = Field(default=6,ge=0)
    direction: Literal["buy","sell"] = "sell"
    seed: int = Field(default=0,ge=0,le=2**32-1)
    time_limit: int = Field(default=120,ge=1,le=900)
    start_at: AwareDatetime | None = None
    pricing: PriceConfig = Field(default_factory=PriceConfig)

    @model_validator(mode="after")
    def hour(self):
        if self.start_at and (self.start_at.minute or self.start_at.second or self.start_at.microsecond):
            raise ValueError("L'orizzonte deve iniziare all'inizio di un'ora")
        return self


class PricingContinuation(Strict):
    start_at: AwareDatetime
    delta: float = Field(default=.05,ge=0)
    seed: int = Field(default=0,ge=0,le=2**32-1)
    time_limit: int = Field(default=120,ge=1,le=900)
    pricing: PriceConfig = Field(default_factory=PriceConfig)

    @model_validator(mode="after")
    def hour(self):
        if self.start_at.minute or self.start_at.second or self.start_at.microsecond:
            raise ValueError("L'orizzonte deve iniziare all'inizio di un'ora")
        return self


class RunCreate(Strict):
    aggregation_id: str
    name: str | None = Field(default=None,min_length=1,max_length=200)
    model: Literal["wdp","bgp1","bgp2","bgp"]
    input_id: str | None = None
    dataset: dict | None = None
    catalog_slot: AwareDatetime | None = None
    offer_ids: list[str] | None = Field(default=None,max_length=1000)
    resource_ids: list[str] = Field(default_factory=list,max_length=100)
    scenario_generation: ScenarioConfig | None = None
    params: Parameters = Field(default_factory=Parameters)

    @model_validator(mode="after")
    def source(self):
        if sum(x is not None for x in [self.input_id,self.dataset,self.catalog_slot]) != 1:
            raise ValueError("Specificare una sola sorgente: input_id, dataset o catalog_slot")
        if self.catalog_slot is not None and self.model != "wdp":
            raise ValueError("Il catalogo è una sorgente WDP")
        if self.offer_ids is not None and self.catalog_slot is None:
            raise ValueError("offer_ids richiede catalog_slot")
        if self.model == "bgp" and self.params.start_at is None:
            raise ValueError("start_at obbligatorio per il percorso BGP completo")
        return self


class RunView(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    aggregation_id: str
    owner: str
    input_id: str | None
    parent_id: str | None
    model: str
    state: str
    model_version: str
    snapshot: dict
    result: dict | None
    error: str | None
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    heartbeat_at: datetime | None


class Confirmation(Strict):
    proposal_ids: list[str] = Field(min_length=1,max_length=1000)
