package com.railway.gateway.infrastructure.service;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ArrayNode;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.railway.gateway.api.dto.CreateTaskResponse;
import com.railway.gateway.api.dto.TaskContentRequest;
import com.railway.gateway.api.dto.TaskContentResponse;
import com.railway.gateway.api.dto.TaskDetailsResponse;
import com.railway.gateway.api.dto.TaskPageResponse;
import com.railway.gateway.api.dto.TaskSourcePartsResponse;
import com.railway.gateway.api.dto.TaskStatusResponse;
import com.railway.gateway.api.dto.TaskSummaryResponse;
import com.railway.gateway.application.mapper.TaskMapper;
import com.railway.gateway.application.service.TaskService;
import com.railway.gateway.application.validator.FileValidator;
import com.railway.gateway.domain.entity.Task;
import com.railway.gateway.domain.entity.User;
import com.railway.gateway.domain.enums.TaskStatus;
import com.railway.gateway.domain.event.GeneratedEvent;
import com.railway.gateway.domain.event.ParsedEvent;
import com.railway.gateway.domain.event.SourcePart;
import com.railway.gateway.domain.event.SourcePartsUploadedEvent;
import com.railway.gateway.domain.event.TaskCreatedEvent;
import com.railway.gateway.domain.exception.TaskNotFoundException;
import com.railway.gateway.domain.exception.UserNotFoundException;
import com.railway.gateway.domain.exception.application.ResultFileNotFoundException;
import com.railway.gateway.domain.exception.application.TaskNotCompletedException;
import com.railway.gateway.domain.exception.infrastructure.FileDownloadException;
import com.railway.gateway.domain.exception.infrastructure.FileUploadException;
import com.railway.gateway.domain.exception.infrastructure.ObjectNotFoundException;
import com.railway.gateway.domain.repository.TaskRepository;
import com.railway.gateway.domain.repository.UserRepository;
import com.railway.gateway.domain.service.EventPublisher;
import com.railway.gateway.domain.service.MinioService;
import com.railway.gateway.domain.valueobject.BucketType;
import com.railway.gateway.infrastructure.properties.RabbitMqProperties;
import com.railway.gateway.infrastructure.repository.TaskSpecification;
import lombok.RequiredArgsConstructor;
import lombok.extern.slf4j.Slf4j;
import org.springframework.core.io.InputStreamResource;
import org.springframework.core.io.Resource;
import org.springframework.http.HttpStatus;
import org.springframework.data.domain.Page;
import org.springframework.data.domain.PageRequest;
import org.springframework.data.domain.Pageable;
import org.springframework.data.domain.Sort;
import org.springframework.data.jpa.domain.Specification;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;
import org.springframework.web.multipart.MultipartFile;
import org.springframework.web.server.ResponseStatusException;

import java.io.ByteArrayInputStream;
import java.io.IOException;
import java.io.InputStream;
import java.nio.charset.StandardCharsets;
import java.time.LocalDateTime;
import java.util.ArrayList;
import java.util.EnumSet;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Set;
import java.util.UUID;

@Slf4j
@Service
@RequiredArgsConstructor
public class TaskServiceImpl implements TaskService {

    private static final Set<TaskStatus> CONTENT_READY_STATUSES = EnumSet.of(
            TaskStatus.GENERATED,
            TaskStatus.ASSEMBLING,
            TaskStatus.COMPLETED
    );
    private static final String PART_PLAN = "plan";
    private static final String PART_PROFILE = "profile";

    private final TaskRepository taskRepository;
    private final UserRepository userRepository;
    private final MinioService minioService;
    private final EventPublisher eventPublisher;
    private final FileValidator fileValidator;
    private final TaskMapper taskMapper;
    private final RabbitMqProperties rabbitMqProperties;
    private final ObjectMapper objectMapper;

