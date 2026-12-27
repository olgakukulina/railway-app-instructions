package com.railway.gateway.application.service;

import com.fasterxml.jackson.databind.JsonNode;
import com.railway.gateway.api.dto.CreateTaskResponse;
import com.railway.gateway.api.dto.TaskContentRequest;
import com.railway.gateway.api.dto.TaskContentResponse;
import com.railway.gateway.api.dto.TaskDetailsResponse;
import com.railway.gateway.api.dto.TaskPageResponse;
import com.railway.gateway.api.dto.TaskSourcePartsResponse;
import com.railway.gateway.api.dto.TaskStatusResponse;
import com.railway.gateway.domain.enums.TaskStatus;
import org.springframework.core.io.Resource;
import org.springframework.web.multipart.MultipartFile;

import java.time.LocalDateTime;
import java.util.List;
import java.util.UUID;

public interface TaskService {

    CreateTaskResponse createTask(UUID userId, MultipartFile file);

    TaskDetailsResponse getTask(UUID userId, UUID taskId);

    TaskPageResponse getTasks(UUID userId, int page, int size, String sort, TaskStatus status,
                              LocalDateTime createdFrom, LocalDateTime createdTo);

    TaskStatusResponse getTaskStatus(UUID userId, UUID taskId);

    TaskSourcePartsResponse getTaskSourceParts(UUID userId, UUID taskId);

    TaskStatusResponse uploadSourceParts(UUID userId, UUID taskId, MultipartFile planFile, MultipartFile profileFile);

    TaskStatusResponse skipSourceParts(UUID userId, UUID taskId);

    void deleteTask(UUID userId, UUID taskId);

    default Resource downloadTask(UUID userId, UUID taskId) {
        return downloadTask(userId, taskId, "pdf");
    }

    Resource downloadTask(UUID userId, UUID taskId, String format);

    TaskContentResponse getTaskContent(UUID userId, UUID taskId);

    TaskContentResponse saveTaskContent(UUID userId, UUID taskId, TaskContentRequest request);

    JsonNode getTaskSlopes(UUID userId, UUID taskId);

    JsonNode getSlopeDrawings(UUID userId, UUID taskId);

    Resource getSlopeDrawing(UUID userId, UUID taskId, int page);

    TaskStatusResponse saveTaskSlopes(UUID userId, UUID taskId, JsonNode slopes);

    void updateStatusToParsing(UUID taskId);

    void markParsed(UUID taskId, String parsedContentObjectKey, boolean slopeReviewReady, List<String> missingParts);

    void updateStatusToGenerating(UUID taskId);

    void markGenerated(UUID taskId, String generatedInstructionObjectKey);

    void updateStatusToAssembling(UUID taskId);

    void markCompleted(UUID taskId, String resultMinioObjectName);

    void markFailed(UUID taskId, String errorMessage);
}
