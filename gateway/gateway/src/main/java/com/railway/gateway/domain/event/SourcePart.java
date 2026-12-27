package com.railway.gateway.domain.event;

import lombok.AllArgsConstructor;
import lombok.Data;
import lombok.NoArgsConstructor;

@Data
@NoArgsConstructor
@AllArgsConstructor
public class SourcePart {

    private String kind;
    private String fileName;
    private String objectKey;
    private String contentType;
}