    @Override
    @Transactional
    public CreateTaskResponse createTask(UUID userId, MultipartFile file) {
        log.info("Creating task for user: {}, file: {}", userId, file.getOriginalFilename());

        fileValidator.validate(file);

        User user = userRepository.findById(userId)
                .orElseThrow(() -> new UserNotFoundException(userId));

        String contentType = file.getContentType();
        if (contentType == null || contentType.isBlank()) {
            contentType = "application/octet-stream";
        }
        // safety: DB column is VARCHAR(255)
        if (contentType.length() > 255) {
            contentType = contentType.substring(0, 255);
        }

        Task task = Task.builder()
                .user(user)
                .originalFileName(file.getOriginalFilename())
                .originalFileType(contentType)
                .status(TaskStatus.CREATED)
                .minioObjectName("temp")
                .build();

        task = taskRepository.save(task);

        String objectKey = minioService.generateObjectKey(task.getId(), file.getOriginalFilename());
        task.setMinioObjectName(objectKey);

        try (InputStream inputStream = file.getInputStream()) {
            minioService.upload(
                    BucketType.SOURCE_DOCUMENTS,
                    objectKey,
                    inputStream,
                    file.getSize(),
                    file.getContentType()
            );
        } catch (IOException e) {
            throw new FileUploadException(BucketType.SOURCE_DOCUMENTS, objectKey, e);
        }

        task = taskRepository.save(task);

        TaskCreatedEvent event = new TaskCreatedEvent(
                task.getId(),
                userId,
                file.getOriginalFilename(),
                objectKey
        );
        eventPublisher.publish(event);

        log.info("Task created successfully: taskId={}, userId={}", task.getId(), userId);

        return taskMapper.toCreateTaskResponse(task);
    }

    @Override
    @Transactional(readOnly = true)
    public TaskSourcePartsResponse getTaskSourceParts(UUID userId, UUID taskId) {
        Task task = taskRepository.findByIdAndUserId(taskId, userId)
                .orElseThrow(() -> new TaskNotFoundException(taskId, userId));
        if (task.getParsedContentObjectKey() == null || task.getParsedContentObjectKey().isBlank()) {
            throw new ResponseStatusException(HttpStatus.CONFLICT, "Документ ещё не разобран.");
        }
        Set<String> present = drawingKinds(readParsedJson(task.getParsedContentObjectKey()));
        boolean planPresent = present.contains(PART_PLAN);
        boolean profilePresent = present.contains(PART_PROFILE);
        return new TaskSourcePartsResponse(planPresent, profilePresent, !planPresent, !profilePresent);
    }

    @Override
    @Transactional
    public TaskStatusResponse uploadSourceParts(UUID userId, UUID taskId,
                                                 MultipartFile planFile, MultipartFile profileFile) {
        Task task = taskRepository.findLockedById(taskId)
                .filter(row -> row.getUser().getId().equals(userId))
                .orElseThrow(() -> new TaskNotFoundException(taskId, userId));
        if (task.getStatus() != TaskStatus.NEEDS_PARTS) {
            throw new ResponseStatusException(HttpStatus.CONFLICT,
                    "Дополнительные части можно загрузить только на этапе ожидания чертежей.");
        }
        String parsedKey = task.getParsedContentObjectKey();
        if (parsedKey == null || parsedKey.isBlank()) {
            throw new ResponseStatusException(HttpStatus.CONFLICT, "Документ ещё не разобран.");
        }

        boolean hasPlan = planFile != null && !planFile.isEmpty();
        boolean hasProfile = profileFile != null && !profileFile.isEmpty();
        if (!hasPlan && !hasProfile) {
            throw new ResponseStatusException(HttpStatus.BAD_REQUEST, "Выберите схему или продольный профиль.");
        }

        Set<String> missing = missingSourceParts(readParsedJson(parsedKey));
        if (hasPlan && !missing.contains(PART_PLAN)) {
            throw new ResponseStatusException(HttpStatus.CONFLICT, "Схема уже есть в документе.");
        }
        if (hasProfile && !missing.contains(PART_PROFILE)) {
            throw new ResponseStatusException(HttpStatus.CONFLICT, "Продольный профиль уже есть в документе.");
        }
        if (hasPlan) {
            fileValidator.validateDrawing(planFile);
        }
        if (hasProfile) {
            fileValidator.validateDrawing(profileFile);
        }

        List<SourcePart> uploadedParts = new ArrayList<>();
        List<String> uploadedKeys = new ArrayList<>();
        try {
            if (hasPlan) {
                SourcePart part = uploadSourcePart(taskId, planFile, PART_PLAN);
                uploadedParts.add(part);
                uploadedKeys.add(part.getObjectKey());
                task.setPlanFileName(part.getFileName());
                task.setPlanMinioObjectName(part.getObjectKey());
            }
            if (hasProfile) {
                SourcePart part = uploadSourcePart(taskId, profileFile, PART_PROFILE);
                uploadedParts.add(part);
                uploadedKeys.add(part.getObjectKey());
                task.setProfileFileName(part.getFileName());
                task.setProfileMinioObjectName(part.getObjectKey());
            }
        } catch (RuntimeException exception) {
            for (String key : uploadedKeys) {
                try {
                    minioService.delete(BucketType.SOURCE_DOCUMENTS, key);
                } catch (Exception cleanupError) {
                    log.warn("Failed to clean up source part: taskId={}, key={}", taskId, key, cleanupError);
                }
            }
            throw exception;
        }

        task.setStatus(TaskStatus.PARSING);
        taskRepository.save(task);

        SourcePartsUploadedEvent event = new SourcePartsUploadedEvent(
                taskId, parsedKey, uploadedParts
        );
        eventPublisher.publishToDocumentExchange(
                event, rabbitMqProperties.getRoutingKey().getDocumentParse()
        );
        log.info("Source parts uploaded: taskId={}, parts={}", taskId,
                uploadedParts.stream().map(SourcePart::getKind).toList());
        return taskMapper.toTaskStatusResponse(task);
    }

