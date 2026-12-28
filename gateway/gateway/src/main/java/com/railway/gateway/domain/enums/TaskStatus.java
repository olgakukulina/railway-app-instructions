package com.railway.gateway.domain.enums;

public enum TaskStatus {
    CREATED,
    PARSING,
    NEEDS_PARTS,
    PARSED,
    GENERATING,
    GENERATED,
    ASSEMBLING,
    COMPLETED,
    FAILED
}
