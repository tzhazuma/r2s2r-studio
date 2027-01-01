from __future__ import annotations

from typing import Any, Literal, Optional
from pydantic import BaseModel, Field

AuthType = Literal["agent", "key", "password"]


class HostConfig(BaseModel):
    id: str = Field(..., pattern=r"^[a-zA-Z0-9_-]{2,40}$")
    name: str = Field(..., min_length=1, max_length=60)
    host: str = Field(..., min_length=1, max_length=200)
    port: int = Field(22, ge=1, le=65535)
    username: str = Field(..., min_length=1, max_length=64)
    auth_type: AuthType = "key"
    key_path: str = ""
    fallback_ids: list[str] = Field(default_factory=list)
    note: str = ""
    connect_timeout_s: int = Field(10, ge=2, le=60)


class HostUpsert(BaseModel):
    name: str
    host: str
    port: int = 22
    username: str
    auth_type: AuthType = "key"
    key_path: str = ""
    fallback_ids: list[str] = Field(default_factory=list)
    note: str = ""
    connect_timeout_s: int = 10
    password: Optional[str] = Field(default=None, description="Only kept in process memory for the current session; never persisted")


class HostPublic(BaseModel):
    id: str
    name: str
    host: str
    port: int
    username: str
    auth_type: AuthType
    key_path: str
    fallback_ids: list[str]
    note: str
    connect_timeout_s: int
    has_session_password: bool = False


class EndpointConfig(BaseModel):
    base_url: str
    model: str = "m"
    api_key: str = ""
    timeout_s: float = 120.0
    extra_body: dict[str, Any] = Field(default_factory=dict)


class PlanRequest(BaseModel):
    scenario_id: Optional[str] = None
    instruction: str = ""
    user: str = ""
    candidate_dsl: str = ""
    gt: str = ""
    use_contract: bool = True
    generate_via_endpoint: bool = False
    endpoint: Optional[EndpointConfig] = None


class LatencyRequest(BaseModel):
    delay_s: float = Field(0.48, ge=0.0, le=2.0)
    use_foresight: bool = True
    use_contract: bool = True
    friction_scale: float = Field(1.0, ge=0.2, le=1.5)


class JobCreate(BaseModel):
    preset: Literal["gpu_survey", "llamacpp_bench", "vllm_bench", "basalt_bench", "remote_command", "remote_script"]
    host_id: str
    allow_failover: bool = True
    params: dict[str, Any] = Field(default_factory=dict)


class BenchmarkImport(BaseModel):
    records: list[dict[str, Any]]
    source: str = "manual"