    @Override
    @Transactional
    public TaskStatusResponse skipSourceParts(UUID userId, UUID taskId) {
        Task task = taskRepository.findLockedById(taskId)
                .filter(row -> row.getUser().getId().equals(userId))
                .orElseThrow(() -> new TaskNotFoundException(taskId, userId));
        if (task.getStatus() != TaskStatus.NEEDS_PARTS) {
            throw new ResponseStatusException(HttpStatus.CONFLICT,
                    "Пропустить загрузку чертежей можно только на этапе ожидания.");
        }
        if (task.getParsedContentObjectKey() == null || task.getParsedContentObjectKey().isBlank()) {
            throw new ResponseStatusException(HttpStatus.CONFLICT, "Документ ещё не разобран.");
        }
        task.setPartsSkipped(true);
        task.setStatus(TaskStatus.PARSING);
        taskRepository.save(task);
        publishAiWork(task, true);
        log.info("Source parts upload skipped: taskId={}", taskId);
        return taskMapper.toTaskStatusResponse(task);
    }

    private SourcePart uploadSourcePart(UUID taskId, MultipartFile file, String kind) {
        String fileName = file.getOriginalFilename();
        String contentType = file.getContentType();
        if (contentType == null || contentType.isBlank()) {
            contentType = "application/octet-stream";
        }
        if (contentType.length() > 255) {
            contentType = contentType.substring(0, 255);
        }
        String objectKey = minioService.generateObjectKey(taskId, fileName);
        try (InputStream inputStream = file.getInputStream()) {
            minioService.upload(
                    BucketType.SOURCE_DOCUMENTS,
                    objectKey,
                    inputStream,
                    file.getSize(),
                    contentType
            );
        } catch (IOException e) {
            throw new FileUploadException(BucketType.SOURCE_DOCUMENTS, objectKey, e);
        }
        return new SourcePart(kind, fileName, objectKey, contentType);
    }

    private ObjectNode readParsedJson(String key) {
        try (InputStream input = minioService.download(BucketType.PARSED_JSON, key)) {
            if (objectMapper.readTree(input) instanceof ObjectNode parsed) {
                return parsed;
            }
        } catch (IOException e) {
            throw new FileDownloadException(BucketType.PARSED_JSON, key, e);
        }
        throw new IllegalStateException("Parsed document is not a JSON object: " + key);
    }

    private static Set<String> drawingKinds(ObjectNode parsed) {
        Set<String> present = new LinkedHashSet<>();
        for (JsonNode drawing : parsed.path("drawings")) {
            String kind = drawing.path("kind").asText("");
            if (PART_PLAN.equals(kind) || PART_PROFILE.equals(kind)) {
                present.add(kind);
            }
        }
        return present;
    }

    private static Set<String> missingSourceParts(ObjectNode parsed) {
        Set<String> present = drawingKinds(parsed);
        Set<String> missing = new LinkedHashSet<>();
        if (!present.contains(PART_PLAN)) {
            missing.add(PART_PLAN);
        }
        if (!present.contains(PART_PROFILE)) {
            missing.add(PART_PROFILE);
        }
        return missing;
    }

    @Override
    @Transactional(readOnly = true)
    public TaskDetailsResponse getTask(UUID userId, UUID taskId) {
        log.debug("Getting task: taskId={}, userId={}", taskId, userId);

        Task task = taskRepository.findByIdAndUserId(taskId, userId)
                .orElseThrow(() -> new TaskNotFoundException(taskId, userId));

        return taskMapper.toTaskDetailsResponse(task);
    }

