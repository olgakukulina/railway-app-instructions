package com.railway.gateway.infrastructure.config;

import com.railway.gateway.api.dto.ErrorResponse;
import com.railway.gateway.domain.exception.infrastructure.FileUploadException;
import com.railway.gateway.domain.exception.infrastructure.ObjectNotFoundException;
import com.railway.gateway.domain.valueobject.BucketType;
import org.junit.jupiter.api.Test;
import org.springframework.mock.web.MockHttpServletRequest;

import static org.assertj.core.api.Assertions.assertThat;

class GlobalExceptionHandlerTest {

    private final GlobalExceptionHandler handler = new GlobalExceptionHandler();
    private final MockHttpServletRequest request = new MockHttpServletRequest("GET", "/api/v1/tasks/1/result");

    @Test
    void failedUploadDoesNotExposeStorageDetails() {
        var response = handler.handleFileUploadException(
                new FileUploadException(BucketType.SOURCE_DOCUMENTS, "private-object-id"), request);

        assertThat(response.getStatusCode().value()).isEqualTo(500);
        assertThat(response.getBody()).extracting(ErrorResponse::detail)
                .isEqualTo("An unexpected error occurred. Please try again later.");
    }

    @Test
    void missingFileDoesNotExposeStorageDetails() {
        var response = handler.handleObjectNotFoundException(
                new ObjectNotFoundException(BucketType.SOURCE_DOCUMENTS, "private-object-id"), request);

        assertThat(response.getStatusCode().value()).isEqualTo(404);
        assertThat(response.getBody()).extracting(ErrorResponse::detail)
                .isEqualTo("Requested file was not found");
    }
}
