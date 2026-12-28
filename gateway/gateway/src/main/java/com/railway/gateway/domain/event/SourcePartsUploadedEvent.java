package com.railway.gateway.domain.event;

import lombok.Data;
import lombok.EqualsAndHashCode;
import lombok.NoArgsConstructor;
import lombok.experimental.SuperBuilder;

import java.util.List;
import java.util.UUID;

@Data
@SuperBuilder
@NoArgsConstructor
@EqualsAndHashCode(callSuper = true)
public class SourcePartsUploadedEvent extends BaseEvent {

    private String parsedContentObjectKey;
    private List<SourcePart> parts;

    public SourcePartsUploadedEvent(UUID taskId, String parsedContentObjectKey, List<SourcePart> parts) {
        super("SOURCE_PARTS_UPLOADED");
        this.taskId = taskId;
        this.correlationId = taskId;
        this.parsedContentObjectKey = parsedContentObjectKey;
        this.parts = parts;
    }
}