    @Override
    @Transactional(readOnly = true)
    public TaskPageResponse getTasks(UUID userId, int page, int size, String sort,
                                     TaskStatus status, LocalDateTime createdFrom, LocalDateTime createdTo) {
        log.debug("Getting tasks: userId={}, page={}, size={}, status={}, createdFrom={}, createdTo={}",
                userId, page, size, status, createdFrom, createdTo);

        if (!userRepository.existsById(userId)) {
            throw new UserNotFoundException(userId);
        }

        Specification<Task> specification = TaskSpecification.filterBy(userId, status, createdFrom, createdTo);
        Pageable pageable = PageRequest.of(page, size, parseSort(sort));

        Page<Task> taskPage = taskRepository.findAll(specification, pageable);

        List<TaskSummaryResponse> tasks = taskPage.getContent().stream()
                .map(taskMapper::toTaskSummaryResponse)
                .toList();

        log.debug("Found {} tasks for user: {}", tasks.size(), userId);

        return new TaskPageResponse(
                tasks,
                taskPage.getTotalElements(),
                taskPage.getTotalPages(),
                taskPage.getNumber(),
                taskPage.getSize()
        );
    }

    @Override
    @Transactional(readOnly = true)
    public TaskStatusResponse getTaskStatus(UUID userId, UUID taskId) {
        log.debug("Getting task status: taskId={}, userId={}", taskId, userId);

        Task task = taskRepository.findByIdAndUserId(taskId, userId)
                .orElseThrow(() -> new TaskNotFoundException(taskId, userId));

        return taskMapper.toTaskStatusResponse(task);
    }

    @Override
    @Transactional
    public void deleteTask(UUID userId, UUID taskId) {
        log.info("Deleting task: taskId={}, userId={}", taskId, userId);

        Task task = taskRepository.findByIdAndUserId(taskId, userId)
                .orElseThrow(() -> new TaskNotFoundException(taskId, userId));

        try {
            if (task.getMinioObjectName() != null) {
                minioService.delete(BucketType.SOURCE_DOCUMENTS, task.getMinioObjectName());
            }
            if (task.getPlanMinioObjectName() != null) {
                minioService.delete(BucketType.SOURCE_DOCUMENTS, task.getPlanMinioObjectName());
            }
            if (task.getProfileMinioObjectName() != null) {
                minioService.delete(BucketType.SOURCE_DOCUMENTS, task.getProfileMinioObjectName());
            }
            if (task.getParsedContentObjectKey() != null) {
                minioService.delete(BucketType.PARSED_JSON, task.getParsedContentObjectKey());
            }
            if (task.getGeneratedInstructionObjectKey() != null) {
                minioService.delete(BucketType.GENERATED_JSON, task.getGeneratedInstructionObjectKey());
            }
            if (task.getResultMinioObjectName() != null) {
                minioService.delete(BucketType.RESULT_DOCUMENTS, task.getResultMinioObjectName());
            }
        } catch (Exception e) {
            log.warn("Failed to delete files from MinIO for task: {}", taskId, e);
        }

        taskRepository.delete(task);

        log.info("Task deleted successfully: taskId={}, userId={}", taskId, userId);
    }

    @Override
    @Transactional(readOnly = true)
    public Resource downloadTask(UUID userId, UUID taskId, String format) {
        log.info("Downloading task result: taskId={}, userId={}, format={}", taskId, userId, format);

        Task task = taskRepository.findByIdAndUserId(taskId, userId)
                .orElseThrow(() -> new TaskNotFoundException(taskId, userId));

        if (task.getStatus() != TaskStatus.COMPLETED) {
            throw new TaskNotCompletedException(taskId, task.getStatus());
        }

        if (task.getResultMinioObjectName() == null || task.getResultMinioObjectName().isBlank()) {
            throw new ResultFileNotFoundException(taskId);
        }

        String objectName = task.getResultMinioObjectName()
                .replaceFirst("\\.[^./]+$", "." + format);

        try {
            InputStream inputStream = minioService.download(
                    BucketType.RESULT_DOCUMENTS,
                    objectName
            );

            log.info("Task result downloaded successfully: taskId={}, userId={}", taskId, userId);

            return new InputStreamResource(inputStream);
        } catch (ObjectNotFoundException e) {
            throw new ResultFileNotFoundException(taskId, e);
        }
    }

