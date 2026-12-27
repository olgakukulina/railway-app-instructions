package com.railway.gateway.api.dto;

import io.swagger.v3.oas.annotations.media.Schema;

@Schema(description = "Whether the technical passport contains plan/profile drawings")
public record TaskSourcePartsResponse(
        @Schema(description = "Schema/plan drawing is already present")
        boolean planPresent,

        @Schema(description = "Longitudinal profile drawing is already present")
        boolean profilePresent,

        @Schema(description = "Schema/plan drawing is missing and should be uploaded")
        boolean planMissing,

        @Schema(description = "Longitudinal profile drawing is missing and should be uploaded")
        boolean profileMissing
) {
}
