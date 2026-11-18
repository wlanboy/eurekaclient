# models.py
from typing import Annotated

from pydantic import BaseModel, Field

# Der Name landet in Dateipfaden (logs/<NAME>.log), URLs und im HTML der Web-UI.
# Deshalb nur Buchstaben, Ziffern, '-' und '_'.
SERVICE_NAME_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$"

Port = Annotated[int, Field(ge=1, le=65535)]
EndpointPath = Annotated[str, Field(pattern=r"^/[^\s]*$", max_length=256)]


class LeaseInfo(BaseModel):
    renewalIntervalInSecs: int = Field(default=30, ge=1, le=3600)
    durationInSecs: int = Field(default=90, ge=1, le=3600)


class ClientConfig(BaseModel):
    serviceName: str = Field(pattern=SERVICE_NAME_PATTERN)
    healthEndpointPath: EndpointPath
    infoEndpointPath: EndpointPath
    httpPort: Port
    securePort: Port
    hostName: str = Field(pattern=r"^[A-Za-z0-9.-]{1,253}$")
    dataCenterInfoName: str = Field(min_length=1, max_length=64)
    sslPreferred: bool = False
    leaseInfo: LeaseInfo = Field(default_factory=LeaseInfo)