    @Override
    @Transactional(readOnly = true)
    public TaskContentResponse getTaskContent(UUID userId, UUID taskId) {
        log.info("Getting task content: taskId={}, userId={}", taskId, userId);
        Task task = requireTaskWithGeneratedJson(userId, taskId);
        return readContentFromGeneratedJson(task);
    }

    @Override
    @Transactional
    public TaskContentResponse saveTaskContent(UUID userId, UUID taskId, TaskContentRequest request) {
        log.info("Saving task content: taskId={}, userId={}", taskId, userId);
        Task task = requireTaskWithGeneratedJson(userId, taskId);
        String key = task.getGeneratedInstructionObjectKey();

        try (InputStream inputStream = minioService.download(BucketType.GENERATED_JSON, key)) {
            ObjectNode root = (ObjectNode) objectMapper.readTree(inputStream);
            ArrayNode sections = objectMapper.createArrayNode();
            ObjectNode section = objectMapper.createObjectNode();
            section.put("id", "0001");
            section.put("order", 1);
            section.put("title", "Инструкция");
            section.put("text", request.content());
            sections.add(section);
            root.set("sections", sections);

            byte[] bytes = objectMapper.writerWithDefaultPrettyPrinter().writeValueAsBytes(root);
            minioService.upload(
                    BucketType.GENERATED_JSON,
                    key,
                    new ByteArrayInputStream(bytes),
                    bytes.length,
                    "application/json"
            );
            log.info("Task content saved: taskId={}, bytes={}", taskId, bytes.length);
            return new TaskContentResponse(
                    taskId,
                    request.content(),
                    textOrEmpty(root, "station_name"),
                    textOrEmpty(root, "organization"),
                    textOrEmpty(root, "region"),
                    textOrEmpty(root, "track"),
                    textOrEmpty(root, "locomotives"),
                    textOrEmpty(root, "junction"),
                    textOrEmpty(root, "safety_devices")
            );
        } catch (ObjectNotFoundException e) {
            throw new ResultFileNotFoundException(taskId, e);
        } catch (IOException e) {
            throw new FileDownloadException(BucketType.GENERATED_JSON, key, e);
        }
    }

    private Task requireTaskWithGeneratedJson(UUID userId, UUID taskId) {
        Task task = taskRepository.findByIdAndUserId(taskId, userId)
                .orElseThrow(() -> new TaskNotFoundException(taskId, userId));

        if (!CONTENT_READY_STATUSES.contains(task.getStatus())) {
            throw new TaskNotCompletedException(taskId, task.getStatus());
        }
        if (task.getGeneratedInstructionObjectKey() == null || task.getGeneratedInstructionObjectKey().isBlank()) {
            throw new ResultFileNotFoundException(taskId);
        }
        return task;
    }

    private TaskContentResponse readContentFromGeneratedJson(Task task) {
        String key = task.getGeneratedInstructionObjectKey();
        try (InputStream inputStream = minioService.download(BucketType.GENERATED_JSON, key)) {
            JsonNode root = objectMapper.readTree(inputStream);
            List<String> parts = new ArrayList<>();
            JsonNode sections = root.path("sections");
            if (sections.isArray()) {
                for (JsonNode section : sections) {
                    String title = section.path("title").asText("").trim();
                    String text = section.path("text").asText("").trim();
                    if (!title.isEmpty()) {
                        parts.add(title);
                    }
                    if (!text.isEmpty()) {
                        parts.add(text);
                    }
                }
            }
            String content = String.join("\n\n", parts).trim();
            if (content.isEmpty()) {
                content = objectMapper.writerWithDefaultPrettyPrinter().writeValueAsString(root);
            }
            return new TaskContentResponse(
                    task.getId(),
                    content,
                    textOrEmpty(root, "station_name"),
                    textOrEmpty(root, "organization"),
                    textOrEmpty(root, "region"),
                    textOrEmpty(root, "track"),
                    textOrEmpty(root, "locomotives"),
                    textOrEmpty(root, "junction"),
                    textOrEmpty(root, "safety_devices")
            );
        } catch (ObjectNotFoundException e) {
            throw new ResultFileNotFoundException(task.getId(), e);
        } catch (IOException e) {
            throw new FileDownloadException(BucketType.GENERATED_JSON, key, e);
        }
    }

    private static String textOrEmpty(JsonNode root, String field) {
        JsonNode node = root.get(field);
        return node == null || node.isNull() ? "" : node.asText("");
    }

    @Override
    @Transactional
    public void updateStatusToParsing(UUID taskId) {
        Task task = taskRepository.findById(taskId).orElse(null);

        if (task == null) {
            log.warn("Task not found for PARSING_STARTED event: taskId={}", taskId);
            return;
        }

        TaskStatus oldStatus = task.getStatus();
        task.setStatus(TaskStatus.PARSING);
        taskRepository.save(task);

        log.info("Task status updated: taskId={}, oldStatus={}, newStatus=PARSING", taskId, oldStatus);
    }

    @Override
    @Transactional
    public void markParsed(UUID taskId, String parsedContentObjectKey, boolean slopeReviewReady,
                           List<String> missingParts) {
        Task task = taskRepository.findLockedById(taskId).orElse(null);

        if (task == null) {
            log.warn("Task not found for PARSED event: taskId={}", taskId);
            return;
        }

        if (parsedContentObjectKey == null || parsedContentObjectKey.isBlank()) {
            throw new IllegalArgumentException("parsedContentObjectKey is required");
        }
        if (slopeReviewReady) {
            if (parsedContentObjectKey.equals(task.getParsedContentObjectKey())) {
                if (task.getStatus() == TaskStatus.PARSING || task.getStatus() == TaskStatus.NEEDS_PARTS) {
                    task.setStatus(TaskStatus.PARSED);
                    taskRepository.save(task);
                }
            }
            return;
        }
        if (task.getStatus() != TaskStatus.PARSING
                && task.getStatus() != TaskStatus.CREATED
                && task.getStatus() != TaskStatus.NEEDS_PARTS) {
            return;
        }
        if (task.getParsedContentObjectKey() != null
                && !task.getParsedContentObjectKey().equals(parsedContentObjectKey)) {
            log.warn("Parsed content key does not match task: taskId={}, storedKey={}, eventKey={}",
                    taskId, task.getParsedContentObjectKey(), parsedContentObjectKey);
            return;
        }
        if (task.getParsedContentObjectKey() == null) {
            task.setParsedContentObjectKey(parsedContentObjectKey);
        }

        if (!task.isPartsSkipped() && missingParts != null && !missingParts.isEmpty()) {
            task.setStatus(TaskStatus.NEEDS_PARTS);
            taskRepository.save(task);
            log.info("Task awaits source parts: taskId={}, missing={}", taskId, missingParts);
            return;
        }

        task.setStatus(TaskStatus.PARSING);
        taskRepository.save(task);
        publishAiWork(task, true);
        log.info("Task parsed, forwarding to slope preparation: taskId={}, partsSkipped={}",
                taskId, task.isPartsSkipped());
    }

    private void publishAiWork(Task task, boolean prepareSlopes) {
        ParsedEvent aiWorkEvent = new ParsedEvent(task.getId(), task.getParsedContentObjectKey());
        aiWorkEvent.setPrepareSlopes(prepareSlopes);
        eventPublisher.publishToDocumentExchange(
                aiWorkEvent,
                rabbitMqProperties.getRoutingKey().getAiAnalyze()
        );
    }

    @Override
    @Transactional(readOnly = true)
    public JsonNode getTaskSlopes(UUID userId, UUID taskId) {
        Task task = taskRepository.findByIdAndUserId(taskId, userId)
                .orElseThrow(() -> new TaskNotFoundException(taskId, userId));
        ObjectNode passport = readPassportForSlopeReview(task);
        JsonNode saved = passport.path("track_slopes");
        ArrayNode review = (ArrayNode) passport.get("slope_review");
        JsonNode segments = passport.path("segment_slopes");
        for (JsonNode row : review) {
            JsonNode value = row.has("id")
                    ? segments.get(row.path("id").asText())
                    : saved.get(row.path("pathNumber").asText());
            if (value != null) {
                ((ObjectNode) row).set("slope", value);
            }
        }
        return review;
    }

    @Override
    @Transactional
    public TaskStatusResponse saveTaskSlopes(UUID userId, UUID taskId, JsonNode slopes) {
        Task task = taskRepository.findLockedById(taskId)
                .filter(row -> row.getUser().getId().equals(userId))
                .orElseThrow(() -> new TaskNotFoundException(taskId, userId));
        ObjectNode passport = readPassportForSlopeReview(task);
        JsonNode review = passport.get("slope_review");
        if (!slopes.isObject() || slopes.size() != review.size()) {
            throw new ResponseStatusException(HttpStatus.BAD_REQUEST, "Передайте уклон для каждой строки или пустое значение.");
        }
        ObjectNode validated = objectMapper.createObjectNode();
        ObjectNode segments = objectMapper.createObjectNode();
        for (JsonNode row : review) {
            boolean segment = row.has("id");
            String id = segment ? row.path("id").asText() : row.path("pathNumber").asText();
            double min = segment ? -60 : 0;
            double max = segment ? 60 : 1000;
            JsonNode value = slopes.get(id);
            if (value == null || (!value.isNull() && (!value.isNumber()
                    || !Double.isFinite(value.doubleValue()) || value.doubleValue() < min || value.doubleValue() > max))) {
                throw new ResponseStatusException(HttpStatus.BAD_REQUEST, "Укажите допустимое значение уклона или оставьте поле пустым.");
            }
            JsonNode detected = row.path("slope");
            if (value.isNull() ? !detected.isNull() : !detected.isNumber()
                    || value.doubleValue() != detected.doubleValue()) {
                (segment ? segments : validated).set(id, value);
            }
        }
        passport.set("track_slopes", validated);
        passport.set("segment_slopes", segments);
        String key = task.getParsedContentObjectKey();
        try {
            byte[] bytes = objectMapper.writeValueAsBytes(passport);
            minioService.upload(BucketType.PARSED_JSON, key, new ByteArrayInputStream(bytes), bytes.length, "application/json");
        } catch (IOException e) {
            throw new FileUploadException(BucketType.PARSED_JSON, key, e);
        }
        task.setStatus(TaskStatus.GENERATING);
        publishAiWork(task, false);
        return taskMapper.toTaskStatusResponse(task);
    }

    @Override
    @Transactional(readOnly = true)
    public JsonNode getSlopeDrawings(UUID userId, UUID taskId) {
        Task task = taskRepository.findByIdAndUserId(taskId, userId)
                .orElseThrow(() -> new TaskNotFoundException(taskId, userId));
        ObjectNode passport = readPassportForSlopeReview(task);
        ArrayNode pages = objectMapper.createArrayNode();
        for (JsonNode drawing : passport.path("drawings")) {
            int page = drawing.path("page").asInt();
            if (page != 0) {
                ObjectNode item = pages.addObject()
                        .put("page", page)
                        .put("kind", drawing.path("kind").asText());
                String label = drawing.path("label").asText("");
                if (!label.isBlank()) {
                    item.put("label", label);
                }
            }
        }
        if (hasSourcePdf(task)) {
            pages.addObject().put("page", 0).put("kind", "source");
        }
        return pages;
    }

    private boolean hasSourcePdf(Task task) {
        return task.getMinioObjectName() != null
                && task.getOriginalFileName().toLowerCase(java.util.Locale.ROOT).endsWith(".pdf");
    }

    @Override
    @Transactional(readOnly = true)
    public Resource getSlopeDrawing(UUID userId, UUID taskId, int page) {
        Task task = taskRepository.findByIdAndUserId(taskId, userId)
                .orElseThrow(() -> new TaskNotFoundException(taskId, userId));
        ObjectNode passport = readPassportForSlopeReview(task);
        // Page zero opens the full passport when the parser missed a drawing.
        if (page == 0 && hasSourcePdf(task)) {
            return new InputStreamResource(minioService.download(BucketType.SOURCE_DOCUMENTS, task.getMinioObjectName()));
        }
        for (JsonNode drawing : passport.path("drawings")) {
            String key = drawing.path("object_key").asText("");
            if (page != 0 && drawing.path("page").asInt() == page
                    && key.matches("[0-9]{4}/[0-9]{2}/" + taskId + "/drawings/[a-zA-Z0-9_-]+[.]png")) {
                return new InputStreamResource(minioService.download(BucketType.PARSED_JSON, key));
            }
        }
        throw new ResponseStatusException(HttpStatus.NOT_FOUND, "Чертёж не найден.");
    }

    private ObjectNode readPassportForSlopeReview(Task task) {
        String key = task.getParsedContentObjectKey();
        if (task.getStatus() != TaskStatus.PARSED || key == null) {
            throw new ResponseStatusException(HttpStatus.CONFLICT, "Проверка уклонов недоступна на текущем этапе.");
        }
        try (InputStream input = minioService.download(BucketType.PARSED_JSON, key)) {
            if (objectMapper.readTree(input) instanceof ObjectNode passport && passport.path("slope_review").isArray()) {
                return passport;
            }
        } catch (IOException e) {
            throw new FileDownloadException(BucketType.PARSED_JSON, key, e);
        }
        throw new ResponseStatusException(HttpStatus.CONFLICT, "Данные проверки уклонов отсутствуют.");
    }

    @Override
    @Transactional
    public void updateStatusToGenerating(UUID taskId) {
        Task task = taskRepository.findById(taskId).orElse(null);

        if (task == null) {
            log.warn("Task not found for GENERATING_STARTED event: taskId={}", taskId);
            return;
        }

        TaskStatus oldStatus = task.getStatus();
        task.setStatus(TaskStatus.GENERATING);
        taskRepository.save(task);

        log.info("Task status updated: taskId={}, oldStatus={}, newStatus=GENERATING", taskId, oldStatus);
    }

    @Override
    @Transactional
    public void markGenerated(UUID taskId, String generatedInstructionObjectKey) {
        Task task = taskRepository.findById(taskId).orElse(null);

        if (task == null) {
            log.warn("Task not found for GENERATED event: taskId={}", taskId);
            return;
        }

        TaskStatus oldStatus = task.getStatus();
        task.setStatus(TaskStatus.GENERATED);
        if (generatedInstructionObjectKey != null && !generatedInstructionObjectKey.isBlank()) {
            task.setGeneratedInstructionObjectKey(generatedInstructionObjectKey);
        }
        taskRepository.save(task);

        log.info("Task status updated: taskId={}, oldStatus={}, newStatus=GENERATED", taskId, oldStatus);

        // Запускаем следующий этап пайплайна: Assembler Service
        GeneratedEvent assembleWorkEvent = new GeneratedEvent(taskId, generatedInstructionObjectKey);
        eventPublisher.publishToDocumentExchange(
                assembleWorkEvent,
                rabbitMqProperties.getRoutingKey().getAssembleDocument()
        );
        log.info("Dispatched Assembler work: taskId={}, routingKey={}", taskId,
                rabbitMqProperties.getRoutingKey().getAssembleDocument());
    }

    @Override
    @Transactional
    public void updateStatusToAssembling(UUID taskId) {
        Task task = taskRepository.findById(taskId).orElse(null);

        if (task == null) {
            log.warn("Task not found for ASSEMBLING_STARTED event: taskId={}", taskId);
            return;
        }

        TaskStatus oldStatus = task.getStatus();
        task.setStatus(TaskStatus.ASSEMBLING);
        taskRepository.save(task);

        log.info("Task status updated: taskId={}, oldStatus={}, newStatus=ASSEMBLING", taskId, oldStatus);
    }

    @Override
    @Transactional
    public void markCompleted(UUID taskId, String resultMinioObjectName) {
        Task task = taskRepository.findById(taskId).orElse(null);

        if (task == null) {
            log.warn("Task not found for COMPLETED event: taskId={}", taskId);
            return;
        }

        TaskStatus oldStatus = task.getStatus();
        task.setStatus(TaskStatus.COMPLETED);
        task.setResultMinioObjectName(resultMinioObjectName);
        taskRepository.save(task);

        log.info("Task status updated: taskId={}, oldStatus={}, newStatus=COMPLETED", taskId, oldStatus);
    }

    @Override
    @Transactional
    public void markFailed(UUID taskId, String errorMessage) {
        Task task = taskRepository.findById(taskId).orElse(null);

        if (task == null) {
            log.warn("Task not found for FAILED event: taskId={}", taskId);
            return;
        }

        TaskStatus oldStatus = task.getStatus();
        task.setStatus(TaskStatus.FAILED);
        task.setErrorMessage(errorMessage);
        taskRepository.save(task);

        log.info("Task status updated: taskId={}, oldStatus={}, newStatus=FAILED, error={}",
                taskId, oldStatus, errorMessage);
    }

    private Sort parseSort(String sort) {
        if (sort == null || sort.isBlank()) {
            return Sort.by(Sort.Direction.DESC, "createdAt");
        }

        String[] parts = sort.split(",");
        Sort.Direction direction = Sort.Direction.ASC;
        String property = "createdAt";

        if (parts.length >= 1) {
            property = parts[0].trim();
        }
        if (parts.length >= 2 && parts[1].trim().equalsIgnoreCase("desc")) {
            direction = Sort.Direction.DESC;
        }

        return Sort.by(direction, property);
    }
}
